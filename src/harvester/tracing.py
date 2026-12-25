"""Request trace context: read trace headers, bind them to every log line, log one access line."""

import re
import time
import uuid

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TRACE_HEADER = "x-client-trace-id"
B3_HEADERS = ("b3", "x-b3-traceid", "x-b3-spanid", "x-b3-parentspanid", "x-b3-sampled")

_VALID_VALUE = re.compile(r"[A-Za-z0-9._:-]{1,128}")

# The address of a stable link is a secret (`feeds.service`), also where somebody has mistyped the
# rest of it.
_SECRETS = re.compile(r"(?<=/feeds/).+|[A-Za-z0-9_-]{43,}", re.IGNORECASE | re.DOTALL)

_access_log = structlog.get_logger("harvester.access")


def _log_field(header: str) -> str:
    return header.replace("-", "_")


def _valid(value: str | None) -> str | None:
    return value if value is not None and _VALID_VALUE.fullmatch(value) else None


def _shown(path: str) -> str:
    """The path of a request as the log may have it."""
    return _SECRETS.sub("…", path)


def holds_secret(path: str) -> bool:
    return _SECRETS.search(path) is not None


def _first_header_values(scope: Scope) -> dict[str, str]:
    """First value of each header, by lowercase name (ASGI header names are lowercase)."""
    values: dict[str, str] = {}
    for raw_name, raw_value in scope["headers"]:
        values.setdefault(raw_name.decode("latin-1"), raw_value.decode("latin-1"))
    return values


def _b3_trace_id(headers: dict[str, str]) -> str | None:
    """The trace id of the B3 headers: ``x-b3-traceid``, else the first part of the single
    ``b3`` header (``{traceid}-{spanid}[-{sampled}[-{parent}]]``), when valid."""
    multi = _valid(headers.get("x-b3-traceid"))
    if multi is not None:
        return multi
    single = _valid(headers.get("b3"))
    first = single.split("-", 1)[0] if single is not None else ""
    return first if len(first) in (16, 32) and _valid(first) else None


class TraceMiddleware:
    """Pure ASGI middleware: trace ids from request headers, structlog binding, access log.

    The access line holds the path without the query string, which can carry secrets, and without
    the token of a stable link; never a cookie or a body. The trace headers are
    read and logged but never echoed back in the response.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = _first_header_values(scope)
        trace_id = _valid(headers.get(TRACE_HEADER)) or _b3_trace_id(headers) or uuid.uuid4().hex
        b3_fields = {
            _log_field(name): value
            for name in B3_HEADERS
            if (value := _valid(headers.get(name))) is not None
        }

        tokens = structlog.contextvars.bind_contextvars(trace_id=trace_id, **b3_fields)
        status = 500  # what the client gets if the app raises before it starts a response
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # Pages ask again every few seconds for as long as they are open (htmx), and what goes
            # well there would hide everything else.
            asks = scope["method"] == "GET" or scope["path"].endswith("/view")
            is_quiet = asks and "hx-request" in headers and status < 400
            log = _access_log.debug if is_quiet else _access_log.info
            log(
                "request",
                method=scope["method"],
                path=_shown(scope["path"]),
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            structlog.contextvars.reset_contextvars(**tokens)

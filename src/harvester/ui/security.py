"""Protection of the public port: security headers on every answer, forms only from our own
pages, and small bodies that come soon."""

import asyncio
import re
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

import structlog
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from harvester.metadata.schema_files import MAX_ARCHIVE
from harvester.metadata.service import MAX_FILE
from harvester.sources.files import MAX_BYTES

MAX_BODY_BYTES: Final = 64 * 1024
_UPLOADS: Final = re.compile(r"/orders|/sources/([0-9]+/)?upload")  # a file, and the form around it
_SET_UPLOADS: Final = "/metadata/upload"  # several files, or a ZIP file
# The list of a field: thousands of new values, or a page of entries with all of their synonyms.
# And the rules of a source: a hundred long words with the addresses of their entries.
_TYPED_LISTS: Final = re.compile(
    r"/metadata/sets/[0-9]+/(field|list)|/sources/[0-9]+/rules/(places|words)"
)
MAX_TYPED_BYTES: Final = 2 * 1024 * 1024
_LIST_UPLOADS: Final = re.compile(
    r"/metadata/(lists/([0-9]+/)?|sets/[0-9]+/list/)upload|/sources/[0-9]+/rules/upload"
)
# Seconds for a whole body. An open connection costs one of the files that the process may have
# open, and nobody has to be logged in for one.
BODY_SECONDS: Final = 30.0
UPLOAD_SECONDS: Final = 600.0
STATIC_PREFIX: Final = "/static/"
PREVIEWS_PREFIX: Final = "/previews/"
FEEDS_PREFIX: Final = "/feeds/"

# No Cross-Origin-Opener-Policy: over plain HTTP by IP address browsers ignore it and complain.
_HEADERS: Final = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    # With "no-referrer" browsers send "Origin: null" on forms, which `same_origin` refuses.
    "referrer-policy": "same-origin",
    "x-frame-options": "DENY",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}
_SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}

_log = structlog.get_logger(__name__)


def is_local_path(value: str) -> bool:
    """Whether ``value`` is a path of this service, so a redirect to it cannot leave it: one
    leading slash, no double one, no backslash and no control character (browsers drop some)."""
    return (
        value.startswith("/")
        and "//" not in value
        and "\\" not in value
        and all(sign.isprintable() for sign in value)
    )


def local_or_start(path: str) -> str:
    """``path`` when it is one of this service, else the start page."""
    return path if is_local_path(path) else "/"


def _host_and_port(netloc: str, scheme: str | None) -> tuple[str, int | None] | None:
    """The host and the port, None for the default port of ``scheme``. A ``Host`` header has no
    scheme and a proxy may end TLS, so there both default ports count. None when ``netloc`` is
    not a plain host and port."""
    try:
        parts = urlsplit(f"//{netloc}")
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname or parts.path or parts.query or parts.fragment or "@" in netloc:
        return None
    defaults = _DEFAULT_PORTS.values() if scheme is None else (_DEFAULT_PORTS[scheme],)
    return parts.hostname, None if port in defaults else port


def is_host(netloc: str) -> bool:
    """Whether a ``Host`` header is a plain host, perhaps with a port."""
    return netloc.isprintable() and " " not in netloc and _host_and_port(netloc, None) is not None


def same_origin(origin: str, host: str | None) -> bool:
    """Whether the header ``Origin`` names the host and port of the header ``Host``. The scheme
    is not compared, since TLS may end at a proxy."""
    scheme, separator, netloc = origin.partition("://")
    if host is None or not separator or scheme not in _DEFAULT_PORTS:
        return False
    theirs = _host_and_port(netloc, scheme)
    return theirs is not None and theirs == _host_and_port(host, None)


def _from_our_page(headers: Headers) -> bool:
    """Whether the browser says that one of our pages sent this request. It sends
    ``Sec-Fetch-Site`` only over HTTPS and to localhost; else ``Origin`` decides."""
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    return same_origin(headers.get("origin", ""), headers.get("host"))


def _limits_of(path: str) -> tuple[int, str, float]:
    """How large a body may be, the text for one that is larger, and how long it may take."""
    if _UPLOADS.fullmatch(path):
        return MAX_BYTES + MAX_BODY_BYTES, "error.upload_too_large", UPLOAD_SECONDS
    if path == _SET_UPLOADS:
        return MAX_ARCHIVE + MAX_BODY_BYTES, "metadata_file.files_too_large", UPLOAD_SECONDS
    if _LIST_UPLOADS.fullmatch(path):
        return MAX_FILE + MAX_BODY_BYTES, "metadata_file.too_large", UPLOAD_SECONDS
    if _TYPED_LISTS.fullmatch(path):
        return MAX_TYPED_BYTES, "error.413.text", UPLOAD_SECONDS
    return MAX_BODY_BYTES, "error.413.text", BODY_SECONDS


def _announces_more_than(limit: int, headers: Headers) -> bool:
    length = headers.get("content-length", "")
    return length.isdecimal() and int(length[:20]) > limit


HEAD_ONLY: Final = "harvester.head_only"  # in the scope of a request that was HEAD


class HeadMiddleware:
    """Pure ASGI middleware that answers HEAD as GET without the body, on every page: uptime
    monitors ask that way, and FastAPI's routes know only the methods they name."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return

        async def send_without_body(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        # For routes whose body is a lot of work, which nobody would see.
        await self.app({**scope, "method": "GET", HEAD_ONLY: True}, receive, send_without_body)


type ErrorPage = Callable[[Request, int, str | None], Response]


class SecurityMiddleware:
    """Pure ASGI middleware around the whole public app.

    A request that changes something is refused with 403 unless one of our pages sent it, before
    its body is read, with 413 when its body is too large, also without a
    ``Content-Length``, and with 408 when the body takes too long. An error that nobody handled is
    logged here and becomes a 500 page, since Starlette's own one is made outside of every
    middleware and would lack the headers.
    """

    def __init__(self, app: ASGIApp, error_page: ErrorPage) -> None:
        self.app = app
        self._error_page = error_page

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        static = scope["path"].startswith(STATIC_PREFIX)
        preview = scope["path"].startswith(PREVIEWS_PREFIX)
        feed = scope["path"].startswith(FEEDS_PREFIX)
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers.update(_HEADERS)
                if feed:  # also with what the server itself says, such as 416
                    headers["x-robots-tag"] = "noindex"
                is_file = message["status"] in (200, 206, 304)
                if (preview or feed) and is_file:  # its route has said how long it may be kept
                    if headers.get("cache-control", "").startswith("public"):
                        # Other pages may show it, such as those made of an export.
                        headers["cross-origin-resource-policy"] = "cross-origin"
                else:
                    headers["cache-control"] = "no-cache" if static and is_file else "no-store"
            await send(message)

        async def refuse(status: int, reason: str | None = None) -> None:
            response = await run_in_threadpool(self._error_page, Request(scope), status, reason)
            await response(scope, receive, send_with_headers)

        received, is_whole = 0, False
        limit, too_large, seconds = _limits_of(scope["path"])
        end = asyncio.get_running_loop().time() + seconds

        async def limited_receive() -> Message:
            nonlocal received, is_whole
            try:
                # After the body this only waits for the end of the connection.
                async with asyncio.timeout_at(None if is_whole else end):
                    message = await receive()
            except TimeoutError:
                raise HTTPException(408, headers={"connection": "close"}) from None
            if message["type"] == "http.request":
                is_whole = not message.get("more_body", False)
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, too_large)
            return message

        if scope["method"] not in _SAFE_METHODS:
            headers = Headers(scope=scope)
            if not _from_our_page(headers):
                await refuse(403, "error.foreign_form")
                return
            if _announces_more_than(limit, headers):
                await refuse(413, too_large)
                return
        try:
            await self.app(scope, limited_receive, send_with_headers)
        except ClientDisconnect:
            pass  # the browser left while it sent a form: nobody waits for an answer
        except Exception:
            _log.exception("request_failed")
            if started:
                raise  # too late for a page: the server has to cut the connection
            await refuse(500)

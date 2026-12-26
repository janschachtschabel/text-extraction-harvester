"""A text-extraction worker for tests: real HTTP, the real shapes, errors on demand.

    with FakeWorker() as worker:
        worker.outcomes["https://example.org/a"] = [failed("timeout", retryable=True), done()]
        client = WorkerClient(worker.url, worker.key)

It serves ``GET /v1/info``, ``POST /v1/batch``, ``POST /v1/extract``, ``POST /v1/screenshot``,
``POST /v1/site-structure``, ``POST /v1/search``, ``GET`` and ``DELETE /v1/jobs/{id}`` and the
pictures of the screenshots, ``GET /v1/jobs/{id}/artifacts/{name}``, from a thread of its own.
Every body is checked against the stored API description, as the service does
it (422), and the refusals of the service are the same: 401, 403 for a ``compliance`` that the key
may not choose (``features["compliance_choice"]`` and ``["compliance_default"]``), 400 without
jobs, 429 with ``Retry-After`` over the rate limit or with more than ``max_open_jobs`` unfinished
jobs, 404 for an unknown job.

**What a test can change at any time** (plain attributes):

- ``key``, ``role``, ``features`` (``features["unblock"] = False``), ``version``;
- ``rate_limit_per_minute`` (None: no limit), ``max_open_jobs``;
- ``outcomes``: what becomes of an address, one `Outcome` after the other; the last one stays.
  An address without an entry succeeds;
- ``spacing``: seconds between the pages of a batch that are of the same website (0: none);
- ``latency``: seconds until a page is done, by ``clock``. Read when a batch arrives. The items
  of a site structure get done one after the other, and its job shows an item once the one that
  found it is done;
- ``sites``: the websites by host, each a `FakeSite`; one without an entry has only its start
  page. ``site_max_depth`` and ``site_max_pages``: over them the service answers 422;
- ``pages``: the HTML of pages by address, as in ``fakes.websites``. Selectors are really applied
  to it, and one that the service refuses for a key without admin rights is a 422;
- ``delays``: seconds by address that an item of a site structure takes longer, while the later ones
  go on. Only for one that finds nothing: the service adds what an item finds at the end;
- ``shot_outcomes``: as ``outcomes``, for screenshots; ``pictures``: the bytes of the picture by
  address, `PICTURE` without an entry; ``shot_seconds``: real seconds that a screenshot takes;
- ``hits``: what a search finds, by its terms, best first; each an address or a dict with ``url``
  and more fields of a hit. ``search_page``: so many of them are on a page of the results.
  ``search_errors``: searches that fail, by their terms; ``engines_down``: search engines that do
  not answer, though others do;
- ``page_items``: a page of a job ends after so many items, as in the service when they are large;
- ``answer``: an `Answer` that replaces every answer of the service (HTML, a 503, a redirect), and
  ``answers``: the same for one route, by method and path: ``("GET", "/v1/jobs/{id}")`` or
  ``("GET", "/v1/jobs/{id}/artifacts/{name}")``;
- ``drop_after_accept``: a batch is accepted, and then the connection breaks off.

**What a test can do:** ``hold()`` lets no page finish until ``release()``, and a job without a
finished page is ``queued`` meanwhile; ``die()`` closes the port and all connections until
``revive()``, which keeps the jobs, as the service does; ``forget_jobs()`` loses them.

**What a test can see:** ``visits`` (every page with its host and the time it was started, by
``clock``), ``page_times(host)``, ``batches``, ``structures``, ``extracts``, ``screenshots`` and
``searches`` (the bodies accepted), ``shots`` (the visits for screenshots, which are in ``visits``,
too) and ``most_shots`` (at once), ``calls`` (every request).
``wait_for(condition)`` waits until a request made it true; no test needs to sleep.
"""

import asyncio
import json
import math
import re
import socket
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Self
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from fakes import contract, websites
from fakes.site import FakePage, FakeSite, crawl
from speed import WAIT

PICTURE: Final = (Path(__file__).parent / "preview.webp").read_bytes()  # 800 by 500
_VERSION: Final = contract.SPEC["info"]["version"]
_WAIT_SECONDS: Final = WAIT
_WINDOW_SECONDS: Final = 60
_OPEN_RETRY_AFTER: Final = 60
_JOB_ID: Final = re.compile(r"[0-9a-f]{32}")
_FEATURES: Final[dict[str, Any]] = {
    "jobs": True,
    "browser": True,
    "screenshots": True,
    "unblock": True,
    "media": True,
    "ocr": True,
    "pii": False,
    "transcribe": False,
    "llm": False,
    "llm_needs_key": False,
    "semantic_chunking": False,
    "describe_images": False,
    "site_structure": True,
    "site_apis": True,
    "compliance_choice": True,
    "compliance_default": "enforce",
    "search": True,
}


@dataclass(frozen=True)
class Outcome:
    """What becomes of one page: the ``status`` of its result, the ``error`` and changes to the
    ``data`` of a plain success."""

    status: str = "success"
    error: dict[str, Any] | None = None
    data: dict[str, Any] = field(default_factory=dict)
    html: str | None = None  # of the page, for the selectors


def done(**data: Any) -> Outcome:
    """A page that was read; ``data`` replaces fields of the result (``title="..."``)."""
    return Outcome(data=data)


def failed(
    code: str,
    *,
    retryable: bool = False,
    upstream_status: int | None = None,
    retry_after: float | None = None,
    status: str = "failed",
) -> Outcome:
    """A page that was not read (``status="partial"``: only in part)."""
    details = None if retry_after is None else [{"retry_after_seconds": retry_after}]
    error = {"code": code, "message": f"{code}.", "retryable": retryable, "details": details}
    data: dict[str, Any] = {"upstream_status": upstream_status}
    if status == "failed":
        data |= {"content": None, "title": None, "word_count": 0}
    return Outcome(status, error, data)


@dataclass(frozen=True)
class Answer:
    """A raw HTTP answer."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Visit:
    """One page that the worker started to read."""

    host: str
    url: str
    at: float


@dataclass(frozen=True)
class Call:
    """One request that arrived."""

    method: str
    path: str
    query: str
    headers: dict[str, str]
    at: float


@dataclass
class _Page:
    url: str
    outcome: Outcome
    started_at: float
    ready_at: float
    done: bool = False
    parent: int | None = None  # the item of a site structure that found this one


@dataclass
class _Job:
    id: str
    kind: str
    body: dict[str, Any]
    created_at: float
    pages: list[_Page]
    finished_at: float | None = None


class _RefusedError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after: int | None = None,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = {
            "code": code,
            "message": message,
            "retryable": retryable,
            "details": details,
        }
        self.headers = {} if retry_after is None else {"Retry-After": str(retry_after)}


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


class _BrokenOff(Response):
    """The head of an answer; then the server closes the connection, as the body is missing."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = [(b"content-length", b"100")]
        await send({"type": "http.response.start", "status": 202, "headers": headers})


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self.ready.set()


class FakeWorker:
    """See the module. Use it as a context manager, or call ``revive()`` and ``die()``."""

    def __init__(
        self,
        *,
        key: str = "worker-key",
        role: str = "admin",
        rate_limit_per_minute: int | None = None,
        latency: float = 0.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.key = key
        self.role = role
        self.version: str = _VERSION
        self.features: dict[str, Any] = dict(_FEATURES)
        self.rate_limit_per_minute = rate_limit_per_minute
        self.max_open_jobs = 5
        self.latency = latency
        self.spacing = 0.0
        self._free_at: dict[str, float] = {}  # when a website may be visited again
        self.outcomes: dict[str, list[Outcome]] = {}
        self.sites: dict[str, FakeSite] = {}
        self.pages: dict[str, str] = {}
        self.site_max_depth = 5
        self.site_max_pages = 1000
        self.page_items: int | None = None
        self.hits: dict[str, list[str | dict[str, Any]]] = {}
        self.search_page = 10
        self.search_max_results = 50
        self.search_errors: dict[str, dict[str, Any]] = {}
        self.engines_down: list[str] = []
        self.delays: dict[str, float] = {}
        self.answer: Answer | None = None
        self.answers: dict[tuple[str, str], Answer] = {}
        self.drop_after_accept = False
        self.visits: list[Visit] = []
        self.batches: list[dict[str, Any]] = []
        self.structures: list[dict[str, Any]] = []
        self.extracts: list[dict[str, Any]] = []
        self.screenshots: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []
        self.shots: list[Visit] = []
        self.shot_outcomes: dict[str, list[Outcome]] = {}
        self.shot_seconds = 0.0
        self.most_shots = 0
        self._shots_now = 0
        self.pictures: dict[str, bytes] = {}
        self._files: dict[str, bytes] = {}  # by the job of the screenshot
        self.calls: list[Call] = []
        self._clock = clock
        self._held = False
        self._jobs: dict[str, _Job] = {}
        self._window = (0, 0)  # the minute and the requests in it
        self._changed = threading.Condition(threading.RLock())
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._port = 0  # the system chooses it at the first start; then it stays
        self._app = Starlette(
            routes=[
                Route("/{path:path}", self._handle, methods=["GET", "POST", "PUT", "DELETE"]),
            ]
        )

    # The switches

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def __enter__(self) -> Self:
        self.revive()
        return self

    def __exit__(self, *_: object) -> None:
        self.die()

    def revive(self) -> None:
        """Listen again, on the same port and with the same jobs."""
        if self._server is not None:
            return
        # With the protocol named, asyncio sends small answers at once and not 40 ms later.
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self._port))
        self._port = listener.getsockname()[1]
        config = uvicorn.Config(self._app, log_config=None, access_log=False, lifespan="off")
        self._server = _Server(config)
        self._thread = threading.Thread(target=self._server.run, args=([listener],), daemon=True)
        self._thread.start()
        assert self._server.ready.wait(_WAIT_SECONDS), "the fake worker does not start"

    def die(self) -> None:
        """Close the port and every connection, also in the middle of an answer."""
        if self._server is None or self._thread is None:
            return
        self._server.force_exit = True
        self._server.should_exit = True
        self._thread.join(_WAIT_SECONDS)
        assert not self._thread.is_alive(), "the fake worker does not stop"
        self._server = self._thread = None

    def hold(self) -> None:
        """No page gets done from now on."""
        with self._changed:
            self._finish_pages()
            self._held = True

    def release(self) -> None:
        with self._changed:
            self._held = False

    def forget_jobs(self) -> None:
        """Lose all jobs and pictures: they answer 404 from now on."""
        with self._changed:
            self._jobs.clear()
            self._files.clear()

    # What happened

    @property
    def job_ids(self) -> list[str]:
        """The jobs that the worker still has, oldest first."""
        with self._changed:
            return list(self._jobs)

    def page_times(self, host: str) -> list[float]:
        """When the pages of ``host`` were started, in order."""
        with self._changed:
            return [visit.at for visit in self.visits if visit.host == host]

    def wait_for(self, condition: Callable[[], bool], seconds: float = _WAIT_SECONDS) -> None:
        """Wait until ``condition`` holds; it is looked at after every request."""
        with self._changed:
            assert self._changed.wait_for(condition, seconds), "it did not happen in time"

    # The service

    async def _handle(self, request: Request) -> Response:
        raw = await request.body()
        if request.url.path == "/v1/screenshot" and self.shot_seconds:
            self._shots_now += 1  # only in the thread of the server
            self.most_shots = max(self.most_shots, self._shots_now)
            await asyncio.sleep(self.shot_seconds)
            self._shots_now -= 1
        trace_id = request.headers.get("x-client-trace-id") or uuid.uuid4().hex
        with self._changed:
            self.calls.append(
                Call(
                    request.method,
                    request.url.path,
                    request.url.query,
                    dict(request.headers),
                    self._clock(),
                )
            )
            try:
                route = re.sub(r"^/v1/jobs/[^/]+", "/v1/jobs/{id}", request.url.path)
                route = re.sub(r"/artifacts/[^/]+$", "/artifacts/{name}", route)
                given = self.answer or self.answers.get((request.method, route))
                if given is not None:
                    return Response(given.body, given.status, given.headers)
                if route.endswith("/artifacts/{name}"):
                    return self._picture(request)
                status, envelope = self._route(request, raw)
                if self.drop_after_accept and status == 202:
                    return _BrokenOff()
                return JSONResponse({**envelope, "trace_id": trace_id}, status)
            except _RefusedError as refusal:
                return JSONResponse(
                    {"status": "failed", "data": None, "error": refusal.error}
                    | {"trace_id": trace_id},
                    refusal.status,
                    refusal.headers,
                )
            finally:
                self._changed.notify_all()

    def _route(self, request: Request, raw: bytes) -> tuple[int, dict[str, Any]]:
        method, path = request.method, request.url.path
        job_path = re.fullmatch(r"/v1/jobs/([^/]+)", path)
        routes: dict[str, set[str]] = {
            "/v1/info": {"GET"},
            "/v1/batch": {"POST"},
            "/v1/extract": {"POST"},
            "/v1/screenshot": {"POST"},
            "/v1/site-structure": {"POST"},
            "/v1/search": {"POST"},
        }
        allowed = {"GET", "DELETE"} if job_path else routes.get(path)
        if allowed is None:
            raise _RefusedError(404, "not_found", "Not Found")
        if method not in allowed:
            raise _RefusedError(405, "invalid_request", "Method Not Allowed")
        self._authenticate(request)
        self._count()
        if path == "/v1/info":
            return 200, _success(self._info())
        if path == "/v1/extract":
            return 200, self._extract(raw)
        if path == "/v1/screenshot":
            return 200, self._screenshot(raw)
        if path == "/v1/search":
            return 200, self._search(raw)
        if not self.features["jobs"]:
            raise _RefusedError(400, "invalid_request", "Jobs are disabled on this deployment.")
        if path == "/v1/batch":
            return 202, _success(self._accept(raw))
        if path == "/v1/site-structure":
            return 202, _success(self._accept_site(raw))
        assert job_path is not None
        job = self._jobs.get(job_path[1]) if _JOB_ID.fullmatch(job_path[1]) else None
        if job is None:
            raise _RefusedError(404, "not_found", "Job not found.")
        if method == "DELETE":
            del self._jobs[job.id]
            return 200, _success({"id": job.id, "kind": job.kind})
        return 200, self._view(job, request)

    def _authenticate(self, request: Request) -> None:
        if request.headers.get("authorization") != f"Bearer {self.key}":
            raise _RefusedError(401, "unauthorized", "A valid API key is required.")

    def _count(self) -> None:
        """The service's limit: a fixed window of one minute."""
        if self.rate_limit_per_minute is None:
            return
        now = self._clock()
        minute = int(now // _WINDOW_SECONDS)
        count = self._window[1] + 1 if self._window[0] == minute else 1
        self._window = (minute, count)
        if count > self.rate_limit_per_minute:
            wait = max(math.ceil((minute + 1) * _WINDOW_SECONDS - now), 1)
            message = "Rate limit exceeded. Retry after the time given in Retry-After."
            raise _RefusedError(429, "rate_limited", message, retryable=True, retry_after=wait)

    def _info(self) -> dict[str, Any]:
        return {
            "name": "text-extraction",
            "version": self.version,
            "principal": "harvester",
            "role": self.role,
            # As in the service, only an admin key can unblock.
            "features": self.features
            | {"unblock": self.features["unblock"] and self.role == "admin"},
            "limits": {
                "batch_max_urls": 1000,
                "site_max_depth": self.site_max_depth,
                "site_max_pages": self.site_max_pages,
                "document_max_bytes": 50_000_000,
                "media_upload_max_bytes": None,
                "request_max_body_bytes": 1_000_000,
                "rate_limit_per_minute": self.rate_limit_per_minute,
                "search_max_results": self.search_max_results,
            },
        }

    def _body(self, raw: bytes, schema: str) -> dict[str, Any]:
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        details = contract.problems(schema, body)
        if details:
            raise _RefusedError(422, "invalid_request", "The request is invalid.", details=details)
        assert isinstance(body, dict)
        self._check_compliance(body.get("compliance"))
        rules = (body.get("structured") or {}).get("selectors", {})
        if self.pages and websites.refuses(rules):
            raise _RefusedError(422, "invalid_request", "The request is invalid.")
        return body

    def _extract(self, raw: bytes) -> dict[str, Any]:
        body = self._body(raw, "ExtractRequest")
        self.extracts.append(body)
        url, now = body["url"], self._clock()
        self.visits.append(Visit(urlsplit(url).hostname or "", url, now))
        page = _Page(url, self._outcome(url), now, now)
        return {
            "status": page.outcome.status,
            "data": _page_data(page, body),
            "error": page.outcome.error,
        }

    def _screenshot(self, raw: bytes) -> dict[str, Any]:
        if not self.features["browser"]:
            raise _RefusedError(400, "invalid_request", "Browser mode is off.")
        body = self._body(raw, "ScreenshotRequest")
        self.screenshots.append(body)
        url, now = body["url"], self._clock()
        visit = Visit(urlsplit(url).hostname or "", url, now)
        self.visits.append(visit)
        self.shots.append(visit)
        outcome, picture = self._outcome(url, self.shot_outcomes), None
        if outcome.status != "failed":
            job_id, name = uuid.uuid4().hex, f"screenshot.{body.get('format', 'png')}"
            self._files[job_id] = content = self.pictures.get(url, PICTURE)
            picture = {
                "name": name,
                "url": f"/v1/jobs/{job_id}/artifacts/{name}",
                "content_type": "image/webp",
                "bytes": len(content),
                "width": 800,
                "height": 500,
                "expires_at": _iso(now + 3600),
            }
        result = {
            "url": url,
            "final_url": url,
            "upstream_status": 200,
            "mode_used": "browser",
            "unblocked": body.get("compliance") == "ignore",
            "attempts": 1,
            "title": None,
            "screenshot": picture,
            "quality": None,
            "timings": {"total_ms": 0, "compliance_ms": 0, "fetch_ms": 0, "convert_ms": 0},
            "compliance": {"mode": body.get("compliance") or "enforce"},
            "warnings": [],
        }
        data = result | {key: one for key, one in outcome.data.items() if key in result}
        return {"status": outcome.status, "data": data, "error": outcome.error}

    def _search(self, raw: bytes) -> dict[str, Any]:
        if not self.features["search"]:
            raise _RefusedError(400, "invalid_request", "Web search is not enabled.")
        body = self._body(raw, "SearchRequest")
        if (most := body.get("max_results", 10)) > self.search_max_results:
            raise _RefusedError(422, "invalid_request", "The request is invalid.")
        self.searches.append(body)
        if error := self.search_errors.get(body["query"]):
            return {"status": "failed", "data": None, "error": error}
        first = (body.get("page", 1) - 1) * self.search_page
        found = self.hits.get(body["query"], [])[first : first + self.search_page][:most]
        hits = [{"url": one} if isinstance(one, str) else one for one in found]
        data = {
            "query": body["query"],
            "results": [
                {"title": f"About {one['url']}", "snippet": None, "sources": ["wikipedia"]}
                | {"published": None, "score": 1.0}
                | one
                for one in hits
            ],
            "suggestions": [],
            "sources_failed": [{"source": one, "reason": "timeout"} for one in self.engines_down],
            "cache": "miss",
        }
        status = "partial" if self.engines_down else "success"
        return {"status": status, "data": data, "error": None}

    def _picture(self, request: Request) -> Response:
        self._authenticate(request)
        self._count()
        content = self._files.get(request.url.path.split("/")[3])
        if content is None or not request.url.path.endswith("/screenshot.webp"):
            raise _RefusedError(404, "not_found", "Artifact not found.")
        return Response(content, 200, {"content-type": "image/webp"})

    def _accept(self, raw: bytes) -> dict[str, Any]:
        body = self._body(raw, "BatchRequest")
        now = self._clock()
        pages: list[_Page] = []
        for url in body["urls"]:
            host = urlsplit(url).hostname or ""
            begins = max(self._free_at.get(host, now), now)
            pages.append(_Page(url, self._outcome(url), now, begins + self.latency))
            if self.spacing:
                self._free_at[host] = begins + self.spacing
        accepted = self._open("batch", body, pages)
        self.batches.append(body)
        self.visits += [Visit(urlsplit(url).hostname or "", url, now) for url in body["urls"]]
        return accepted

    def _accept_site(self, raw: bytes) -> dict[str, Any]:
        given = self._body(raw, "SiteStructureRequest")
        for name, most in (("depth", self.site_max_depth), ("max_pages", self.site_max_pages)):
            if given.get(name, 0) > most:
                details = [{"loc": ["body", name], "msg": f"{name} may be at most {most}."}]
                message = "The request is invalid."
                raise _RefusedError(422, "invalid_request", message, details=details)
        fields = contract.SCHEMAS["SiteStructureRequest"]["properties"]
        body = {name: one["default"] for name, one in fields.items() if "default" in one} | given
        start = body["url"]
        alone = FakeSite({start: FakePage("Start")})
        now = self._clock()
        pages: list[_Page] = []
        for item in crawl(self.sites.get(urlsplit(start).hostname or "", alone), body):
            outcome = done(**item.data) if item.error is None else failed(item.error)
            ready_at = now + self.latency * (len(pages) + 1) + self.delays.get(item.url, 0)
            data = outcome.data | item.data
            pages.append(
                _Page(
                    item.url,
                    Outcome(outcome.status, outcome.error, data),
                    now,
                    ready_at,
                    parent=item.parent,
                )
            )
        accepted = self._open("site", body, pages)
        self.structures.append(given)
        return accepted | {"total": 1}

    def _open(self, kind: str, body: dict[str, Any], pages: list[_Page]) -> dict[str, Any]:
        self._finish_pages()
        if sum(job.finished_at is None for job in self._jobs.values()) >= self.max_open_jobs:
            message = f"At most {self.max_open_jobs} batches and site jobs may be unfinished."
            raise _RefusedError(
                429, "rate_limited", message, retryable=True, retry_after=_OPEN_RETRY_AFTER
            )
        job = _Job(uuid.uuid4().hex, kind, body, self._clock(), pages)
        self._jobs[job.id] = job
        return {
            "id": job.id,
            "kind": kind,
            "state": "queued",
            "total": len(pages),
            "status_url": f"/v1/jobs/{job.id}",
        }

    def _check_compliance(self, asked: str | None) -> None:
        if asked in (None, self.features["compliance_default"]) or self.role == "admin":
            return
        if asked == "ignore":
            message = "Only administrators may switch the compliance checks off."
            raise _RefusedError(403, "forbidden", message)
        if not self.features["compliance_choice"]:
            raise _RefusedError(403, "forbidden", "Changing the compliance mode is not allowed.")

    def _outcome(self, url: str, plans: dict[str, list[Outcome]] | None = None) -> Outcome:
        """The next outcome of the address."""
        planned = (self.outcomes if plans is None else plans).get(url) or [Outcome()]
        outcome = planned.pop(0) if len(planned) > 1 else planned[0]
        if plans is None and outcome.html is None and url in self.pages:
            outcome = replace(outcome, html=self.pages[url])
        return outcome

    def _finish_pages(self) -> None:
        """Bring all jobs to the present; pages get done in this moment, not in a task."""
        now = self._clock()
        if self._held:
            return
        for job in self._jobs.values():
            for page in job.pages:
                page.done = page.done or page.ready_at <= now
            if job.finished_at is None and all(page.done for page in job.pages):
                job.finished_at = max(page.ready_at for page in job.pages)

    def _view(self, job: _Job, request: Request) -> dict[str, Any]:
        self._finish_pages()
        offset = _query_number(request, "offset", 0, least=0)
        limit = _query_number(request, "limit", 100, least=1, most=500)
        pages = [one for one in job.pages if one.parent is None or job.pages[one.parent].done]
        outcomes = Counter(page.outcome.status for page in pages if page.done)
        total, end = len(pages), offset + min(limit, self.page_items or limit)
        waits = self._held and not outcomes
        status, error = "success", None
        if job.finished_at is not None:
            if outcomes["failed"] == total:
                status = "failed"
                errors = [page.outcome.error or {} for page in pages]
                error = {
                    "code": Counter(one["code"] for one in errors).most_common(1)[0][0],
                    "message": f"All {total} items failed.",
                    "retryable": any(one["retryable"] for one in errors),
                    "details": None,
                }
            elif outcomes["failed"] or outcomes["partial"]:
                status = "partial"
        data = {
            "id": job.id,
            "kind": job.kind,
            "state": "completed" if job.finished_at else "queued" if waits else "running",
            "created_at": _iso(job.created_at),
            "finished_at": None if job.finished_at is None else _iso(job.finished_at),
            "progress": {
                "total": total,
                "done": outcomes.total(),
                "success": outcomes["success"],
                "partial": outcomes["partial"],
                "failed": outcomes["failed"],
            },
            "items": [
                _item(index, page, job.body) for index, page in enumerate(pages[offset:end], offset)
            ],
            "next_offset": end if end < total else None,
        }
        return {"status": status, "data": data, "error": error}


def _success(data: dict[str, Any]) -> dict[str, Any]:
    return {"status": "success", "data": data, "error": None}


def _query_number(
    request: Request, name: str, default: int, *, least: int, most: float = math.inf
) -> int:
    raw = request.query_params.get(name, str(default))
    if not raw.isdecimal() or not least <= int(raw) <= most:
        details = [{"loc": ["query", name], "msg": "Input is out of range"}]
        raise _RefusedError(422, "invalid_request", "The request is invalid.", details=details)
    return int(raw)


def _item(index: int, page: _Page, body: dict[str, Any]) -> dict[str, Any]:
    result = None
    if page.done:
        result = {
            "status": page.outcome.status,
            "data": _page_data(page, body),
            "error": page.outcome.error,
            "trace_id": uuid.uuid4().hex,
        }
    return {
        "index": index,
        "url": page.url,
        "state": "done" if page.done else "pending",
        "result": result,
        "run": {"pool": "extract", "attempts": 1, "claimed_at": _iso(page.started_at)},
    }


def _page_data(page: _Page, body: dict[str, Any]) -> dict[str, Any]:
    """An ``ExtractResult`` with all fields that the service always sends."""
    title = f"Title of {page.url}"
    spent = round((page.ready_at - page.started_at) * 1000)
    fields = (body.get("structured") or {}).get("selectors", {})
    values = {name: f"{name} of {page.url}" for name in fields}
    if page.outcome.html is not None:
        values = websites.select(page.outcome.html, fields)
    return {
        "url": page.url,
        "final_url": page.url,
        "upstream_status": 200,
        "content_type": "text/html",
        "mode_used": "browser" if body.get("mode") == "browser" else "fast",
        "attempts": 1,
        "language": "en",
        "word_count": 3,
        "title": title,
        "format": body.get("format", "markdown"),
        "content": f"# {title}",
        "quality": None,
        "timings": {"total_ms": spent, "compliance_ms": 0, "fetch_ms": spent, "convert_ms": 0},
        "compliance": {"mode": body.get("compliance") or "enforce"},
        "metadata": None,
        "links": [] if body.get("links") else None,
        "fingerprint": None,
        "cache": "miss",
        "warnings": [],
        "structured": {
            "values": values,
            "sources": dict.fromkeys(fields, "selectors"),
            "stage": "done",
        }
        if fields
        else None,
    } | page.outcome.data

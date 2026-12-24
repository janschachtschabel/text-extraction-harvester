"""The client for the API of a text-extraction service, version 1.

Every call either returns a checked answer or raises ``WorkerError``. A new route needs a model of
its data and a method of one line with `_call`; ``tests/workers/test_contract.py`` compares both
with the stored API description.

The models have only what the harvester uses, and unknown fields are ignored, so a newer worker
does not break an older harvester.
"""

import asyncio
import math
import re
import zlib
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib.metadata import version
from typing import Annotated, Any, Final, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from harvester.workers.errors import WorkerError, WorkerErrorKind

MAX_BATCH_URLS: Final = 20
MAX_SELECTORS: Final = 50  # with more, the worker refuses the whole batch
MAX_URL_LENGTH: Final = 2048  # one longer address makes the worker refuse the whole batch
MAX_ANSWER_BYTES = 100_000_000
MAX_PICTURE_BYTES = 5_000_000
# The wait for one piece of an answer is bounded by the timeout; this bounds the whole call, also
# for a worker that sends its answer in drops.
TOTAL_SECONDS: float = 180
_TIMEOUT: Final = httpx.Timeout(30, connect=5)
# Nothing arrives while the worker reads a page, which may take a browser and a bot check.
_READING_TIMEOUT: Final = httpx.Timeout(150, connect=5)
_MAX_RETRY_AFTER: Final = 3600.0
_WAIT_IN_TEXT: Final = re.compile(r"\bretry after ([0-9]{1,9}) s\b", re.IGNORECASE)
# Bytes; a longer answer is parsed in a thread. The parser itself holds Python's lock (about 4 ms
# per MB), so this frees the event loop only between its steps.
_LARGE_ANSWER: Final = 1_000_000
# The address of a picture is never followed as it is: only its job and name count.
_PICTURE: Final = re.compile(r"/v1/jobs/([A-Za-z0-9_-]{1,64})/artifacts/(screenshot\.webp)")
_PICTURE_KINDS: Final = (b"VP8 ", b"VP8L", b"VP8X")
_USER_AGENT: Final = f"text-extraction-harvester/{version('text-extraction-harvester')}"
_KINDS: Final[dict[int, WorkerErrorKind]] = {
    401: "unauthorized",
    403: "forbidden",
    429: "limited",
    502: "unreachable",  # a proxy in front of the worker does not reach it
    504: "unreachable",
}

type Mode = Literal["fast", "auto", "browser"]
type Format = Literal["markdown", "text"]
type Scope = Literal["host", "path"]
type TimeRange = Literal["day", "month", "year"]
SEARCH_LANGUAGE: Final = re.compile(r"[a-z]{2,3}(-[a-zA-Z]{2})?")


# What is sent


class Selector(BaseModel):
    """Where on a page a field's value is: its text or the attribute ``attr``, of the first
    match or of all."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    css: str = Field(min_length=1, max_length=500)
    attr: str | None = Field(default=None, max_length=100)
    all: bool = False


class ExtractOptions(BaseModel):
    """How pages are read. ``contract``: the site has agreed to a full extraction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Mode = "auto"
    format: Format = "markdown"
    contract: bool = False
    links: bool = False
    languages: tuple[
        Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")], ...
    ] = Field(default=(), max_length=5)
    selectors: dict[
        Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")], Selector
    ] = {}
    # The key of the field that each selector fills, by its name, for whoever stores the results.
    # It is not sent, since a worker takes only plain names.
    selector_keys: dict[str, str] = {}

    def payload(self, urls: Sequence[str], *, enforce: bool = False) -> dict[str, Any]:
        """The body of ``POST /v1/batch``. ``enforce``: ask for robots.txt to be respected,
        whatever the worker's default is. Only for a worker with ``compliance_choice``; another
        one may refuse the batch. Contract mode wins."""
        if not 1 <= len(urls) <= MAX_BATCH_URLS:
            raise ValueError(f"a batch has 1 to {MAX_BATCH_URLS} pages, not {len(urls)}")
        body: dict[str, Any] = {
            "urls": list(urls),
            "mode": self.mode,
            "format": self.format,
            "links": self.links,
            "cache": False,  # a reading shows the website as it is now
        }
        if self.languages:
            body["languages"] = list(self.languages)
        if self.contract:
            body |= {"compliance": "ignore", "unblock": True}
        elif enforce:
            body["compliance"] = "enforce"
        if self.selectors:
            text = {"type": "string"}
            body["structured"] = {
                "strategy": "selectors",  # never "auto": it could call the worker's own LLM
                "schema": {
                    "type": "object",
                    "properties": {
                        name: {"type": "array", "items": text} if rule.all else text
                        for name, rule in self.selectors.items()
                    },
                },
                "selectors": {
                    name: rule.model_dump(exclude_none=True)
                    for name, rule in self.selectors.items()
                },
            }
        return body


class SiteOptions(BaseModel):
    """How the pages of a website are found. ``contract``: as in ``ExtractOptions``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    depth: int
    max_pages: int
    scope: Scope = "host"
    contract: bool = False

    def payload(self, url: str, *, enforce: bool = False) -> dict[str, Any]:
        """The body of ``POST /v1/site-structure``, which has no unblock mode. ``enforce``: as in
        ``ExtractOptions.payload``."""
        body: dict[str, Any] = {
            "url": url,
            "depth": self.depth,
            "max_pages": self.max_pages,
            "scope": self.scope,
            "discovery": "sitemap_first",
            "apis": True,
            "metadata": False,
            "cache": False,  # as in ``ExtractOptions.payload``
        }
        if self.contract or enforce:
            body["compliance"] = "ignore" if self.contract else "enforce"
        return body


def screenshot_payload(
    url: str, *, contract: bool = False, enforce: bool = False
) -> dict[str, Any]:
    """The body of ``POST /v1/screenshot`` for a preview: what a visitor sees first, scaled down.
    ``contract`` and ``enforce``: as in ``ExtractOptions.payload``."""
    body: dict[str, Any] = {
        "url": url,
        "full_page": False,
        "viewport": {"width": 1280, "height": 800},
        "format": "webp",
        "width": 800,
    }
    if contract:
        body |= {"compliance": "ignore", "unblock": True}
    elif enforce:
        body["compliance"] = "enforce"
    return body


def search_payload(
    query: str,
    *,
    page: int = 1,
    language: str | None = None,
    time_range: TimeRange | None = None,
    most: int | None = None,
) -> dict[str, Any]:
    """The body of ``POST /v1/search``. ``most``: hits on a page of results; None: as many as the
    worker likes."""
    body: dict[str, Any] = {"query": query, "page": page}
    more = {"max_results": most, "language": language, "time_range": time_range}
    return body | {name: value for name, value in more.items() if value is not None}


# What comes back


class _Answer(BaseModel):
    model_config = ConfigDict(frozen=True)  # unknown fields are ignored, pydantic's default


class WorkerFeatures(_Answer):
    """What the key may use at the worker. A worker that does not name a feature lacks it."""

    jobs: bool = False
    browser: bool = False
    unblock: bool = False
    ocr: bool = False
    transcribe: bool = False
    search: bool = False
    compliance_choice: bool = False
    compliance_default: str | None = None  # "enforce", "report" or "ignore"


class WorkerLimits(_Answer):
    batch_max_urls: int | None = None
    rate_limit_per_minute: int | None = None  # None: there is no limit
    site_max_depth: int | None = None
    site_max_pages: int | None = None
    search_max_results: int | None = None  # that one search may ask for


class WorkerInfo(_Answer):
    version: str
    role: Literal["user", "admin"]
    features: WorkerFeatures
    limits: WorkerLimits


class PageError(_Answer):
    """Why a page could not be read. ``code`` is open: a newer worker may know more."""

    code: str
    message: str
    retryable: bool = False
    details: tuple[dict[str, Any], ...] | None = None

    @property
    def retry_after(self) -> float | None:
        """The wait in seconds that the worker names in the details, if it is a usable one."""
        for detail in self.details or ():
            seconds = detail.get("retry_after_seconds")
            if isinstance(seconds, int | float) and not isinstance(seconds, bool):
                return _bounded(seconds)
        return None

    @property
    def wait_in_text(self) -> float | None:
        """The wait that the message of a ``rate_limited`` page names: a media platform's refusal
        has it nowhere else."""
        if self.code != "rate_limited":
            return None
        found = _WAIT_IN_TEXT.search(self.message)
        return None if found is None else _bounded(float(found[1]))


class StructuredValues(_Answer):
    values: dict[str, Any]


class SiteLink(_Answer):
    """A link of a page. The texts of the worker's fixed words are open: a newer one may know
    more. ``crawl``: what the worker did with it."""

    url: str
    text: str
    kind: str  # "internal", "external" or "file"
    crawl: str


class SitemapEntry(_Answer):
    loc: str
    lastmod: str | None = None
    type_guess: str | None = None
    title: str | None = None


class SitemapChild(_Answer):
    """A sitemap that an index names, or the next list of an API."""

    target: int | None = None  # the index of its item, if it has one


class SitemapPart(_Answer):
    """A sitemap, a feed or a list of the website's API, or a further part of one."""

    source: str | None = None  # "robots", "guess", "feed", "wordpress" or "drupal"
    entries: tuple[SitemapEntry, ...] = ()
    children: tuple[SitemapChild, ...] = ()


class SitePart(_Answer):
    """What one item of a site structure says about the website."""

    role: str  # "page", "robots", "sitemap" or "sitemap_part"
    parent: int | None  # the index of the item that found it
    links: tuple[SiteLink, ...] | None = None
    sitemap: SitemapPart | None = None


class PageData(_Answer):
    """What was read of a page; after a failure as much as was known."""

    final_url: str | None
    upstream_status: int | None
    content_type: str | None
    mode_used: str | None
    language: str | None
    word_count: int
    title: str | None
    content: str | None
    metadata: dict[str, Any] | None
    links: tuple[dict[str, Any], ...] | None
    structured: StructuredValues | None = None
    site: SitePart | None = None  # only in the job of a site structure
    warnings: tuple[str, ...]


class PageResult(_Answer):
    status: Literal["success", "partial", "failed"]
    data: PageData | None = None
    error: PageError | None = None

    @property
    def error_code(self) -> str | None:
        """The code of the error, with two more than the worker has: it says ``target_http_error``
        for a page that is not there as well as for a website in trouble."""
        return _code(self.error, None if self.data is None else self.data.upstream_status)


class ScreenshotFile(_Answer):
    """Where the worker keeps the picture for a while; for ``WorkerClient.picture``."""

    url: str


class ScreenshotData(_Answer):
    final_url: str | None
    upstream_status: int | None
    screenshot: ScreenshotFile | None


class ScreenshotResult(_Answer):
    status: Literal["success", "partial", "failed"]
    data: ScreenshotData | None = None
    error: PageError | None = None

    @property
    def error_code(self) -> str | None:
        """As in ``PageResult``."""
        return _code(self.error, None if self.data is None else self.data.upstream_status)


class SearchHit(_Answer):
    url: str
    title: str  # the address again if there is none
    snippet: str | None = None
    published: str | None = None  # as the search engine writes it


class FailedEngine(_Answer):
    source: str
    reason: str


class SearchData(_Answer):
    results: tuple[SearchHit, ...] = ()  # best first
    sources_failed: tuple[FailedEngine, ...] = ()


class SearchResult(_Answer):
    status: Literal["success", "partial", "failed"]
    data: SearchData | None = None
    error: PageError | None = None


def _code(error: PageError | None, status: int | None) -> str | None:
    if error is None:
        return None
    if error.code != "target_http_error" or status is None or status < 429:
        return error.code
    if status in (429, 503):
        return "target_busy"
    return "target_failed" if status >= 500 else error.code


class JobItem(_Answer):
    """One page of a job; ``result`` is there once ``state`` is ``done``."""

    index: int
    url: str | None
    state: Literal["pending", "done"]
    result: PageResult | None


class JobProgress(_Answer):
    total: int
    done: int
    success: int
    partial: int
    failed: int


# The id becomes part of an address, so it may not lead to another one.
type JobId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class JobPage(_Answer):
    """A job with some of its items; more follow from ``next_offset``."""

    id: JobId
    state: Literal["queued", "running", "completed"]
    progress: JobProgress
    items: tuple[JobItem, ...]
    next_offset: int | None


class JobAccepted(_Answer):
    id: JobId


class JobDeleted(_Answer):
    id: JobId


class _Envelope[T: BaseModel](BaseModel):
    """Every answer. Its ``status`` is that of the pages, so ``failed`` may well have data."""

    data: T


class _ErrorCode(BaseModel):
    code: str


class _ErrorEnvelope(BaseModel):
    error: _ErrorCode


class WorkerClient:
    """Calls one worker. It needs a running event loop and is closed with ``aclose()`` or as an
    async context manager; keep one per worker, so that it reuses its connections."""

    def __init__(
        self, base_url: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._base_url = base_url
        self._http = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "User-Agent": _USER_AGENT,
            },
            timeout=_TIMEOUT,
            follow_redirects=False,
            transport=transport,
            trust_env=False,  # no proxy of the environment: it would see the key
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # The routes

    async def info(self) -> WorkerInfo:
        return await self._call("GET", "/v1/info", WorkerInfo)

    async def submit(
        self, urls: Sequence[str], options: ExtractOptions, *, enforce: bool = False
    ) -> str:
        """Hand over 1 to 20 pages and return the id of the job. The items of the job have the
        order of ``urls``. ``enforce``: see ``ExtractOptions.payload``."""
        body = options.payload(urls, enforce=enforce)
        return (await self._call("POST", "/v1/batch", JobAccepted, body=body)).id

    async def site_structure(self, url: str, options: SiteOptions, *, enforce: bool = False) -> str:
        """Let the worker find the pages of a website, and return the id of the job. Its items
        grow while it runs."""
        body = options.payload(url, enforce=enforce)
        return (await self._call("POST", "/v1/site-structure", JobAccepted, body=body)).id

    async def extract(
        self, url: str, options: ExtractOptions, *, enforce: bool = False
    ) -> PageResult:
        """Read one page at once. ``enforce``: see ``ExtractOptions.payload``."""
        body = options.payload([url], enforce=enforce)
        body["url"] = body.pop("urls")[0]
        # The answer is the result itself, since its status and error count.
        return await self._send("POST", "/v1/extract", PageResult, body=body, slow=True)

    async def screenshot(
        self, url: str, *, contract: bool = False, enforce: bool = False
    ) -> ScreenshotResult:
        """Take a picture of the page; ``picture`` fetches it. See ``screenshot_payload``."""
        body = screenshot_payload(url, contract=contract, enforce=enforce)
        return await self._send("POST", "/v1/screenshot", ScreenshotResult, body=body, slow=True)

    async def search(self, body: dict[str, Any]) -> SearchResult:
        """Ask the search engines behind the worker; ``body`` is a ``search_payload``."""
        return await self._send("POST", "/v1/search", SearchResult, body=body, slow=True)

    async def picture(self, file: ScreenshotFile) -> bytes:
        """The WebP picture of a screenshot, from the worker that has taken it. An answer that is
        none, such as the page of a proxy, or that is too large, is an ``invalid_answer``."""
        named = _PICTURE.fullmatch(file.url)
        if named is None:
            raise WorkerError("invalid_answer")
        path = f"/v1/jobs/{named[1]}/artifacts/{named[2]}"
        content, status = await self._exchange("GET", path, job=True, most=MAX_PICTURE_BYTES)
        if not _is_webp(content):
            raise WorkerError("invalid_answer", status=status)
        return content

    async def job(self, job_id: str, offset: int = 0, *, limit: int | None = None) -> JobPage:
        """The job with its items from ``offset`` on, at most ``limit`` of them."""
        params = {"offset": offset} | ({} if limit is None else {"limit": limit})
        return await self._call("GET", f"/v1/jobs/{job_id}", JobPage, params=params, job=True)

    async def delete_job(self, job_id: str) -> None:
        """Cancel and delete the job. One that the worker no longer has is no error."""
        try:
            await self._call("DELETE", f"/v1/jobs/{job_id}", JobDeleted, job=True)
        except WorkerError as error:
            if error.kind != "gone":
                raise

    # The way there and back

    async def _call[T: BaseModel](
        self,
        method: str,
        path: str,
        model: type[T],
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, int] | None = None,
        job: bool = False,
    ) -> T:
        """Send one request and return the ``data`` of the answer as ``model``."""
        envelope: type[_Envelope[T]] = _Envelope[model]  # type: ignore[valid-type]
        answer = await self._send(method, path, envelope, body=body, params=params, job=job)
        return answer.data

    async def _send[T: BaseModel](
        self,
        method: str,
        path: str,
        model: type[T],
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, int] | None = None,
        job: bool = False,
        slow: bool = False,
    ) -> T:
        """Send one request and return the whole answer as ``model``. ``job``: the path names a
        job, so 404 means that it is gone. ``slow``: the answer may take long to begin."""
        content, status = await self._exchange(
            method, path, body=body, params=params, job=job, slow=slow
        )
        try:
            if len(content) > _LARGE_ANSWER:
                return await asyncio.to_thread(model.model_validate_json, content)
            return model.model_validate_json(content)
        except ValidationError:
            raise WorkerError("invalid_answer", status=status) from None

    async def _exchange(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, int] | None = None,
        job: bool = False,
        slow: bool = False,
        most: int | None = None,
    ) -> tuple[bytes, int]:
        """Send one request and return the content and the status of the answer, if it is a good
        one. ``most``: bytes of it, else ``MAX_ANSWER_BYTES``."""
        # `from None` everywhere: the errors of httpx carry the request with its key.
        try:
            async with (
                asyncio.timeout(TOTAL_SECONDS),
                self._http.stream(
                    method,
                    self._base_url + path,
                    json=body,
                    params=params,
                    timeout=_READING_TIMEOUT if slow else _TIMEOUT,
                ) as response,
            ):
                content = await _read(response, most or MAX_ANSWER_BYTES)
        except httpx.InvalidURL:
            raise WorkerError("invalid_answer") from None
        except (httpx.TransportError, TimeoutError):
            raise WorkerError("unreachable") from None
        if not response.is_success:
            raise _refusal(response, content, job=job)
        return content, response.status_code


def _is_webp(content: bytes) -> bool:
    """Whether it begins as a WebP picture and is as long as it says."""
    return (
        content[:4] == b"RIFF"
        and content[8:12] == b"WEBP"
        and content[12:16] in _PICTURE_KINDS
        and int.from_bytes(content[4:8], "little") + 8 == len(content)
    )


async def _read(response: httpx.Response, most: int) -> bytes:
    """The body, at most ``most`` bytes. It is unpacked here and not by httpx, which takes
    several layers of compression and unpacks each piece whole: a small answer could fill the
    memory before anyone sees its size."""
    bad = WorkerError("invalid_answer", status=response.status_code)
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise bad
    unpacker = zlib.decompressobj(31) if encoding == "gzip" else None
    content = bytearray()
    async for part in response.aiter_raw():
        if unpacker is not None:
            try:  # one byte more than allowed shows that there is more
                part = unpacker.decompress(part, most + 1 - len(content))
            except zlib.error:
                raise bad from None
        content += part
        # Anything after the end of the compressed data would pile up in `unused_data`.
        if len(content) > most or (unpacker is not None and unpacker.unused_data):
            raise bad
    if unpacker is not None and not unpacker.eof:
        raise bad
    return bytes(content)


def _refusal(response: httpx.Response, content: bytes, *, job: bool) -> WorkerError:
    status = response.status_code
    kind = _KINDS.get(status)
    if kind is None:
        if status == 404:
            # Only the worker itself knows that a job is gone. A proxy answers 404 as well, while
            # the worker restarts or when the address is wrong.
            kind = "gone" if job and _error_code(content) == "not_found" else "invalid_answer"
        elif status >= 500:
            kind = "overloaded"
        elif status >= 400:
            kind = "refused"
        else:
            kind = "invalid_answer"  # a redirect, which is not followed
    return WorkerError(kind, _retry_after(response.headers.get("retry-after")), status=status)


def _error_code(content: bytes) -> str | None:
    try:
        return _ErrorEnvelope.model_validate_json(content).error.code
    except ValidationError:
        return None


def _retry_after(header: str | None) -> float | None:
    """The seconds of a ``Retry-After`` header, which is a number or a date."""
    if header is None:
        return None
    if re.fullmatch(r"[0-9]+", header):
        return _bounded(float(header))
    try:
        moment = parsedate_to_datetime(header)
    except (ValueError, OverflowError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return _bounded((moment - datetime.now(UTC)).total_seconds())


def _bounded(seconds: float) -> float | None:
    """A wait of at most an hour, so no worker can stop its use for longer with one number. None
    for a number that is no wait."""
    try:
        seconds = float(seconds)
    except OverflowError:  # an integer beyond every float
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, _MAX_RETRY_AFTER)

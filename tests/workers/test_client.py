"""The client against a fake worker over real HTTP."""

import asyncio
import gzip
import json
import socket
import traceback
from collections.abc import Awaitable, Callable, Iterator

import httpx
import pytest
from pydantic import ValidationError

from fakes.worker import PICTURE, Answer, FakeWorker, done, failed
from harvester.answers import MAX_VALUES
from harvester.logging import configure_logging
from harvester.workers import client as client_module
from harvester.workers.client import (
    ExtractOptions,
    PageError,
    ScreenshotResult,
    Selector,
    WorkerClient,
)
from harvester.workers.errors import WorkerError

PAGE = "https://example.org/a"
OPTIONS = ExtractOptions()


@pytest.fixture
def worker() -> Iterator[FakeWorker]:
    with FakeWorker() as worker:
        yield worker


def call[T](
    worker: FakeWorker, action: Callable[[WorkerClient], Awaitable[T]], key: str | None = None
) -> T:
    async def run() -> T:
        async with WorkerClient(worker.url, key or worker.key) as client:
            return await action(client)

    return asyncio.run(run())


def refusal(
    worker: FakeWorker,
    action: Callable[[WorkerClient], Awaitable[object]] = lambda client: client.info(),
    key: str | None = None,
) -> WorkerError:
    with pytest.raises(WorkerError) as caught:
        call(worker, action, key)
    return caught.value


# What works


def test_info(worker: FakeWorker) -> None:
    worker.rate_limit_per_minute = 90

    info = call(worker, lambda client: client.info())

    assert (info.version, info.role) == (worker.version, "admin")
    assert info.features.unblock
    assert info.features.jobs
    assert info.limits.rate_limit_per_minute == 90
    (seen,) = worker.calls
    assert seen.headers["user-agent"].startswith("text-extraction-harvester/")
    assert seen.headers["authorization"] == "Bearer worker-key"


def test_unknown_fields_are_ignored(worker: FakeWorker) -> None:
    worker.features["telepathy"] = True

    assert call(worker, lambda client: client.info()).features.browser


def test_a_batch_from_start_to_deletion(worker: FakeWorker) -> None:
    worker.outcomes[PAGE + "2"] = [
        failed("rate_limited", retryable=True, upstream_status=429, retry_after=7)
    ]
    worker.outcomes[PAGE + "3"] = [done(title=None, content="Text")]

    async def run(client: WorkerClient) -> None:
        worker.hold()
        job_id = await client.submit([PAGE + "1", PAGE + "2", PAGE + "3"], OPTIONS)
        page = await client.job(job_id)
        assert (page.id, page.state, page.next_offset) == (job_id, "queued", None)
        assert [item.result for item in page.items] == [None] * 3

        worker.release()
        page = await client.job(job_id, 1)
        assert page.state == "completed"
        assert (page.progress.total, page.progress.done, page.progress.failed) == (3, 3, 1)
        limited, other = page.items
        assert (limited.index, limited.url, limited.state) == (1, PAGE + "2", "done")
        assert limited.result
        assert limited.result.status == "failed"
        assert limited.result.data
        assert limited.result.data.upstream_status == 429
        assert limited.result.error
        assert limited.result.error.code == "rate_limited"
        assert limited.result.error.retryable
        assert limited.result.error.retry_after == 7
        assert other.result
        assert other.result.data
        assert (other.result.data.title, other.result.data.content) == (None, "Text")

        await client.delete_job(job_id)
        assert worker.job_ids == []
        await client.delete_job(job_id)  # gone is what was asked for

    call(worker, run)


def test_the_pages_of_a_long_job(worker: FakeWorker) -> None:
    async def run(client: WorkerClient) -> None:
        await client.submit([PAGE], OPTIONS)
        worker_job = worker._jobs[worker.job_ids[0]]
        worker_job.pages *= 150

        first = await client.job(worker_job.id)
        assert first.next_offset == len(first.items) == 100
        rest = await client.job(worker_job.id, first.next_offset)
        assert rest.next_offset is None
        assert [item.index for item in rest.items] == list(range(100, 150))

    call(worker, run)


def test_a_job_page_may_end_early(worker: FakeWorker) -> None:
    """The service ends a page before its results pass 20 MB, also of a small batch."""
    worker.page_items = 2

    async def run(client: WorkerClient) -> None:
        job_id = await client.submit([PAGE + str(n) for n in range(5)], OPTIONS)
        offset, seen = 0, []
        while True:
            page = await client.job(job_id, offset)
            seen.append([item.index for item in page.items])
            if page.next_offset is None:
                break
            offset = page.next_offset
        assert seen == [[0, 1], [2, 3], [4]]

    call(worker, run)


def test_a_job_whose_pages_all_failed_is_an_answer(worker: FakeWorker) -> None:
    worker.outcomes[PAGE] = [failed("dns_error", retryable=True)]

    async def run(client: WorkerClient) -> None:
        page = await client.job(await client.submit([PAGE], OPTIONS))
        assert page.items[0].result
        assert page.items[0].result.error
        assert page.items[0].result.error.retry_after is None

    call(worker, run)


# The options


def test_the_default_payload() -> None:
    assert OPTIONS.payload([PAGE]) == {
        "urls": [PAGE],
        "mode": "auto",
        "format": "markdown",
        "links": False,
        "cache": False,  # else a page read again within an hour would be the old one
    }


def test_the_full_payload_is_accepted(worker: FakeWorker) -> None:
    options = ExtractOptions(
        mode="browser",
        format="text",
        contract=True,
        links=True,
        languages=("de", "en"),
        selectors={
            "author": Selector(css=".author"),
            "tags": Selector(css="a.tag", attr="href", all=True),
        },
    )
    assert ExtractOptions.model_validate_json(options.model_dump_json()) == options

    call(worker, lambda client: client.submit([PAGE], options))

    (body,) = worker.batches
    assert (body["compliance"], body["unblock"]) == ("ignore", True)
    assert body["languages"] == ["de", "en"]
    assert body["structured"] == {
        "strategy": "selectors",
        "schema": {
            "type": "object",
            "properties": {
                "author": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
        "selectors": {
            "author": {"css": ".author", "all": False},
            "tags": {"css": "a.tag", "attr": "href", "all": True},
        },
    }


def test_robots_are_asked_for_outside_contract_mode(worker: FakeWorker) -> None:
    contract = ExtractOptions(contract=True)
    assert OPTIONS.payload([PAGE], enforce=True)["compliance"] == "enforce"
    assert contract.payload([PAGE], enforce=True)["compliance"] == "ignore"

    call(worker, lambda client: client.submit([PAGE], OPTIONS, enforce=True))

    assert worker.batches[0]["compliance"] == "enforce"


def test_a_batch_has_1_to_20_pages() -> None:
    assert len(OPTIONS.payload([PAGE] * 20)["urls"]) == 20
    for count in (0, 21):
        with pytest.raises(ValueError, match="1 to 20"):
            OPTIONS.payload([PAGE] * count)


@pytest.mark.parametrize(
    "options",
    [
        {"mode": "slow"},
        {"format": "html"},
        {"languages": ["de"] * 6},
        {"languages": ["german"]},
        {"languages": ["DE"]},
        {"languages": ["de\n"]},
        {"languages": [""]},
        {"selectors": {"dc:title": {"css": "h1"}}},  # the worker takes no such name
        {"strategy": "auto"},
    ],
)
def test_options_the_worker_would_refuse(options: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ExtractOptions.model_validate(options)


# Every kind of error


def test_a_batch_that_was_accepted_without_an_answer(worker: FakeWorker) -> None:
    worker.drop_after_accept = True

    assert refusal(worker, lambda client: client.submit([PAGE], OPTIONS)).kind == "unreachable"
    assert len(worker.job_ids) == 1


def test_an_answer_for_one_route_only(worker: FakeWorker) -> None:
    worker.answers["GET", "/v1/jobs/{id}"] = Answer(503)

    async def run(client: WorkerClient) -> None:
        job_id = await client.submit([PAGE], OPTIONS)
        with pytest.raises(WorkerError):
            await client.job(job_id)
        await client.delete_job(job_id)

    call(worker, run)


def test_no_worker_listens(worker: FakeWorker) -> None:
    worker.die()

    assert refusal(worker).kind == "unreachable"

    worker.revive()
    assert call(worker, lambda client: client.info()).version


def test_a_connection_that_breaks_off() -> None:
    async def run() -> None:
        async def hang_up(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.close()

        async with await asyncio.start_server(hang_up, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with WorkerClient(f"http://127.0.0.1:{port}", "key") as client:
                with pytest.raises(WorkerError) as caught:
                    await client.info()
        assert caught.value.kind == "unreachable"

    asyncio.run(run())


def test_a_worker_that_never_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "TOTAL_SECONDS", 0.1)
    with socket.create_server(("127.0.0.1", 0)) as silent:

        async def run() -> None:
            port = silent.getsockname()[1]
            async with WorkerClient(f"http://127.0.0.1:{port}", "key") as client:
                await client.info()

        with pytest.raises(WorkerError) as caught:
            asyncio.run(run())
    assert caught.value.kind == "unreachable"


def test_a_wrong_key(worker: FakeWorker) -> None:
    error = refusal(worker, key="not-the-key")

    assert (error.kind, error.status) == ("unauthorized", 401)


def test_contract_mode_with_a_user_key(worker: FakeWorker) -> None:
    worker.role = "user"
    options = ExtractOptions(contract=True)

    assert refusal(worker, lambda client: client.submit([PAGE], options)).kind == "forbidden"


def test_the_rate_limit(worker: FakeWorker) -> None:
    worker.rate_limit_per_minute = 1

    async def run(client: WorkerClient) -> None:
        await client.info()
        await client.info()
        await client.info()  # whatever the minute, one of them is over

    error = refusal(worker, run)

    assert error.kind == "limited"
    assert error.retry_after is not None
    assert 1 <= error.retry_after <= 60


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("30", 30),
        ("0", 0),
        ("4000", 3600),
        ("9" * 400, None),
        ("Thu, 01 Jan 2015 00:00:00 GMT", None),
        ("Fri, 31 Dec 2100 00:00:00 GMT", 3600),
        ("Fri, 31 Dec " + "9" * 20 + " 23:59:59 GMT", None),
        ("soon", None),
        ("-5", None),
        ("nan", None),
        ("", None),
    ],
)
def test_retry_after(worker: FakeWorker, header: str, seconds: float | None) -> None:
    worker.answer = Answer(503, headers={"Retry-After": header})

    error = refusal(worker)

    assert (error.kind, error.retry_after) == ("overloaded", seconds)


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("7.5", 7.5),
        ("4000", 3600),
        ("-1", None),
        ("NaN", None),
        ("Infinity", None),
        ("1e999", None),
        ("9" * 400, None),
        ("true", None),
        ('"7"', None),
    ],
)
def test_the_wait_in_the_details_of_a_page(raw: str, seconds: float | None) -> None:
    error = PageError.model_validate_json(
        f'{{"code": "rate_limited", "message": "", "details": [{{"retry_after_seconds": {raw}}}]}}'
    )

    assert error.retry_after == seconds


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "refused"),
        (413, "refused"),
        (422, "refused"),
        (500, "overloaded"),
        (502, "unreachable"),  # a proxy answers for a worker that is down
        (504, "unreachable"),
    ],
)
def test_other_statuses(worker: FakeWorker, status: int, kind: str) -> None:
    worker.answer = Answer(status, b"<html>")

    error = refusal(worker)

    assert (error.kind, error.status) == (kind, status)


def test_a_job_that_is_gone(worker: FakeWorker) -> None:
    async def run(client: WorkerClient) -> None:
        job_id = await client.submit([PAGE], OPTIONS)
        worker.forget_jobs()
        await client.job(job_id)

    assert refusal(worker, run).kind == "gone"


def test_a_404_of_a_proxy_does_not_mean_that_the_job_is_gone(worker: FakeWorker) -> None:
    """Traefik answers so while the container of the worker restarts."""
    worker.answer = Answer(404, b"404 page not found\n")

    assert refusal(worker, lambda client: client.job("0" * 32)).kind == "invalid_answer"
    assert refusal(worker, lambda client: client.delete_job("0" * 32)).kind == "invalid_answer"
    assert refusal(worker).kind == "invalid_answer"


@pytest.mark.parametrize(
    "body",
    [
        b"<!doctype html><title>Welcome</title>",
        b"",
        b"[]",
        b'{"status": "success"}',
        b'{"status": "success", "data": {"version": 1}}',
        b"\xff\xfe",
    ],
)
def test_an_answer_that_is_none(worker: FakeWorker, body: bytes) -> None:
    worker.answer = Answer(200, body)

    assert refusal(worker).kind == "invalid_answer"


def test_a_job_id_that_would_lead_elsewhere(worker: FakeWorker) -> None:
    data = {"id": "../info", "kind": "batch", "state": "queued", "total": 1, "status_url": "x"}
    worker.answer = Answer(202, json.dumps({"status": "success", "data": data}).encode())

    assert refusal(worker, lambda client: client.submit([PAGE], OPTIONS)).kind == "invalid_answer"


def test_an_answer_over_the_limit(worker: FakeWorker, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "MAX_ANSWER_BYTES", 3000)
    monkeypatch.setattr(client_module, "MAX_SMALL_BYTES", 1000)
    worker.answer = Answer(200, b" " * 1001)
    assert refusal(worker).kind == "invalid_answer"

    outcomes: list[object] = []

    async def of_a_job(client: WorkerClient) -> None:
        for size in (2000, 3001):
            worker.answer = Answer(200, info_body(worker).ljust(size))
            try:
                await client.job("job-1")
            except WorkerError as error:
                outcomes.append(error.__suppress_context__ and error.kind)

    call(worker, of_a_job)
    assert outcomes == ["invalid_answer"] * 2  # the first one is read, but it is no job


def test_the_limits_leave_room_beside_the_normal_work() -> None:
    """A worker ends a part of a job at 20 MB. With 100 MB three of them filled a server."""
    assert 21_000_000 < client_module.MAX_ANSWER_BYTES <= 25_000_000
    assert client_module.MAX_SMALL_BYTES <= 1_000_000
    assert MAX_VALUES <= 1_000_000


@pytest.mark.parametrize("where", ["links", "site"])
def test_many_small_values_are_refused_before_they_are_parsed(
    worker: FakeWorker, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """A MB of them takes up to 170 MB once it is parsed."""
    monkeypatch.setattr(client_module, "MAX_VALUES", 1000)
    many: object = [{}] * 1000
    if where == "site":
        many = {"role": "sitemap", "parent": None, "sitemap": {"children": many}}
    worker.outcomes[PAGE] = [done(**{where: many})]

    async def read(client: WorkerClient) -> object:
        return await client.job(await client.submit([PAGE], OPTIONS))

    assert refusal(worker, read).kind == "invalid_answer"

    # The same signs within a text take no more than the text.
    worker.outcomes[PAGE] = [done(content='{"a": [1, 2]}, ' * 1000)]
    assert call(worker, read)


def info_body(worker: FakeWorker) -> bytes:
    return httpx.get(
        f"{worker.url}/v1/info",
        headers={"Authorization": f"Bearer {worker.key}", "Accept-Encoding": "identity"},
        trust_env=False,
    ).content


def test_a_compressed_answer(worker: FakeWorker) -> None:
    packed = gzip.compress(info_body(worker))
    worker.calls.clear()
    worker.answer = Answer(200, packed, {"Content-Encoding": "GZIP"})

    assert call(worker, lambda client: client.info()).version == worker.version
    assert worker.calls[0].headers["accept-encoding"] == "gzip"

    for body in (packed[:-9], packed + b"more", b"plain", b""):
        worker.answer = Answer(200, body, {"Content-Encoding": "gzip"})
        assert refusal(worker).kind == "invalid_answer"


@pytest.mark.parametrize("encoding", ["gzip, gzip", "br", "deflate", "gzip, br"])
def test_another_compression_is_refused(worker: FakeWorker, encoding: str) -> None:
    """Stacked layers could blow up a small answer far beyond the limit."""
    packed = gzip.compress(gzip.compress(info_body(worker)))
    worker.answer = Answer(200, packed, {"Content-Encoding": encoding})

    assert refusal(worker).kind == "invalid_answer"


def test_the_limit_counts_after_decompression(
    worker: FakeWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = info_body(worker)
    monkeypatch.setattr(client_module, "MAX_SMALL_BYTES", len(body))
    worker.answer = Answer(200, gzip.compress(body), {"Content-Encoding": "gzip"})
    assert call(worker, lambda client: client.info())

    worker.answer = Answer(200, gzip.compress(body + b" "), {"Content-Encoding": "gzip"})
    assert refusal(worker).kind == "invalid_answer"


def test_a_redirect_is_not_followed(worker: FakeWorker) -> None:
    worker.answer = Answer(307, headers={"Location": f"{worker.url}/v1/info?moved"})

    error = refusal(worker)

    assert (error.kind, error.status) == ("invalid_answer", 307)
    assert len(worker.calls) == 1


def test_a_proxy_of_the_environment_is_not_used(
    worker: FakeWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    assert call(worker, lambda client: client.info())


def test_the_base_url_may_have_a_path() -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(503, stream=httpx.ByteStream(b""))

    async def run() -> None:
        transport = httpx.MockTransport(answer)
        async with WorkerClient("https://example.org/api", "key", transport=transport) as client:
            await client.info()

    with pytest.raises(WorkerError):
        asyncio.run(run())
    assert seen == ["https://example.org/api/v1/info"]


def test_the_key_is_in_no_error_and_no_log_line(
    worker: FakeWorker, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("DEBUG", "json")
    key = "a-very-secret-key"

    wrong = refusal(worker, key=key)
    worker.answer = Answer(422, json.dumps({"error": {"message": key}}).encode())
    echoed = refusal(worker, key=key)
    worker.die()
    down = refusal(worker, key=key)

    for error in (wrong, echoed, down):
        assert key not in "".join(traceback.format_exception(error))
        assert error.__cause__ is None
    assert key not in repr(WorkerClient(worker.url, key))
    out = capsys.readouterr().out
    assert key not in out
    assert "HTTP Request" not in out  # httpx is muted
    assert "httpcore" not in out


# A large answer


@pytest.mark.parametrize(("size", "threads"), [(1_100_000, 1), (1000, 0)])
def test_a_large_answer_is_read_in_a_thread(
    worker: FakeWorker, monkeypatch: pytest.MonkeyPatch, size: int, threads: int
) -> None:
    calls: list[object] = []
    to_thread = asyncio.to_thread

    async def counted(function: Callable[..., object], *given: object) -> object:
        calls.append(function)
        return await to_thread(function, *given)

    monkeypatch.setattr(asyncio, "to_thread", counted)
    worker.outcomes[PAGE] = [done(content="x" * size)]

    async def read(client: WorkerClient) -> str | None:
        page = await client.job(await client.submit([PAGE], OPTIONS))
        (item,) = page.items
        assert item.result
        assert item.result.data
        return item.result.data.content

    assert call(worker, read) == "x" * size
    assert len(calls) == threads


# Screenshots


async def shoot(client: WorkerClient) -> ScreenshotResult:
    return await client.screenshot(PAGE)


async def shoot_and_fetch(client: WorkerClient) -> bytes:
    found = await client.screenshot(PAGE)
    assert found.data is not None
    assert found.data.screenshot is not None
    return await client.picture(found.data.screenshot)


def test_a_screenshot_and_its_picture(worker: FakeWorker) -> None:
    assert call(worker, shoot_and_fetch) == PICTURE
    call(worker, lambda client: client.screenshot(PAGE, contract=True, enforce=True))
    call(worker, lambda client: client.screenshot(PAGE, enforce=True))

    plain, contract, enforced = worker.screenshots
    assert plain == {
        "url": PAGE,
        "full_page": False,
        "viewport": {"width": 1280, "height": 800},
        "format": "webp",
        "width": 800,
    }
    assert contract == plain | {"compliance": "ignore", "unblock": True}
    assert enforced == plain | {"compliance": "enforce"}


def test_a_page_without_a_screenshot(worker: FakeWorker) -> None:
    worker.shot_outcomes[PAGE] = [failed("target_http_error", upstream_status=503)]

    result = call(worker, shoot)

    assert (result.status, result.error_code) == ("failed", "target_busy")
    assert result.data is not None
    assert result.data.screenshot is None


@pytest.mark.parametrize(
    "content",
    [
        b"<!doctype html><title>Welcome</title>",
        b"",
        b"\x89PNG\r\n\x1a\n" + bytes(100),
        PICTURE[:-10],
        PICTURE + b"more",
        b"RIFF\x04\x00\x00\x00WEBP",  # a head without a picture
    ],
)
def test_a_picture_that_is_none(worker: FakeWorker, content: bytes) -> None:
    worker.pictures[PAGE] = content

    assert refusal(worker, shoot_and_fetch).kind == "invalid_answer"


def test_a_picture_over_the_limit(worker: FakeWorker, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client_module.MAX_PICTURE_BYTES == 5_000_000
    monkeypatch.setattr(client_module, "MAX_PICTURE_BYTES", len(PICTURE))
    assert call(worker, shoot_and_fetch) == PICTURE

    monkeypatch.setattr(client_module, "MAX_PICTURE_BYTES", len(PICTURE) - 1)
    assert refusal(worker, shoot_and_fetch).kind == "invalid_answer"


def test_a_picture_that_is_gone(worker: FakeWorker) -> None:
    async def late(client: WorkerClient) -> None:
        found = await client.screenshot(PAGE)
        worker.forget_jobs()
        assert found.data is not None
        assert found.data.screenshot is not None
        await client.picture(found.data.screenshot)

    assert refusal(worker, late).kind == "gone"


@pytest.mark.parametrize(
    "url",
    [
        "https://elsewhere.example/v1/jobs/1/artifacts/screenshot.webp",
        "//elsewhere.example/v1/jobs/1/artifacts/screenshot.webp",
        "/v1/jobs/../artifacts/screenshot.webp",
        "/v1/jobs/1/artifacts/../../info",
        "/v1/jobs/1/artifacts/screenshot.webp?x=1",
        "/v1/jobs/1/artifacts/screenshot.webp\n",
    ],
)
def test_a_picture_that_would_lead_elsewhere(worker: FakeWorker, url: str) -> None:
    result = {
        "status": "success",
        "data": {"final_url": PAGE, "upstream_status": 200, "screenshot": {"url": url}},
        "error": None,
    }
    worker.answers["POST", "/v1/screenshot"] = Answer(200, json.dumps(result).encode())

    assert refusal(worker, shoot_and_fetch).kind == "invalid_answer"
    assert [one.path for one in worker.calls] == ["/v1/screenshot"]

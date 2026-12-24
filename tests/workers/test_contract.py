"""The client and the fake worker keep to the stored API description of the worker."""

import asyncio
import types
import typing
from typing import Any, Literal, get_args

import httpx
import pytest
from pydantic import BaseModel

from fakes import contract
from fakes.site import FakePage, FakeSite
from fakes.worker import PICTURE, FakeWorker, done, failed
from harvester.sources.search import MAX_TERM, MOST_PAGES
from harvester.workers import client
from harvester.workers.client import ExtractOptions, Selector, SiteOptions
from harvester.workers.errors import WorkerError

PAGE = "https://example.org/a"


def resolve(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The alternatives of a schema, without null and with references followed."""
    if "$ref" in schema:
        return resolve(contract.SCHEMAS[schema["$ref"].rsplit("/", 1)[1]])
    if "anyOf" in schema:
        return [one for part in schema["anyOf"] for one in resolve(part)]
    return [] if schema.get("type") == "null" else [schema]


def check_model(model: type[BaseModel], schema: dict[str, Any], *, answer: bool) -> None:
    """Every field of ``model`` exists in ``schema``; one that must be there always is (in an
    answer), and every value of a ``Literal`` is known to the worker."""
    for name, info in model.model_fields.items():
        where = f"{model.__name__}.{name}"
        assert name in schema["properties"], where
        if answer and info.is_required():
            assert name in schema["required"], where
        check_type(info.annotation, resolve(schema["properties"][name]), where, answer=answer)


def check_type(kind: Any, schemas: list[dict[str, Any]], where: str, *, answer: bool) -> None:
    origin = typing.get_origin(kind)
    if isinstance(kind, typing.TypeAliasType):
        check_type(kind.__value__, schemas, where, answer=answer)
    elif origin is Literal:
        values = [value for schema in schemas for value in schema.get("enum", [])]
        if answer:  # nothing the worker says may surprise the client
            assert set(typing.get_args(kind)) == set(values), where
        else:
            assert set(typing.get_args(kind)) <= set(values), where
    elif origin in (typing.Union, types.UnionType):
        for part in typing.get_args(kind):
            if part is not type(None):
                check_type(part, schemas, where, answer=answer)
    elif origin is tuple:
        (schema,) = schemas
        assert schema["type"] == "array", where
        check_type(typing.get_args(kind)[0], resolve(schema["items"]), where, answer=answer)
    elif isinstance(kind, type) and issubclass(kind, BaseModel):
        (schema,) = schemas
        check_model(kind, schema, answer=answer)
    elif kind in (str, int, bool):
        names = {str: "string", int: "integer", bool: "boolean"}
        assert {schema["type"] for schema in schemas} == {names[kind]}, where


@pytest.mark.parametrize(
    ("method", "path", "status", "model"),
    [
        ("get", "/v1/info", "200", client.WorkerInfo),
        ("post", "/v1/batch", "202", client.JobAccepted),
        ("post", "/v1/site-structure", "202", client.JobAccepted),
        ("get", "/v1/jobs/{job_id}", "200", client.JobPage),
        ("delete", "/v1/jobs/{job_id}", "200", client.JobDeleted),
    ],
)
def test_every_route_and_field_the_client_reads(
    method: str, path: str, status: str, model: type[BaseModel]
) -> None:
    answer = contract.SPEC["paths"][path][method]["responses"][status]
    (envelope,) = resolve(answer["content"]["application/json"]["schema"])
    (data,) = resolve(envelope["properties"]["data"])

    check_model(model, data, answer=True)


def test_an_extraction_is_the_whole_answer() -> None:
    answer = contract.SPEC["paths"]["/v1/extract"]["post"]["responses"]["200"]
    (envelope,) = resolve(answer["content"]["application/json"]["schema"])

    check_model(client.PageResult, envelope, answer=True)


def test_a_screenshot_and_its_picture() -> None:
    answer = contract.SPEC["paths"]["/v1/screenshot"]["post"]["responses"]["200"]
    (envelope,) = resolve(answer["content"]["application/json"]["schema"])
    check_model(client.ScreenshotResult, envelope, answer=True)

    picture = contract.SPEC["paths"]["/v1/jobs/{job_id}/artifacts/{name}"]["get"]["responses"]
    assert "image/webp" in picture["200"]["content"]


def test_a_search_is_the_whole_answer() -> None:
    answer = contract.SPEC["paths"]["/v1/search"]["post"]["responses"]["200"]
    (envelope,) = resolve(answer["content"]["application/json"]["schema"])
    check_model(client.SearchResult, envelope, answer=True)
    limits = contract.SCHEMAS["InfoLimits"]["properties"]
    assert "search_max_results" in limits


@pytest.mark.parametrize("time_range", [None, *get_args(client.TimeRange.__value__)])
@pytest.mark.parametrize("language", [None, "de", "de-AT"])
def test_every_payload_of_a_search(time_range: Any, language: str | None) -> None:
    longest = "x" * MAX_TERM
    for most in (None, 1, 50):
        body = client.search_payload(
            longest, page=MOST_PAGES, language=language, time_range=time_range, most=most
        )
        assert contract.problems("SearchRequest", body) == []


@pytest.mark.parametrize("contract_mode", [False, True])
@pytest.mark.parametrize("enforce", [False, True])
def test_every_payload_of_a_screenshot(contract_mode: bool, enforce: bool) -> None:
    body = client.screenshot_payload(PAGE, contract=contract_mode, enforce=enforce)

    assert contract.problems("ScreenshotRequest", body) == []


def test_the_check_finds_a_difference() -> None:
    class Renamed(BaseModel):
        versions: str

    class Other(BaseModel):
        role: Literal["user", "admin", "owner"]

    for model in (Renamed, Other):
        with pytest.raises(AssertionError):
            check_model(model, contract.SCHEMAS["InfoData"], answer=True)


def test_the_offset_of_a_job_page() -> None:
    parameters = contract.SPEC["paths"]["/v1/jobs/{job_id}"]["get"]["parameters"]
    assert {"offset"} <= {one["name"] for one in parameters if one["in"] == "query"}


@pytest.mark.parametrize("mode", ["fast", "auto", "browser"])
@pytest.mark.parametrize("format", ["markdown", "text"])
@pytest.mark.parametrize("contract_mode", [False, True])
def test_every_payload(mode: Any, format: Any, contract_mode: bool) -> None:
    options = ExtractOptions(
        mode=mode,
        format=format,
        contract=contract_mode,
        links=True,
        languages=("de",),
        selectors={"a": Selector(css="h1", attr="id", all=True), "b": Selector(css="h2")},
    )
    for one in (options, ExtractOptions(mode=mode, format=format, contract=contract_mode)):
        body = one.payload([PAGE])
        assert contract.problems("BatchRequest", body) == []
        assert body.get("structured", {}).get("strategy") != "auto"


@pytest.mark.parametrize("scope", ["host", "path"])
@pytest.mark.parametrize(
    ("contract_mode", "enforce", "compliance"),
    [(True, True, "ignore"), (False, True, "enforce"), (False, False, None)],
)
def test_every_payload_of_a_site_structure(
    scope: Any, contract_mode: bool, enforce: bool, compliance: str | None
) -> None:
    options = SiteOptions(depth=3, max_pages=200, scope=scope, contract=contract_mode)
    body = options.payload(PAGE, enforce=enforce)

    assert contract.problems("SiteStructureRequest", body) == []
    assert body.get("compliance") == compliance
    assert (body["discovery"], body["apis"], body["metadata"]) == ("sitemap_first", True, False)


NET = "https://example.net"
SITE = FakeSite(
    pages={
        f"{NET}/": FakePage("Start", [(f"{NET}/a.pdf", "File"), ("https://other.example/", "")]),
        f"{NET}/bad": FakePage(error="bot_protection"),
    },
    listed=[f"{NET}/index.xml", f"{NET}/gone.xml"],
    indexes={f"{NET}/index.xml": [f"{NET}/one.xml", "https://other.example/two.xml"]},
    sitemaps={f"{NET}/one.xml": [f"{NET}/1", {"loc": f"{NET}/2", "title": "Two"}, f"{NET}/3"]},
    feeds={f"{NET}/feed": [f"{NET}/1"]},
    wordpress={"posts": [f"{NET}/1"]},
    drupal={"article": [f"{NET}/1"]},
    part_size=2,
)


def test_the_fake_worker_answers_as_the_service() -> None:
    """Every answer of the fake is one that the description allows."""

    async def run(worker: FakeWorker) -> None:
        headers = {"authorization": f"Bearer {worker.key}", "x-client-trace-id": "trace-1"}
        async with httpx.AsyncClient(base_url=worker.url, headers=headers, trust_env=False) as http:

            async def answer(method: str, path: str, schema: str, status: int, **more: Any) -> Any:
                response = await http.request(method, path, **more)
                body = response.json()
                assert response.status_code == status
                assert contract.problems(schema, body) == []
                assert body["trace_id"] == "trace-1"
                return body

            await answer("GET", "/v1/info", "Envelope_InfoData_", 200)
            await answer("GET", "/v1/info", "ErrorEnvelope", 401, headers={"authorization": "x"})
            await answer("GET", "/v1/nothing", "ErrorEnvelope", 404)
            body = ExtractOptions(selectors={"a": Selector(css="h1")}).payload(
                [PAGE, PAGE + "1", PAGE + "2"]
            )
            worker.outcomes[PAGE + "1"] = [failed("timeout", retryable=True, retry_after=3)]
            worker.outcomes[PAGE + "2"] = [
                failed("content_too_short", status="partial"),
                done(title="Second"),
            ]
            await answer(
                "POST", "/v1/batch", "ErrorEnvelope", 422, json={**body, "structure": None}
            )
            await answer("POST", "/v1/batch", "ErrorEnvelope", 422, content=b"{")
            worker.hold()
            accepted = await answer("POST", "/v1/batch", "Envelope_JobAccepted_", 202, json=body)
            path = accepted["data"]["status_url"]
            running = await answer("GET", path, "Envelope_JobView_", 200)
            assert [item["state"] for item in running["data"]["items"]] == ["pending"] * 3
            worker.release()
            finished = await answer("GET", path, "Envelope_JobView_", 200)
            assert finished["status"] == "partial"
            assert finished["data"]["progress"] == {
                "total": 3,
                "done": 3,
                "success": 1,
                "partial": 1,
                "failed": 1,
            }
            paged = await answer("GET", f"{path}?offset=1&limit=1", "Envelope_JobView_", 200)
            assert paged["data"]["next_offset"] == 2
            await answer("GET", f"{path}?limit=501", "ErrorEnvelope", 422)

            await answer(
                "POST", "/v1/extract", "Envelope_ExtractResult_", 200, json={"url": PAGE + "3"}
            )
            await answer("POST", "/v1/extract", "ErrorEnvelope", 422, json={"urls": [PAGE]})
            shot = await answer(
                *("POST", "/v1/screenshot", "Envelope_ScreenshotResult_", 200),
                json=client.screenshot_payload(PAGE + "4"),
            )
            picture = await http.get(shot["data"]["screenshot"]["url"])
            assert (picture.status_code, picture.content) == (200, PICTURE)
            worker.shot_outcomes[PAGE + "4"] = [failed("timeout", retryable=True)]
            await answer(
                *("POST", "/v1/screenshot", "Envelope_ScreenshotResult_", 200),
                json={"url": PAGE + "4"},
            )
            worker.hits["x"] = [
                PAGE,
                {"url": PAGE + "5", "snippet": "S", "published": "2026-12-20"},
            ]
            found = await answer(
                "POST", "/v1/search", "Envelope_SearchResult_", 200, json={"query": "x"}
            )
            assert [one["url"] for one in found["data"]["results"]] == [PAGE, PAGE + "5"]
            worker.engines_down = ["bing"]
            await answer("POST", "/v1/search", "Envelope_SearchResult_", 200, json={"query": "x"})
            worker.search_errors["x"] = failed("search_failed", retryable=True).error or {}
            await answer("POST", "/v1/search", "Envelope_SearchResult_", 200, json={"query": "x"})
            too_many = {"query": "x", "max_results": 51}
            await answer("POST", "/v1/search", "ErrorEnvelope", 422, json=too_many)
            gone = "/v1/jobs/0/artifacts/screenshot.webp"
            await answer("GET", gone, "ErrorEnvelope", 404)
            for name, limit in (("depth", 5), ("max_pages", 1000)):
                too_much = {"url": PAGE, name: limit + 1}
                await answer("POST", "/v1/site-structure", "ErrorEnvelope", 422, json=too_much)
            for start in SITE.pages:
                accepted = await answer(
                    *("POST", "/v1/site-structure", "Envelope_JobAccepted_", 202),
                    json={"url": start},
                )
                site = await answer("GET", accepted["data"]["status_url"], "Envelope_JobView_", 200)
                roles = {item["result"]["data"]["site"]["role"] for item in site["data"]["items"]}
                assert roles == {"page", "robots", "sitemap", "sitemap_part"}

            only_failed = {"urls": [PAGE + "1"]}
            accepted = await answer(
                "POST", "/v1/batch", "Envelope_JobAccepted_", 202, json=only_failed
            )
            all_failed = await answer(
                "GET", accepted["data"]["status_url"], "Envelope_JobView_", 200
            )
            assert all_failed["status"] == "failed"
            assert all_failed["error"]["code"] == "timeout"

            await answer("DELETE", path, "Envelope_JobDeleted_", 200)
            await answer("DELETE", path, "ErrorEnvelope", 404)

            worker.hold()
            for _ in range(worker.max_open_jobs):
                await answer("POST", "/v1/batch", "Envelope_JobAccepted_", 202, json=body)
            refused = await http.post("/v1/batch", json=body)
            assert (refused.status_code, refused.headers["retry-after"]) == (429, "60")
            worker.features["jobs"] = False
            await answer("POST", "/v1/batch", "ErrorEnvelope", 400, json=body)

    with FakeWorker() as worker:
        worker.sites["example.net"] = SITE
        asyncio.run(run(worker))
        assert len(worker.batches) == 2 + worker.max_open_jobs
        assert len(worker.page_times("example.org")) == 3 * (1 + worker.max_open_jobs) + 4


@pytest.mark.parametrize(
    ("role", "choice", "default", "asked", "status"),
    [
        ("admin", False, "enforce", "ignore", 202),
        ("user", True, "enforce", "ignore", 403),
        ("user", True, "ignore", "ignore", 202),
        ("user", True, "report", "enforce", 202),
        ("user", False, "report", "enforce", 403),
        ("user", False, "enforce", "enforce", 202),
        ("user", False, "report", None, 202),
    ],
)
def test_the_fake_worker_knows_who_may_choose_the_compliance(
    role: str, choice: bool, default: str, asked: str | None, status: int
) -> None:
    with FakeWorker(role=role) as worker:
        worker.features |= {"compliance_choice": choice, "compliance_default": default}
        answer = httpx.post(
            f"{worker.url}/v1/batch",
            json={"urls": [PAGE]} | ({} if asked is None else {"compliance": asked}),
            headers={"authorization": f"Bearer {worker.key}"},
            trust_env=False,
        )

        assert answer.status_code == status


def test_the_latency_and_the_rate_limit_follow_the_clock() -> None:
    now = 120.0

    async def run(worker: FakeWorker) -> None:
        nonlocal now
        async with client.WorkerClient(worker.url, worker.key) as worker_client:
            job_id = await worker_client.submit([PAGE], ExtractOptions())
            assert (await worker_client.job(job_id)).state == "running"
            now += 2.5
            assert (await worker_client.job(job_id)).state == "completed"
            with pytest.raises(WorkerError) as caught:
                await worker_client.info()
            assert caught.value.retry_after == 58  # until the minute is over
            now += 57.5
            await worker_client.info()

    with FakeWorker(latency=2.5, rate_limit_per_minute=3, clock=lambda: now) as worker:
        asyncio.run(run(worker))
        assert worker.page_times("example.org") == [120.0]

"""The client for OpenAI-compatible endpoints."""

import asyncio
import gzip
import json
import traceback
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from fakes.llm import FakeLlm, Reply, failure
from harvester.llm import client as client_module
from harvester.llm.client import MOST_TOKENS, Completion, LlmClient, Profile, ToolCall, Usage, cost
from harvester.llm.errors import LlmError, LlmErrorKind

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}
MESSAGES = [
    {"role": "system", "content": "Read the page."},
    {"role": "user", "content": "A secret page text."},
]


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


def profile(llm: FakeLlm, **changes: Any) -> Profile:
    values: dict[str, Any] = {"id": 1, "name": "One", "base_url": llm.url, "key": llm.key}
    values |= {"model": "gpt-6-luna", "reasoning_effort": "none"}
    return Profile(**values | changes)


def ask(used: Profile, schema: dict[str, Any] | None = SCHEMA, tools: Any = None) -> Completion:
    async def call() -> Completion:
        async with LlmClient(used) as client:
            return await client.complete(MESSAGES, schema, max_tokens=500, tools=tools)

    return asyncio.run(call())


def error_of(used: Profile) -> LlmError:
    with pytest.raises(LlmError) as caught:
        ask(used)
    return caught.value


def test_a_strict_schema(llm: FakeLlm) -> None:
    llm.reply = lambda _: Reply('{"title": "T"}', input=1200, cached=1000, written=100, output=30)

    done = ask(profile(llm))

    assert json.loads(done.text) == {"title": "T"}
    assert done.usage == Usage(input=1200, cached=1000, output=30, written=100)
    assert (done.model, done.finish_reason) == ("gpt-6-luna-2026-11-01", "stop")
    assert done.tool_calls == ()
    (body,) = llm.bodies
    assert body == {
        "model": "gpt-6-luna",
        "messages": MESSAGES,
        "max_completion_tokens": 500,
        "reasoning_effort": "none",
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
        },
    }


def test_the_other_modes_put_the_schema_behind_the_constant_part(llm: FakeLlm) -> None:
    ask(profile(llm, mode="json"))
    ask(profile(llm, mode="plain"))

    first, second = llm.bodies
    assert first["response_format"] == {"type": "json_object"}
    assert "response_format" not in second
    for body in (first, second):
        system, user = body["messages"]
        assert system["content"].startswith("Read the page.\n\n")
        assert system["content"].endswith(
            json.dumps(SCHEMA, ensure_ascii=False, separators=(",", ":"))
        )
        assert user == MESSAGES[1]
    assert MESSAGES[0]["content"] == "Read the page."


def test_without_a_schema_and_with_tools(llm: FakeLlm) -> None:
    tool = {"type": "function", "function": {"name": "find", "parameters": SCHEMA}}
    called = {"id": "c1", "type": "function", "function": {"name": "find", "arguments": "{}"}}
    llm.reply = lambda _: Reply(None, finish_reason="tool_calls", tool_calls=(called,))

    done = ask(profile(llm, mode="json"), None, [tool])

    assert done.tool_calls == (ToolCall("c1", "find", "{}"),)
    assert done.text == ""
    assert llm.bodies[0]["tools"] == [tool]
    assert "response_format" not in llm.bodies[0]
    assert llm.bodies[0]["messages"] == MESSAGES


def test_every_call_of_a_tool_has_an_id_of_its_own(llm: FakeLlm) -> None:
    """Some servers leave it empty or out, or give all the same one."""
    calls = tuple(
        {"function": {"name": "find", "arguments": "{}"}, **more}
        for more in (
            {"id": ""},
            {},
            {"id": "c"},
            {"id": "c"},
        )
    )
    llm.reply = lambda _: Reply(None, tool_calls=calls)
    ids = [one.id for one in ask(profile(llm), None, [{}]).tool_calls]
    assert len(set(ids)) == 4
    assert all(ids)
    assert ids[2] == "c"


@pytest.mark.parametrize(
    ("message", "about"),
    [
        ("Unsupported: 'tools'", "tools"),
        ("tool_choice is not known", "tools"),
        ("Function tools with reasoning_effort are not supported", "tools"),
        ("Unsupported: 'reasoning_effort'", "effort"),
        ("Bad request", None),
    ],
)
def test_a_server_that_takes_no_tools(llm: FakeLlm, message: str, about: str | None) -> None:
    llm.failures = [failure(400, None, message)] * 2
    with pytest.raises(LlmError) as caught:
        ask(profile(llm), None, [{}])
    assert (caught.value.kind, caught.value.about) == ("bad_request", about)
    assert error_of(profile(llm)).about != "tools"  # there were none


def test_what_the_check_found_out_decides_what_is_sent(llm: FakeLlm) -> None:
    ask(profile(llm, sends_effort=False, limit_name="max_tokens"))
    ask(profile(llm, reasoning_effort=None))

    first, second = llm.bodies
    assert first["max_tokens"] == 500
    assert "max_completion_tokens" not in first
    assert "reasoning_effort" not in first
    assert "reasoning_effort" not in second


def test_openai_is_asked_not_to_keep_the_calls() -> None:
    """Other servers may not know ``store``."""
    known = Profile(id=1, name="O", base_url="https://api.openai.com/v1", model="m", key="k")
    assert client_module.request_of(known, MESSAGES, None, 5)["store"] is False
    other = replace(known, base_url="https://api.openai.com.example.org/v1")
    assert "store" not in client_module.request_of(other, MESSAGES, None, 5)


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (failure(401, "invalid_api_key"), "auth"),
        (failure(403), "auth"),
        (failure(402), "quota"),
        (failure(429, "insufficient_quota"), "quota"),
        (failure(429, "billing_not_active"), "quota"),
        (failure(429, None, type_="insufficient_quota"), "quota"),
        (failure(429, "rate_limit_exceeded"), "rate_limit"),
        (
            JSONResponse(
                [{"error": {"code": 400, "message": "API key not valid. Pass one."}}], 400
            ),
            "auth",
        ),
        (Response(b"[" * 100_000, media_type="application/json"), "server"),
        (failure(404, "model_not_found"), "not_found"),
        (failure(400, "model_not_found"), "not_found"),
        (failure(400), "bad_request"),
        (failure(422), "bad_request"),
        (failure(400, "content_filter"), "refused"),
        (failure(500), "server"),
        (failure(503), "server"),
        (failure(408), "timeout"),
        (failure(504), "timeout"),
        (RedirectResponse("https://elsewhere.example/v1/chat/completions", 307), "not_found"),
        (HTMLResponse("<h1>Hello</h1>"), "not_found"),
        (JSONResponse({"hello": "world"}), "not_found"),
        (JSONResponse([1]), "not_found"),
        (JSONResponse({"error": {"code": 502, "message": "x"}}), "server"),
        (JSONResponse({"choices": [{"message": None}]}), "server"),
        (Response(b'{"choices": [', media_type="application/json"), "server"),
        (JSONResponse({"detail": "x"}, 400), "bad_request"),
        (JSONResponse({"error": "just text"}, 400), "bad_request"),
    ],
)
def test_each_error_has_a_kind(llm: FakeLlm, answer: Response, kind: LlmErrorKind) -> None:
    llm.failures = [answer]
    assert error_of(profile(llm)).kind == kind
    assert len(llm.bodies) == 1  # it is not tried again by itself


@pytest.mark.parametrize(
    ("header", "seconds"), [("3", 3.0), (None, None), ("soon", None), ("999999", 3600.0)]
)
def test_the_wait_of_a_429(llm: FakeLlm, header: str | None, seconds: float | None) -> None:
    llm.failures = [failure(429, retry_after=header)]
    assert error_of(profile(llm)).retry_after == seconds


def test_a_wait_in_milliseconds(llm: FakeLlm) -> None:
    answer = failure(429)
    answer.headers["retry-after-ms"] = "1500"
    llm.failures = [answer]
    assert error_of(profile(llm)).retry_after == 1.5


@pytest.mark.parametrize(
    "answer",
    [
        failure(
            429,
            "rate_limit_exceeded",
            "Request too large for m on tokens per min (TPM): Limit 30000, Requested 40000.",
            retry_after="3",
        ),
        failure(400, "context_length_exceeded", "Reduce the length, or max_tokens."),
        failure(400, None, "This model's maximum context length is 4096 tokens."),
        failure(413),
    ],
)
def test_a_request_that_is_too_large_does_not_wait(llm: FakeLlm, answer: Response) -> None:
    llm.failures = [answer, failure(400)]
    error = error_of(profile(llm))
    assert (error.kind, error.too_large) == ("bad_request", True)
    assert (error.retry_after, error.about) == (None, None)
    assert not error_of(profile(llm)).too_large


def test_a_tool_call_with_nothing_in_the_place_of_its_id(llm: FakeLlm) -> None:
    function = {"name": "f", "arguments": None}
    llm.reply = lambda _: Reply(tool_calls=({"id": None, "function": function},))
    (call,) = ask(profile(llm)).tool_calls
    assert (call.name, call.arguments) == ("f", "")
    assert call.id


def test_answers_that_are_none_are_paid_all_the_same(llm: FakeLlm) -> None:
    paid = Usage(input=1200, cached=1000, output=30)
    llm.reply = lambda _: Reply("{", finish_reason="length")
    error = error_of(profile(llm))
    assert (error.kind, error.usage) == ("cut_off", paid)

    llm.reply = lambda _: Reply(None, refusal="I cannot help with that.")
    error = error_of(profile(llm))
    assert (error.kind, error.usage) == ("refused", paid)

    llm.reply = lambda _: Reply("", finish_reason="content_filter")
    assert error_of(profile(llm)).kind == "refused"


def test_no_answer(llm: FakeLlm, monkeypatch: pytest.MonkeyPatch) -> None:
    used = profile(llm)
    llm.latency = 5
    with monkeypatch.context() as patch:
        patch.setattr(client_module, "TOTAL_SECONDS", 0.05)
        assert error_of(used).kind == "timeout"
    llm.die()
    assert error_of(used).kind == "unreachable"


def of_size(size: int) -> bytes:
    text = json.dumps({"choices": [{"message": {"content": "x"}}]})
    return text.replace('"x"', '"' + "x" * (size - len(text) + 1) + '"').encode()


def test_an_answer_that_would_fill_the_memory(
    llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """600 MB fit into 600 kB, and the SDK takes them all."""
    assert client_module.MAX_ANSWER_BYTES <= 4_000_000
    monkeypatch.setattr(client_module, "MAX_ANSWER_BYTES", 10_000)
    packed = {"content-encoding": "gzip"}
    llm.failures = [
        Response(of_size(10_000)),
        Response(gzip.compress(of_size(10_000)), 200, packed),
    ]
    assert ask(profile(llm)).text == ask(profile(llm)).text
    assert {one["accept-encoding"] for one in llm.headers} == {"gzip"}

    for answer in (
        Response(of_size(10_001)),
        Response(gzip.compress(of_size(10_001)), 200, packed),
        Response(gzip.compress(of_size(10_001)), 400, packed),  # an error is read as well
        Response(
            gzip.compress(gzip.compress(of_size(100))), 200, {"content-encoding": "gzip, gzip"}
        ),
        Response(b"{}", 200, {"content-encoding": "br"}),
        Response(b"none", 200, packed),
        Response(b'{"choices": [' + b"{}," * 3000 + b"{}]}"),
    ):
        monkeypatch.setattr(client_module, "_MAX_VALUES", 5000)
        llm.failures = [answer]
        assert error_of(profile(llm)).kind == "server"


def test_a_call_can_be_broken_off(llm: FakeLlm) -> None:
    llm.latency = 60

    async def call() -> None:
        async with LlmClient(profile(llm)) as client:
            task = asyncio.create_task(client.complete(MESSAGES, None, max_tokens=5))
            while not llm.bodies:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
            task.cancel()
            await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(call())


def test_usage_that_is_missing_or_odd(llm: FakeLlm) -> None:
    message = {"content": "x"}
    choices = [{"message": message, "finish_reason": None}]
    llm.failures = [
        JSONResponse({"choices": choices}),
        JSONResponse({"choices": choices, "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
        JSONResponse(
            {
                "choices": choices,
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": None,
                    "prompt_tokens_details": {"cached_tokens": 9},
                },
            }
        ),
    ]
    assert ask(profile(llm)).usage is None  # which is something else than nothing
    assert ask(profile(llm)).usage == Usage(input=5, output=2)
    done = ask(profile(llm))
    assert done.usage == Usage(input=5, cached=5)
    assert done.model == "gpt-6-luna"


def test_nothing_secret_in_an_error(llm: FakeLlm) -> None:
    used = profile(llm)
    assert llm.key not in repr(used)
    assert llm.key not in repr(LlmClient(used))
    llm.failures = [failure(401, None, f"wrong key {llm.key}: A secret page text.")]
    text = "".join(traceback.format_exception(error_of(used)))
    assert llm.key not in text
    assert "secret page text" not in text
    assert "401" in text


def test_the_environment_adds_nothing(llm: FakeLlm, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "org-of-the-shell")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "project-of-the-shell")
    monkeypatch.setenv("OPENAI_API_KEY", "key-of-the-shell")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    ask(profile(llm))
    assert "of-the-shell" not in str(llm.headers)


def test_cost() -> None:
    luna = Profile(
        id=1,
        name="L",
        base_url="https://a.example",
        model="m",
        key="k",
        price_input=Decimal("0.10"),
        price_cached=Decimal("0.01"),
        price_output=Decimal("0.50"),
    )
    # The example of the design: 3,000 tokens of text, 4,000 constant ones, 600 of the answer.
    assert cost(Usage(input=7000, cached=4000, output=600), luna) == Decimal("0.00064")
    # Writing the cache costs a quarter more than reading the text.
    assert cost(Usage(input=1000, written=1000), luna) == Decimal("0.000125")
    assert cost(Usage(), luna) == 0

    dear = replace(luna, price_cached=None)
    assert cost(Usage(input=1_000_000, cached=1_000_000), dear) == Decimal("0.10")
    assert cost(Usage(input=1), replace(luna, price_output=None)) is None
    assert cost(Usage(input=1), replace(luna, price_input=None)) is None
    free = replace(luna, price_input=Decimal(0), price_cached=None, price_output=Decimal(0))
    assert cost(Usage(input=1), free) == 0


def test_what_no_database_could_store_is_cleaned(llm: FakeLlm) -> None:
    choices = [{"message": {"content": "a\ud800b"}, "finish_reason": "stop"}]
    usage = {
        "prompt_tokens": 10**20,
        "completion_tokens": 10**20,
        "prompt_tokens_details": {"cached_tokens": 10**19},
    }
    body = {"choices": choices, "model": "x\ud800" + "y" * 1000, "usage": usage}
    llm.failures = [Response(json.dumps(body), media_type="application/json")]
    done = ask(profile(llm))
    assert (done.text, done.model[:4], len(done.model)) == ("a?b", "x?yy", 200)
    assert done.usage == Usage(input=MOST_TOKENS, cached=MOST_TOKENS, output=MOST_TOKENS)

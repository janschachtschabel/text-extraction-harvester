"""The client for endpoints that speak OpenAI's Chat Completions, the interface that all
compatible servers have.

A call returns a `Completion` or raises `LlmError`; it is never tried again here. Older servers
differ in four things, which `profiles.check` finds out and the `Profile` then carries: how the
form of the answer is asked for (`Mode`), whether they take ``reasoning_effort``, the name of the
limit of the answer, and whether the model calls tools.
"""

import asyncio
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from importlib.metadata import version
from typing import Any, Final, Literal, Self
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
import openai
from openai import AsyncOpenAI, DefaultAsyncHttpx2Client
from pydantic import BaseModel, ValidationError

from harvester.answers import UnusableAnswerError, has_more_values, unpacked
from harvester.llm.errors import LlmError, LlmErrorKind, Setting

# How the form of an answer is asked for: as a strict JSON schema, as any JSON with the schema in
# the prompt, or by the prompt alone.
type Mode = Literal["schema", "json", "plain"]
type Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
# The second is the old name; OpenAI's reasoning models refuse it, some older servers know no other.
type LimitName = Literal["max_completion_tokens", "max_tokens"]
# How a chat uses tools: as the interface has them, or as plain answers in a form.
type ToolUse = Literal["native", "steps"]
type ChatMessage = Mapping[str, Any]

TOTAL_SECONDS: float = 120
_CONNECT_SECONDS: Final = 10
# Of an answer. The longest that is asked for has 16,000 tokens; the few values around
# the text are far below 1,000.
MAX_ANSWER_BYTES: Final = 4_000_000
_MAX_VALUES: Final = 50_000
PER_TOKEN: Final = 3.5  # characters, as in `text.fit`
MOST_TOKENS: Final = 100_000_000  # of one call that are believed; more is a broken endpoint
_MAX_MODEL: Final = 200  # characters of its name
_MAX_RETRY_AFTER: Final = 3600.0
_MILLION: Final = 1_000_000
# OpenAI's price of a token that is written to the cache, in prices of one that is read.
_CACHE_WRITE: Final = Decimal("1.25")
_OPENAI_HOST: Final = "api.openai.com"
_USER_AGENT: Final = f"text-extraction-harvester/{version('text-extraction-harvester')}"
_SCHEMA_IN_PROMPT: Final = (
    "Answer only with one JSON object that fits this JSON schema, without any other text:"
)
_KINDS: Final[dict[int, LlmErrorKind]] = {
    401: "auth",
    402: "quota",
    403: "auth",
    404: "not_found",
    405: "not_found",
    408: "timeout",
    409: "server",
    429: "rate_limit",
    504: "timeout",
}
# Codes that say more than the status, as OpenAI and others write them.
_CODES: Final[dict[str, LlmErrorKind]] = {
    "insufficient_quota": "quota",
    "billing_hard_limit_reached": "quota",
    "billing_not_active": "quota",
    "model_not_found": "not_found",
    "content_filter": "refused",
}
# What endpoints say of a request that is too long, some with a 429, and Google of a wrong key with
# a 400.
_TOO_LARGE: Final = re.compile(
    r"context_length_exceeded|request too large|request_too_large|prompt is too long|"
    r"maximum context length|exceeds? the (?:available )?context"
)
_TOOLS: Final = re.compile(r"\btools\b|tool_choice|function")
_WRONG_KEY: Final = re.compile(r"api key not valid|api_key_invalid|invalid api key")


@dataclass(frozen=True)
class Profile:
    """What a call needs to know."""

    id: int  # 0: not saved yet
    name: str
    base_url: str
    model: str
    key: str = field(repr=False)
    reasoning_effort: Effort | None = None
    calls_at_once: int = 8
    requests_per_minute: int | None = None
    price_input: Decimal | None = None  # USD per million tokens, as the next two
    price_cached: Decimal | None = None
    price_output: Decimal | None = None
    text_tokens: int = 8000
    mode: Mode | None = None  # None: not checked yet, so the strict one is tried
    sends_effort: bool = True  # False: the endpoint does not take this effort
    limit_name: LimitName = "max_completion_tokens"
    tools: ToolUse | None = None  # None: not checked yet


@dataclass(frozen=True)
class Usage:
    """Tokens. ``cached`` and ``written`` (to the cache) are parts of ``input``."""

    input: int = 0
    cached: int = 0
    output: int = 0
    written: int = 0


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON, as the model wrote it


@dataclass(frozen=True)
class Completion:
    text: str
    tool_calls: tuple[ToolCall, ...]
    usage: Usage | None  # None: the endpoint has not told it; see `paid_for`
    model: str  # as the endpoint names it
    finish_reason: str | None


def about_tokens(*parts: object) -> int:
    """How many tokens these have at most, about."""
    return int(len(json.dumps(parts, ensure_ascii=False)) / PER_TOKEN) + 1


def paid_for(
    done: Completion | LlmError,
    messages: Sequence[ChatMessage],
    schema: Mapping[str, Any] | None,
    max_tokens: int,
    tools: Sequence[Mapping[str, Any]] | None = None,
) -> Usage | None:
    """What a call has used, as the endpoint says. Some never say it; then about as much as was
    sent and has come back, or no cap would ever be reached. None: there was no answer to pay."""
    if done.usage is not None:
        return done.usage
    if isinstance(done, Completion):
        parts = [
            done.text,
            *(text for one in done.tool_calls for text in (one.name, one.arguments)),
        ]
        written = math.ceil(sum(map(len, parts)) / PER_TOKEN)
    elif done.status is None and done.kind in ("refused", "cut_off"):  # by an answer
        written = max_tokens if done.kind == "cut_off" else 0
    else:
        return None
    return Usage(input=about_tokens(messages, schema, tools), output=written)


def cost(usage: Usage, profile: Profile) -> Decimal | None:
    """USD; None without prices. Without a price for cached tokens they count like the others."""
    if profile.price_input is None or profile.price_output is None:
        return None
    cached = profile.price_input if profile.price_cached is None else profile.price_cached
    fresh = usage.input - usage.cached - usage.written + usage.written * _CACHE_WRITE
    total = fresh * profile.price_input + usage.cached * cached
    return (total + usage.output * profile.price_output) / _MILLION


# What is sent


def _with_schema(messages: Sequence[ChatMessage], schema: Mapping[str, Any]) -> list[ChatMessage]:
    """The schema at the end of the first system message: it is the same for every page, too, so
    the cache of the endpoint serves it."""
    text = f"{_SCHEMA_IN_PROMPT}\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}"
    if not messages or messages[0]["role"] != "system":
        return [{"role": "system", "content": text}, *messages]
    first, *others = messages
    return [{**first, "content": f"{first['content']}\n\n{text}"}, *others]


def request_of(
    profile: Profile,
    messages: Sequence[ChatMessage],
    schema: Mapping[str, Any] | None,
    max_tokens: int,
    tools: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The body of a call."""
    body: dict[str, Any] = {"model": profile.model, "messages": list(messages)}
    body[profile.limit_name] = max_tokens  # with what the model thinks
    if profile.reasoning_effort is not None and profile.sends_effort:
        body["reasoning_effort"] = profile.reasoning_effort
    if tools:
        body["tools"] = list(tools)
    if urlsplit(profile.base_url).hostname == _OPENAI_HOST:
        body["store"] = False  # else the settings of the account decide
    if schema is None:
        return body
    if profile.mode in (None, "schema"):
        wanted = {"name": "answer", "strict": True, "schema": schema}
        body["response_format"] = {"type": "json_schema", "json_schema": wanted}
        return body
    body["messages"] = _with_schema(messages, schema)
    if profile.mode == "json":
        body["response_format"] = {"type": "json_object"}
    return body


# What comes back. The SDK checks nothing, and compatible servers leave things out.


class _Function(BaseModel):
    name: str
    arguments: str | None = None


class _Call(BaseModel):
    id: str | None = None
    function: _Function


class _Message(BaseModel):
    content: str | None = None
    refusal: str | None = None
    tool_calls: list[_Call] | None = None


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _PromptDetails(BaseModel):
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None


class _Usage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prompt_tokens_details: _PromptDetails | None = None

    def read(self) -> Usage | None:
        if not self.prompt_tokens:  # no request has none, so this says nothing
            return None
        details = self.prompt_tokens_details or _PromptDetails()
        whole = _count(self.prompt_tokens, MOST_TOKENS)
        cached = _count(details.cached_tokens, whole)
        written = _count(details.cache_write_tokens, whole - cached)
        return Usage(whole, cached, _count(self.completion_tokens, MOST_TOKENS), written)


def _count(said: int | None, most: int) -> int:
    return min(max(said or 0, 0), most)


def whole_signs(text: str) -> str:
    """Without half characters, which JSON can carry and neither the database nor another request
    can."""
    return text.encode("utf-8", "replace").decode()


class _Body(BaseModel):
    choices: list[_Choice]
    model: str | None = None
    usage: _Usage | None = None


def _read(answer: object, profile: Profile) -> Completion:
    raw = answer.to_dict(warnings=False) if isinstance(answer, openai.BaseModel) else None
    if not isinstance(raw, dict) or not raw.get("choices"):
        # A page of some website, or an error behind a 200, as a proxy for many models sends it.
        broken = isinstance(raw, dict) and raw.get("error")
        raise LlmError("server" if broken else "not_found")
    try:
        body = _Body.model_validate(raw)
    except ValidationError:
        raise LlmError("server") from None
    choice, usage = body.choices[0], (body.usage or _Usage()).read()
    message = choice.message
    if message.refusal or choice.finish_reason == "content_filter":
        raise LlmError("refused", usage=usage)
    if choice.finish_reason == "length":
        raise LlmError("cut_off", usage=usage)
    model = whole_signs(body.model or profile.model)[:_MAX_MODEL]
    calls = _calls(message.tool_calls or ())
    return Completion(whole_signs(message.content or ""), calls, usage, model, choice.finish_reason)


def _calls(raw: Sequence[_Call]) -> tuple[ToolCall, ...]:
    """Each with an id of its own, which the answers to them have to name. Some servers send none,
    or the same one again."""
    calls: dict[str, ToolCall] = {}
    for one in raw:
        call_id = whole_signs(one.id or "")
        if not call_id or call_id in calls:
            call_id = f"call_{uuid4().hex[:24]}"
        name, arguments = whole_signs(one.function.name), whole_signs(one.function.arguments or "")
        calls[call_id] = ToolCall(call_id, name, arguments)
    return tuple(calls.values())


def _retry_after(header: str | None) -> float | None:
    """The seconds of a ``Retry-After`` header, which is a number or a date; at most an hour."""
    if header is None:
        return None
    if re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,6})?", header):
        seconds = float(header)
    else:
        try:
            moment = parsedate_to_datetime(header)
        except (ValueError, OverflowError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        seconds = max((moment - datetime.now(UTC)).total_seconds(), 0)
    return min(seconds, _MAX_RETRY_AFTER) if math.isfinite(seconds) else None


def _wait(headers: Mapping[str, str]) -> float | None:
    """What the endpoint asks for, also in the milliseconds that some servers send alone."""
    wait = _retry_after(headers.get("retry-after"))
    exact = headers.get("retry-after-ms")
    if wait is None and exact and re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,6})?", exact):
        return min(float(exact) / 1000, _MAX_RETRY_AFTER)
    return wait


def _setting_in(text: str, *, had_tools: bool) -> Setting | None:
    """The setting that a refusal is about. Tools come first: some models take them only without
    another setting, and there is a way without them."""
    if had_tools and _TOOLS.search(text):
        return "tools"
    if "reasoning_effort" in text or "reasoning effort" in text:
        return "effort"
    if "max_completion_tokens" in text or "max_tokens" in text:
        return "limit"
    if any(word in text for word in ("response_format", "json_schema", "json_object")):
        return "mode"
    return None


def _refusal(error: openai.APIStatusError, *, had_tools: bool) -> LlmError:
    status = error.status_code
    # Only searched here and never kept.
    text = f"{error.param} {str(error.body)[:5000]}".lower()
    codes = [one for one in (error.code, error.type) if isinstance(one, str)]
    kind = next((_CODES[one] for one in codes if one in _CODES), None)
    if kind is None:
        if status < 400:
            kind = "not_found"  # a redirect: the key goes to no other address
        else:
            kind = _KINDS.get(status, "server" if status >= 500 else "bad_request")
    if status == 413 or (kind in ("bad_request", "rate_limit") and _TOO_LARGE.search(text)):
        return LlmError("bad_request", status=status, too_large=True)
    if kind == "bad_request" and _WRONG_KEY.search(text):
        kind = "auth"
    return LlmError(
        kind,
        _wait(error.response.headers),
        status=status,
        about=_setting_in(text, had_tools=had_tools) if kind == "bad_request" else None,
    )


class _BoundedTransport(httpx2.AsyncBaseTransport):
    """Hands over only whole answers that cannot fill the memory; the SDK bounds neither their size
    nor what it unpacks."""

    def __init__(self) -> None:
        # What `trust_env` is about: see `LlmClient`.
        limits = openai.DEFAULT_CONNECTION_LIMITS
        self._inner = httpx2.AsyncHTTPTransport(limits=limits, trust_env=False)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self._inner.handle_async_request(request)
        try:
            assert isinstance(response.stream, httpx2.AsyncByteStream)  # noqa: S101 - as declared
            encoding = response.headers.get("content-encoding")
            content = await unpacked(response.stream, encoding, MAX_ANSWER_BYTES)
        finally:
            await response.aclose()
        if has_more_values(content, _MAX_VALUES):
            raise UnusableAnswerError
        headers = [
            (name, value)
            for name, value in response.headers.raw
            if name.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")
        ]
        return httpx2.Response(
            response.status_code, headers=headers, content=content, extensions=response.extensions
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


class LlmClient:
    """Calls with one profile, any number at the same time. Close it, or use it with ``async
    with``. How many calls go out at once, and how fast, is up to the caller."""

    def __init__(self, profile: Profile) -> None:
        self._profile = profile
        self._client = AsyncOpenAI(
            api_key=profile.key,
            base_url=profile.base_url,
            max_retries=0,
            default_headers={"User-Agent": _USER_AGENT, "Accept-Encoding": "gzip"},
            http_client=DefaultAsyncHttpx2Client(
                transport=_BoundedTransport(),
                timeout=openai.Timeout(TOTAL_SECONDS, connect=_CONNECT_SECONDS),
                follow_redirects=False,
                trust_env=False,  # no proxy of the environment: it would see the key
            ),
        )
        # The SDK takes them from the environment, which knows nothing of this profile.
        self._client.organization = self._client.project = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        schema: Mapping[str, Any] | None,
        *,
        max_tokens: int,
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> Completion:
        """One answer. With a ``schema`` it is asked for in the way that the endpoint knows; the
        caller checks it, since only the strict one is kept to. ``max_tokens`` bounds what the
        model writes and thinks."""
        body = request_of(self._profile, messages, schema, max_tokens, tools)
        # `from None`: the errors of the SDK repeat what the endpoint says, which may be parts of
        # the key or of the page.
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                answer: object = await self._client.chat.completions.create(**body)
        except (TimeoutError, openai.APITimeoutError):
            raise LlmError("timeout") from None
        except openai.APIStatusError as error:
            raise _refusal(error, had_tools=bool(tools)) from None
        except openai.APIConnectionError:
            raise LlmError("unreachable") from None
        # The first: too large. The others: JSON that is none.
        except (UnusableAnswerError, openai.OpenAIError, ValueError, RecursionError):
            raise LlmError("server") from None
        return _read(answer, self._profile)

"""An OpenAI-compatible endpoint for tests: ``POST /v1/chat/completions`` over real HTTP.

    with FakeLlm() as llm:
        llm.failures = [failure(429, retry_after="3")]
        client = LlmClient(profile(llm))

Without more it answers like OpenAI: 401 for another key, 404 for another model, and a strict
schema gets an answer that fits it (`example`). A strict schema that OpenAI would refuse, since a
property is not required or others are allowed, is a 400 here, too. With ``tools`` the answer is a
call of the first one.

**What a test can change at any time** (plain attributes):

- ``key``, ``model``;
- ``refused``: what an older server does not know, with a 400: parameters by name, and the kinds of
  ``response_format``, for example ``{"json_schema", "reasoning_effort"}``. ``names_it = False``:
  the 400 does not say which one it was;
- ``ignored``: the same, but without a word: a kind in it gets ``prose`` as the answer, and with
  ``tools`` in it no tool is called;
- ``reply``: a function from the body of a request to a `Reply`, instead of the example;
- ``failures``: raw answers for the next calls, one after the other;
- ``latency``: seconds before each answer.

**What a test can see:** ``bodies`` and ``headers`` of all calls, ``most_at_once``.
"""

import asyncio
import json
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Self

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from speed import WAIT

_WAIT_SECONDS: Final = WAIT


@dataclass(frozen=True)
class Reply:
    """What the model says, and what it used."""

    content: str | None = None
    input: int = 1200
    cached: int = 1000
    written: int = 0  # to the cache
    output: int = 30
    finish_reason: str = "stop"
    refusal: str | None = None
    tells_usage: bool = True  # some compatible servers do not
    tool_calls: tuple[dict[str, Any], ...] = ()


def called(name: str, call_id: str = "call_1", /, **arguments: Any) -> Reply:
    """An answer that only calls a tool."""
    function = {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}
    call = {"id": call_id, "type": "function", "function": function}
    return Reply(tool_calls=(call,), finish_reason="tool_calls")


def failure(
    status: int,
    code: str | None = None,
    message: str = "No.",
    *,
    retry_after: str | None = None,
    type_: str = "error",
) -> Response:
    """An error as OpenAI writes it."""
    error = {"message": message, "type": type_, "param": None, "code": code}
    headers = {} if retry_after is None else {"retry-after": retry_after}
    return JSONResponse({"error": error}, status, headers)


def example(schema: dict[str, Any], defs: dict[str, Any] | None = None) -> Any:
    """The smallest value that fits a schema: null where it may be."""
    defs = schema.get("$defs", {}) if defs is None else defs
    if "$ref" in schema:
        return example(defs[schema["$ref"].rpartition("/")[2]], defs)
    if "enum" in schema:
        return None if None in schema["enum"] else schema["enum"][0]
    if "anyOf" in schema:
        kinds = [one.get("type") for one in schema["anyOf"]]
        return None if "null" in kinds else example(schema["anyOf"][0], defs)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = "null" if "null" in kind else kind[0]
    if kind == "object":
        return {name: example(one, defs) for name, one in schema["properties"].items()}
    plain: dict[Any, Any] = {"array": [], "string": "text", "boolean": True, "null": None}
    return plain.get(kind, 0)


def _breaks_strict_rules(schema: Any) -> bool:
    if isinstance(schema, list):
        return any(map(_breaks_strict_rules, schema))
    if not isinstance(schema, dict):
        return False
    properties = schema.get("properties")
    if schema.get("type") == "object" and (
        schema.get("additionalProperties") is not False
        or set(schema.get("required", ())) != set(properties or ())
    ):
        return True
    return any(map(_breaks_strict_rules, schema.values()))


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self.ready.set()


class FakeLlm:
    """See the module. Use it as a context manager, or call ``revive()`` and ``die()``."""

    def __init__(self, *, key: str = "sk-fake-4711", model: str = "gpt-6-luna") -> None:
        self.key = key
        self.model = model
        self.refused: set[str] = set()
        self.names_it = True
        self.ignored: set[str] = set()
        self.prose = "The capital of France is Paris."
        self.reply: Callable[[dict[str, Any]], Reply] | None = None
        self.failures: list[Response] = []
        self.latency = 0.0
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.most_at_once = 0
        self._at_once = 0
        self._port = 0
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._app = Starlette(
            routes=[Route("/v1/chat/completions", self._completions, methods=["POST"])]
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}/v1"

    def __enter__(self) -> Self:
        self.revive()
        return self

    def __exit__(self, *_: object) -> None:
        self.die()

    def revive(self) -> None:
        """Listen, on the same port as before."""
        if self._server is not None:
            return
        # With the protocol, since asyncio sends small answers at once only on a socket that names
        # it; otherwise each one waits 40 ms.
        listener = socket.socket(proto=socket.IPPROTO_TCP)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self._port))
        self._port = listener.getsockname()[1]
        config = uvicorn.Config(self._app, log_config=None, access_log=False, lifespan="off")
        self._server = _Server(config)
        self._thread = threading.Thread(target=self._server.run, args=([listener],), daemon=True)
        self._thread.start()
        assert self._server.ready.wait(_WAIT_SECONDS), "the fake endpoint does not start"

    def die(self) -> None:
        """Close the port and every connection, also in the middle of an answer."""
        if self._server is None or self._thread is None:
            return
        self._server.force_exit = True
        self._server.should_exit = True
        self._thread.join(_WAIT_SECONDS)
        assert not self._thread.is_alive(), "the fake endpoint does not stop"
        self._server = self._thread = None

    async def _completions(self, request: Request) -> Response:
        self._at_once += 1
        self.most_at_once = max(self.most_at_once, self._at_once)
        try:
            body = await request.json()
            self.bodies.append(body)
            self.headers.append(dict(request.headers))
            await asyncio.sleep(self.latency)
            return self._answer(request, body)
        finally:
            self._at_once -= 1

    def _answer(self, request: Request, body: dict[str, Any]) -> Response:
        if self.failures:
            return self.failures.pop(0)
        if request.headers.get("authorization") != f"Bearer {self.key}":
            return failure(401, "invalid_api_key", f"Incorrect API key provided: {self.key[:5]}***")
        if body["model"] != self.model:
            return failure(404, "model_not_found")
        form = body.get("response_format") or {"type": "text"}
        for name in (*body, form["type"]):
            if name in self.refused:
                what = f"Unsupported: '{name}'" if self.names_it else "Bad request"
                return failure(400, "unsupported_parameter" if self.names_it else None, what)
        if form["type"] == "json_schema":
            wanted = form["json_schema"]
            if wanted.get("strict") and _breaks_strict_rules(wanted["schema"]):
                return failure(400, "invalid_json_schema", "Invalid schema for response_format")
        if form["type"] == "json_object" and "json" not in json.dumps(body["messages"]).lower():
            return failure(400, None, "'messages' must contain the word 'json'")
        return self._completion(self._reply(body, form))

    def _reply(self, body: dict[str, Any], form: dict[str, Any]) -> Reply:
        if self.reply is not None:
            return self.reply(body)
        if body.get("tools") and "tools" not in self.ignored:
            wanted = body["tools"][0]["function"]
            return called(wanted["name"], **example(wanted["parameters"]))
        if form["type"] in self.ignored:
            return Reply(self.prose)
        if form["type"] == "json_schema":
            return Reply(json.dumps(example(form["json_schema"]["schema"])))
        # The model has read the schema in the prompt.
        prompt = body["messages"][0]["content"]
        begin = prompt.find('{"')
        if begin < 0:
            return Reply(self.prose)
        text = json.dumps(example(json.loads(prompt[begin:])))
        return Reply(text if form["type"] == "json_object" else f"Here:\n```json\n{text}\n```")

    def _completion(self, reply: Reply) -> Response:
        message = {"role": "assistant", "content": reply.content, "refusal": reply.refusal}
        if reply.tool_calls:
            message["tool_calls"] = list(reply.tool_calls)  # type: ignore[assignment]
        usage = {
            "prompt_tokens": reply.input,
            "completion_tokens": reply.output,
            "total_tokens": reply.input + reply.output,
            "prompt_tokens_details": {
                "cached_tokens": reply.cached,
                "cache_write_tokens": reply.written,
            },
        }
        return JSONResponse(
            {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 1_800_000_000,
                "model": f"{self.model}-2026-11-01",
                "choices": [{"index": 0, "message": message, "finish_reason": reply.finish_reason}],
                **({"usage": usage} if reply.tells_usage else {}),
            }
        )

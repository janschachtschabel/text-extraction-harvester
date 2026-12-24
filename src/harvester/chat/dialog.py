"""The messages of a chat, as they are stored and as an endpoint gets them.

They are stored in a form that no endpoint decides, and rendered for one of two ways, so a chat
goes on when another profile is chosen:

- ``native``: tool calls as Chat Completions has them;
- ``steps``: the tools stand in the first message, and every answer is one JSON object
  ``{say, tool, arguments}``. The results come as messages of the user, between marks.

Endpoints charge little for a start that they have just seen, so the messages are only added to.
When they become too long, much goes at once: the oldest results of tools, then the oldest turns.
What is left follows from the messages alone, so it stays the same until the next cut.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, cast

from harvester.chat import prompt
from harvester.chat.models import ChatMessage
from harvester.chat.specs import SPECS, Spec
from harvester.llm.client import PER_TOKEN, whole_signs

type Role = Literal["user", "assistant", "tool", "event"]
type Way = Literal["native", "steps"]
type _Json = dict[str, Any]

HISTORY: Final = 24_000  # tokens, without the first message and the tools
_ONE_TOOL: Final[tuple[_Json, ...]] = (
    {"type": "string", "enum": [one.name for one in SPECS]},
    {"type": "null"},
)
STEP: Final[_Json] = {
    "type": "object",
    "properties": {
        "say": {"type": "string", "description": "What the user reads"},
        "tool": {"anyOf": list(_ONE_TOOL), "description": "null when you are done"},
        "arguments": {
            "type": ["string", "null"],
            "description": "The arguments of the tool as a JSON object",
        },
    },
    "required": ["say", "tool", "arguments"],
    "additionalProperties": False,
}
REPAIR: Final = (
    "Your answer could not be used. Send it again as one complete JSON object with the fields "
    "say, tool and arguments, and nothing else: no comments, no Markdown."
)


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: str  # as the model wrote it


@dataclass(frozen=True)
class Message:
    """``more`` by role: "facts" of a user's message; "saw" of an answer, the id of the last
    message that the model had got; "tool", "numbers", "proposal_id" and others
    of a result; "code" and its values of an event."""

    id: int
    role: Role
    text: str
    at: datetime
    calls: tuple[Call, ...] = ()
    call_id: str | None = None
    more: Mapping[str, Any] = field(default_factory=dict)


def content(text: str, more: Mapping[str, Any] | None = None) -> str:
    """As the column of the same name has it."""
    return json.dumps({"text": text, **(more or {})}, ensure_ascii=False)


def message_of(row: ChatMessage) -> Message:
    more: _Json = json.loads(row.content)
    return Message(
        id=row.id,
        role=cast(Role, row.role),
        text=more.pop("text"),
        at=row.at,
        calls=tuple(Call(**one) for one in row.calls or ()),
        call_id=row.call_id,
        more=more,
    )


def pending(messages: Sequence[Message]) -> list[Call]:
    """The calls that have no result yet. Only the last answer can have some."""
    for number in range(len(messages) - 1, -1, -1):
        if messages[number].role == "assistant":
            done = {one.call_id for one in messages[number + 1 :] if one.role == "tool"}
            return [one for one in messages[number].calls if one.id not in done]
    return []


# What is sent


@dataclass(frozen=True)
class Request:
    messages: Sequence[_Json]
    schema: _Json | None
    tools: Sequence[_Json] | None


def request(
    messages: Sequence[Message], way: Way, *, strict: bool = False, limit: int = HISTORY
) -> Request:
    """For `Caller.ask`. ``strict``: the endpoint keeps to schemas. ``limit``: of the messages, in
    tokens."""
    if way == "steps":
        return Request([_system(way), *_history(messages, way, limit)], STEP, None)
    more = {"strict": True} if strict else {}
    tools = [
        {
            "type": "function",
            "function": {
                "name": one.name,
                "description": one.description,
                "parameters": one.parameters,
                **more,
            },
        }
        for one in SPECS
    ]
    return Request([_system(way), *_history(messages, way, limit)], None, tools)


def tokens(messages: Iterable[_Json]) -> int:
    """How many these have at most, about."""
    return sum(map(_size, messages))


def _size(message: _Json) -> int:
    return int(len(json.dumps(message, ensure_ascii=False)) / PER_TOKEN) + 1


def _system(way: Way) -> _Json:
    tools = None if way == "native" else "\n".join(map(_as_text, SPECS))
    return {"role": "system", "content": prompt.system(tools)}


def _as_text(spec: Spec) -> str:
    schema = json.dumps(spec.parameters, ensure_ascii=False, separators=(",", ":"))
    return f"- {spec.name}: {spec.description} Arguments: {schema}"


@dataclass
class _Block:
    """Messages that stay or go together: an answer with the results that it has asked for, or a
    single one."""

    messages: list[_Json]
    is_question: bool = False  # of the user: here a turn begins
    results: list[tuple[int, _Json]] = field(default_factory=list)  # their places, and the lines
    # that may stand there instead
    size: int = 0

    def __post_init__(self) -> None:
        self.size = tokens(self.messages)

    def shorten(self) -> int:
        """Put a line in the place of the oldest result that is still whole. Returns how much
        that saves; 0: there is none."""
        while self.results:
            place, short = self.results.pop(0)
            saved = _size(self.messages[place]) - _size(short)
            if saved > 0:
                self.messages[place] = short
                self.size -= saved
                return saved
        return 0


def _history(messages: Sequence[Message], way: Way, limit: int) -> list[_Json]:
    kept: list[_Block] = []
    total = 0
    for block in _blocks(messages, way):
        kept.append(block)
        total += block.size
        if total > limit:
            _cut(kept, limit)
            total = sum(one.size for one in kept)
    return [one for block in kept for one in block.messages]


def _cut(blocks: list[_Block], limit: int) -> None:
    """Down to the half of ``limit``, so that the next cut is far away. The last block has what
    the model has just asked for and stays, unless it alone is too much."""
    total, half = sum(one.size for one in blocks), limit // 2
    for block in blocks[:-1]:
        while total > half and (saved := block.shorten()):
            total -= saved
    while total > half:
        turns = [number for number, one in enumerate(blocks) if one.is_question]
        if len(turns) > 1:
            end = turns[1]
            total -= sum(one.size for one in blocks[:end])
            del blocks[:end]
        elif len(blocks) > 2:  # one very long turn: its question and its end stay
            total -= blocks.pop(1).size
        else:
            break
    while total > limit and (saved := blocks[-1].shorten()):
        total -= saved


def _blocks(messages: Sequence[Message], way: Way) -> Iterable[_Block]:
    results = {one.call_id: one for one in messages if one.role == "tool"}
    for one in _as_seen(messages):
        if one.role == "user":
            text = f"<facts>\n{one.more['facts']}\n</facts>\n\n{prompt.untagged(one.text)}"
            yield _Block([{"role": "user", "content": text}], is_question=True)
        elif one.role == "event":
            if (text := prompt.event_text(one.more) or "") != "":
                yield _Block([{"role": "user", "content": f"<event>{text}</event>"}])
        elif one.role == "assistant":
            # What has happened while its tools were at work comes after their results.
            yield (_native if way == "native" else _in_steps)(one, results)


def _as_seen(messages: Sequence[Message]) -> list[Message]:
    """An event that came while the model was writing stands behind what it wrote. So the model
    can tell, and the messages do not end with one of its own, which some endpoints refuse."""
    found: list[Message] = []
    for one in messages:
        late = len(found)
        if one.role == "assistant" and "saw" in one.more:
            while late and found[late - 1].role == "event" and found[late - 1].id > one.more["saw"]:
                late -= 1
        found.insert(late, one)
    return found


def _native(message: Message, results: Mapping[str | None, Message]) -> _Block:
    answer: _Json = {"role": "assistant", "content": message.text}
    if not message.calls:
        return _Block([answer])
    answer["tool_calls"] = [
        {
            "id": call.id,
            "type": "function",
            "function": {"name": call.name, "arguments": _object(call.arguments)},
        }
        for call in message.calls
    ]
    block = [answer]
    shorts = []
    for call in message.calls:
        one = {"role": "tool", "tool_call_id": call.id}
        block.append(one | {"content": _result(call, results)})
        short = one | {"content": prompt.LEFT_OUT.format(name=call.name)}
        shorts.append((len(block) - 1, short))
    return _Block(block, results=shorts)


def _in_steps(message: Message, results: Mapping[str | None, Message]) -> _Block:
    def step(say: str, tool: str | None, arguments: str | None) -> _Json:
        text = json.dumps({"say": say, "tool": tool, "arguments": arguments}, ensure_ascii=False)
        return {"role": "assistant", "content": text}

    if not message.calls:
        return _Block([step(message.text, None, None)])
    block, shorts = [], []
    for number, call in enumerate(message.calls):
        block.append(step("" if number else message.text, call.name, _object(call.arguments)))
        begin, end = f'<result tool="{call.name}">\n', "\n</result>"
        block.append({"role": "user", "content": f"{begin}{_result(call, results)}{end}"})
        short = f"{begin}{prompt.LEFT_OUT.format(name=call.name)}{end}"
        shorts.append((len(block) - 1, {"role": "user", "content": short}))
    return _Block(block, results=shorts)


def _result(call: Call, results: Mapping[str | None, Message]) -> str:
    return results[call.id].text if call.id in results else prompt.ABORTED


def _object(arguments: str) -> str:
    """Some servers read them, and refuse the whole request if they cannot."""
    return arguments if isinstance(_parsed(arguments), dict) else "{}"


def arguments_of(call: Call) -> Mapping[str, Any]:
    """Empty, if nobody can read them."""
    found = _parsed(call.arguments)
    return found if isinstance(found, dict) else {}


def _parsed(text: str) -> object:
    """Without half characters, which a text of JSON can name."""
    try:
        return json.loads(whole_signs(json.dumps(json.loads(text), ensure_ascii=False)))
    except (ValueError, RecursionError):
        return None


def same_call(one: Call, other: Call) -> bool:
    """Whether both ask for the same, however the arguments are written."""
    if one.name != other.name:
        return False
    given = _parsed(one.arguments)
    return one.arguments == other.arguments or (
        given is not None and given == _parsed(other.arguments)
    )


# What comes back


@dataclass(frozen=True)
class Answer:
    text: str
    calls: tuple[Call, ...] = ()  # without ids


def without_thoughts(text: str) -> str:
    return text.rpartition("</think>")[2].strip()


def read_step(text: str) -> Answer | None:
    """An answer in the way ``steps``. Plain words are one, too; None: it is no use."""
    text = without_thoughts(text)
    start = text.find("{")
    if start < 0:
        return Answer(text) if text else None
    try:
        data = json.JSONDecoder().raw_decode(text, start)[0]
    except (ValueError, RecursionError):
        return None
    said, tool = data.get("say") or "", data.get("tool")
    arguments = data.get("arguments") or "{}"
    if not isinstance(said, str) or not isinstance(tool, str | None):
        return None
    said = whole_signs(said).strip()
    # Where nobody keeps to the schema, some models write the null as a word.
    if tool is None or tool.strip().casefold() in ("", "null", "none"):
        return Answer(said) if said else None
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)
    return Answer(said, (Call("", whole_signs(tool).strip(), whole_signs(arguments)),))


def plain_name(name: str) -> str:
    """The name of a tool in the signs that endpoints allow."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name)[:64] or "unknown"

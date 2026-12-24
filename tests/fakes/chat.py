"""A scripted model for the chat: what it says and which tools it calls, one step after the other.

    llm.reply = script = Script(use("show_source"), say("Diese Quelle hat 12 Seiten."))
    ...
    script.done()   # all of it was asked for, and every check held

It answers in the way in which it is asked: with tool calls, or with one JSON object per step. A
step can look at what it was sent (``check``), and take its arguments from there:

    use("list_pages", lambda sent: {"group": sent.number("example.org/blog/"), ...})
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from itertools import count
from typing import Any, Final, Literal

from fakes.llm import Reply

type Arguments = Mapping[str, Any] | str
type Check = Callable[["Sent"], object]

_NOTHING: Final = "(the script is over)"


@dataclass(frozen=True)
class Sent:
    """What the model has got."""

    body: dict[str, Any]

    @property
    def way(self) -> Literal["native", "steps"]:
        return "native" if self.body.get("tools") else "steps"

    @property
    def messages(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.body["messages"]
        return found

    @property
    def texts(self) -> list[str]:
        return [one["content"] or "" for one in self.messages]

    @property
    def last(self) -> str:
        return self.texts[-1]

    def number(self, words: str) -> int:
        """The number of the newest line that has the ``words``."""
        for text in reversed(self.texts[1:]):
            for line in text.splitlines():
                found = re.match(r"(\d+)\. ", line)
                if found and words in line:
                    return int(found[1])
        raise AssertionError(f"no line with {words!r}")


@dataclass(frozen=True)
class Step:
    text: str = ""
    calls: tuple[tuple[str, Arguments | Callable[[Sent], Arguments]], ...] = ()
    check: Check | None = None
    raw: str | None = None  # the whole answer, whatever the way


def say(text: str, check: Check | None = None) -> Step:
    return Step(text, check=check)


def use(
    name: str,
    arguments: Arguments | Callable[[Sent], Arguments] = {},  # noqa: B006 - nobody changes it
    *,
    text: str = "",
    check: Check | None = None,
) -> Step:
    return Step(text, ((name, arguments),), check)


def together(*steps: Step) -> Step:
    """Several calls in one answer; one after the other where the model has only one at a time."""
    return replace(steps[0], calls=tuple(call for one in steps for call in one.calls))


def raw(text: str, check: Check | None = None) -> Step:
    return Step(raw=text, check=check)


class Script:
    def __init__(self, *steps: Step) -> None:
        self._steps = list(steps)
        self._ids = count(1)
        self.sent: list[Sent] = []
        self.problems: list[str] = []  # an error here would be one of the endpoint

    def __call__(self, body: dict[str, Any]) -> Reply:
        sent = Sent(body)
        self.sent.append(sent)
        if not self._steps:
            self.problems.append("asked once more than expected")
            return self._answer(sent, say(_NOTHING))
        step = self._steps.pop(0)
        try:
            if step.check is not None:
                step.check(sent)
            return self._answer(sent, step)
        except Exception as error:
            self.problems.append(f"{type(error).__name__}: {error}")
            return self._answer(sent, say(_NOTHING))

    def _answer(self, sent: Sent, step: Step) -> Reply:
        if step.raw is not None:
            return Reply(step.raw)
        calls = [(name, self._text(sent, one)) for name, one in step.calls]
        if sent.way == "steps":
            name, arguments = calls[0] if calls else (None, None)
            if len(calls) > 1:
                self._steps.insert(0, Step(calls=step.calls[1:]))
            answer = {"say": step.text, "tool": name, "arguments": arguments}
            return Reply(json.dumps(answer, ensure_ascii=False))
        if not calls:
            return Reply(step.text)
        # As with some servers, an id comes again in the next answer.
        made = tuple(
            {"id": f"call_{n}", "type": "function", "function": {"name": name, "arguments": one}}
            for n, (name, one) in enumerate(calls)
        )
        return Reply(step.text or None, tool_calls=made, finish_reason="tool_calls")

    def _text(self, sent: Sent, arguments: Arguments | Callable[[Sent], Arguments]) -> str:
        found = arguments(sent) if callable(arguments) else arguments
        return found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)

    def done(self) -> None:
        assert self.problems == []
        assert self._steps == [], "not all of it was asked for"

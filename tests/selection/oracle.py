"""A scripted model that knows the labels of a case and answers what is right. It knows a page only
by the address in the message, as a real one does, so what it is not shown it cannot judge."""

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from fakes.llm import Reply
from harvester.sources.tree import host_name, rule_for
from harvester.sources.urls import node_of
from selection.cases import Case, Wish

_GROUP: Final = re.compile(
    r'^(\d+)\. (\S+) \(\d+ pages(?:; .*?from the list "(.+?)")?[^"\n]*\)$', re.M
)
_PAGE: Final = re.compile(r"^(\d+)\. [^|]*\| ([^|]+?)(?: \||$)", re.M)


def user_text(body: Mapping[str, Any]) -> str:
    text = next(one["content"] for one in body["messages"] if one["role"] == "user")
    assert isinstance(text, str)
    return text


def asks_for(body: Mapping[str, Any]) -> str:
    """ "groups", "pages" or "misfits"."""
    system = body["messages"][0]["content"]
    if "weed out" in system:
        return "misfits"
    return "groups" if "<groups>" in system else "pages"


def between(text: str, mark: str) -> str:
    return text.partition(f"<{mark}>\n")[2].partition(f"\n</{mark}>")[0]


def address(url: str) -> str:
    """As a message names it."""
    return url.partition("://")[2]


def answer(data: Any, tokens_in: int = 1200) -> Reply:
    text = json.dumps(data, ensure_ascii=False)
    return Reply(text, input=tokens_in, cached=0, output=len(text) // 3)


@dataclass
class Oracle:
    """``llm.reply = Oracle(case, wish)``."""

    case: Case
    wish: Wish
    # For a group on which it does not want to say anything at first: by node and origin.
    unsure: Callable[[tuple[str, str]], bool] = lambda _: False
    calls: list[str] = field(default_factory=list)
    _keys: dict[tuple[str, str], None] = field(default_factory=dict)

    def __call__(self, body: dict[str, Any]) -> Reply:
        kind, text = asks_for(body), user_text(body)
        self.calls.append(kind)
        data = {"groups": self._groups, "pages": self._pages, "misfits": self._misfits}[kind](
            between(text, "groups" if kind == "groups" else "pages")
        )
        return answer(data, len(json.dumps(body)) // 4)

    def _fits(self, labels: Iterable[str]) -> list[bool]:
        return [label in self.wish.takes for label in labels]

    def _groups(self, text: str) -> dict[str, Any]:
        shown = {int(n): (node, origin) for n, node, origin in _GROUP.findall(text)}
        is_first = not self._keys
        self._keys |= dict.fromkeys(shown.values())
        members: dict[tuple[str, str], list[str]] = {}
        for page in self.case.pages:
            key = rule_for(self._keys, host_name(node_of(page.url)) + "/", page.origin)
            assert key is not None, page
            members.setdefault(key, []).append(page.label)
        rows = []
        for number, key in shown.items():
            fits = self._fits(members[key])
            verdict = "take" if all(fits) else "mixed" if any(fits) else "leave"
            if is_first and self.unsure(key):
                verdict = "unsure"
            reason = ", ".join(sorted(set(members[key])))
            rows.append({"n": number, "verdict": verdict, "reason": reason})
        return {"groups": rows}

    def _listed(self, text: str) -> dict[int, str]:
        labels = {address(url): label for url, label in self.case.labels.items()}
        return {int(number): labels[one] for number, one in _PAGE.findall(text)}

    def _pages(self, text: str) -> dict[str, Any]:
        pages = self._listed(text)
        return {
            "take": [n for n, label in pages.items() if label in self.wish.takes],
            "leave": [n for n, label in pages.items() if label not in self.wish.takes],
            "unsure": [],
            "why_leave": "Passt nicht",
            "why_unsure": "",
        }

    def _misfits(self, text: str) -> dict[str, Any]:
        pages = self._listed(text)
        wrong = [n for n, label in pages.items() if label not in self.wish.takes]
        return {"misfits": [{"n": n, "reason": pages[n]} for n in wrong], "unsure": []}

"""How far a judgement has come: what `Judgement.progress` holds, so that a restart goes on."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Final, Literal, Self, cast

from harvester.proposals.kinds import LineNote, Verdict
from harvester.selection.groups import Group
from harvester.selection.question import Language, SaidOfPage

# What it does with the pages: judge groups; or look at each page, whether it is a hit of a search
# order or a page that may not belong to the selected ones.
type Kind = Literal["groups", "hits", "misfits"]
type Step = Literal["waiting", "groups", "looking", "pages", "done"]
type Key = tuple[str, str]  # node and origin
# As in `SaidOfPage`; the last one: it was asked about, and nothing usable came.
type PageCode = Literal["take", "leave", "unsure", "none"]

# Pages of a crowded group that are looked at one by one; of 40 calls some are for other groups.
MOST_OF_A_CROWD: Final = 3000


@dataclass(frozen=True)
class OwnRule:
    """A rule of the source."""

    node: str
    origin: str
    take: bool | None
    pages: int  # that it decides about


@dataclass
class Progress:
    kind: Kind = "groups"
    step: Step = "waiting"
    done: int = 0  # of the step: groups or pages, and how many there are
    total: int = 0
    waits: bool = False  # for its turn, while pages of others are read
    language: Language = "de"
    wish: str = ""  # what the model is told
    chosen_for: str = ""  # with "misfits": the wish of the source
    mark: str = ""  # the `selection_mark` before all; empty: not begun
    judged_at: datetime | None = None  # that moment
    groups: list[Group] = field(default_factory=list)
    titles: dict[int, list[str]] = field(default_factory=dict)  # some, by the number of the group
    rules: list[OwnRule] = field(default_factory=list)
    said: dict[Key, tuple[Verdict, str]] = field(default_factory=dict)
    read: set[Key] = field(default_factory=set)  # judged with the texts of some pages
    notes: dict[Key, LineNote] = field(default_factory=dict)  # why there is no verdict
    texts: dict[int, tuple[str, str]] = field(default_factory=dict)  # of the pages looked at
    whys: list[str] = field(default_factory=list)
    pages: dict[int, tuple[PageCode, int]] = field(default_factory=dict)  # with a place in `whys`
    is_limited: bool = False  # it has reached a cap before it was through
    at_chat_cap: bool = False  # and it was that of its chat
    goes_on: bool = False  # with the verdicts of another one

    def keep_pages(self, ids: Iterable[int], said: Iterable[SaidOfPage] | None) -> None:
        for page_id, one in zip(ids, said, strict=True) if said is not None else ():
            if one.reason not in self.whys:
                self.whys.append(one.reason)
            self.pages[page_id] = (one.verdict, self.whys.index(one.reason))
        if said is None:
            self.whys += [] if "" in self.whys else [""]
            self.pages |= dict.fromkeys(ids, ("none", self.whys.index("")))

    def say(self, group: Group, verdict: Verdict, reason: str) -> None:
        """Keep what the model says about a group. Of one that has more folders than it could be
        told of, a few samples say little: its pages are judged one by one, or, if they are too
        many, it is divided further. A user has to decide about what is left of it."""
        self.notes.pop(group.key, None)
        if group.is_crowded and verdict != "unsure":
            verdict = "mixed"
            if group.pages > MOST_OF_A_CROWD:
                verdict = "unsure"
                self.notes[group.key] = "crowded"
        self.said[group.key] = (verdict, reason)

    @property
    def has_gaps(self) -> bool:
        """Whether something was asked about without a usable answer."""
        return "no_answer" in self.notes.values() or any(
            code == "none" for code, _ in self.pages.values()
        )

    @property
    def has_untried(self) -> bool:
        """Whether pages that it wanted to read had no turn."""
        return "untried" in self.notes.values()

    def verdict(self, key: Key) -> Verdict | None:
        said = self.said.get(key)
        return None if said is None else said[0]

    def why(self, page_id: int) -> str:
        return self.whys[self.pages[page_id][1]]

    def carried_over(self) -> Self:
        """The verdicts for a judgement that goes on with what this one has not looked at, or had
        no answer about."""
        open_ = {key for key, note in self.notes.items() if note in ("no_answer", "crowded")}
        return type(self)(
            said={key: said for key, said in self.said.items() if key not in open_},
            read=self.read - open_,
            whys=self.whys,
            pages={one: said for one, said in self.pages.items() if said[0] != "none"},
            goes_on=True,
        )

    def as_json(self) -> dict[str, Any]:
        return {
            **{"kind": self.kind, "step": self.step, "done": self.done, "total": self.total},
            **{"language": self.language, "wish": self.wish, "chosen_for": self.chosen_for},
            "mark": self.mark,
            "judged_at": None if self.judged_at is None else self.judged_at.isoformat(),
            "groups": [
                [
                    *(one.number, one.node, one.origin, one.pages, one.is_rest, one.now),
                    *(one.folders, list(one.names), one.is_crowded),
                ]
                for one in self.groups
            ],
            "titles": {str(number): titles for number, titles in self.titles.items()},
            "rules": [[one.node, one.origin, one.take, one.pages] for one in self.rules],
            "said": [[*key, *said] for key, said in self.said.items()],
            "read": [list(key) for key in sorted(self.read)],
            "notes": [[*key, note] for key, note in self.notes.items()],
            "texts": {str(page_id): list(texts) for page_id, texts in self.texts.items()},
            "whys": list(self.whys),
            "pages": {str(page_id): list(said) for page_id, said in self.pages.items()},
            **{"is_limited": self.is_limited, "goes_on": self.goes_on},
            **{"at_chat_cap": self.at_chat_cap, "waits": self.waits},
            "has_gaps": self.has_gaps,  # for others, who read only this
        }

    @classmethod
    def of(cls, stored: Mapping[str, Any]) -> Self:
        if not stored:
            return cls()
        at = stored["judged_at"]
        plain = ("kind", "step", "done", "total", "language", "wish", "chosen_for", "mark")
        return cls(
            **{name: stored[name] for name in plain},
            judged_at=None if at is None else datetime.fromisoformat(at),
            groups=[_group(*row) for row in stored["groups"]],
            titles={int(number): titles for number, titles in stored["titles"].items()},
            rules=[OwnRule(*row) for row in stored["rules"]],
            said={(row[0], row[1]): (cast(Verdict, row[2]), row[3]) for row in stored["said"]},
            read={(row[0], row[1]) for row in stored["read"]},
            notes={(row[0], row[1]): row[2] for row in stored["notes"]},
            texts={int(one): (texts[0], texts[1]) for one, texts in stored["texts"].items()},
            whys=list(stored["whys"]),
            pages={int(one): (said[0], said[1]) for one, said in stored["pages"].items()},
            is_limited=stored["is_limited"],
            goes_on=stored["goes_on"],
            at_chat_cap=stored.get("at_chat_cap", False),
            waits=stored.get("waits", False),
        )


def _group(*row: Any) -> Group:
    *plain, folders, names, is_crowded = row
    return replace(Group(*plain), folders=folders, names=tuple(names), is_crowded=is_crowded)

"""What the jobs have found, as it is stored until a user has decided about it."""

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Self

from harvester.llm.errors import AskReason
from harvester.rules.candidates import Candidate, Place


@dataclass(frozen=True)
class SamplePage:
    url: str
    title: str = ""
    is_read: bool = False


@dataclass(frozen=True)
class Places:
    """What a look at sample pages has found. The values of a candidate are in the order of
    ``pages`` without those that could not be read."""

    pages: tuple[SamplePage, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    # What the page shows for a field instead of what is saved: a suggestion, or what the user has
    # chosen before trying it. None: no place.
    chosen: Mapping[str, Place | None] = field(default_factory=dict)
    refused: tuple[Place, ...] = ()  # that no worker understands
    by_ai: bool = False
    ai_problem: AskReason | None = None  # why it was not asked, or gave no answer

    @property
    def read(self) -> list[SamplePage]:
        return [one for one in self.pages if one.is_read]

    def at(self, place: Place) -> Candidate | None:
        return next((one for one in self.candidates if one.place == place), None)

    def dump(self) -> dict[str, Any]:
        return {
            "pages": [asdict(one) for one in self.pages],
            "candidates": [one.dump() for one in self.candidates],
            "chosen": {key: one and one.dump() for key, one in self.chosen.items()},
            "refused": [one.dump() for one in self.refused],
            "by_ai": self.by_ai,
            "ai_problem": self.ai_problem,
        }

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> Self:
        if not data:
            return cls()
        return cls(
            tuple(SamplePage(**one) for one in data["pages"]),
            tuple(map(Candidate.load, data["candidates"])),
            {key: one and Place(*one) for key, one in data["chosen"].items()},
            tuple(Place(*one) for one in data["refused"]),
            data["by_ai"],
            data["ai_problem"],
        )


@dataclass
class Words:
    """What a model has said about found words."""

    said: dict[str, dict[str, str]] = field(default_factory=dict)
    asked: dict[str, list[str]] = field(default_factory=dict)  # folded, also those without an entry
    ai_problem: AskReason | None = None  # why it has not come to its end

    def still_true(self, is_entry: Callable[[str, str], bool]) -> "Words":
        """Without what names an entry that its list does not have any more: about such a word one
        can ask again. ``is_entry`` gets the key of a field and the value."""
        gone = {
            (key, word)
            for key, words in self.said.items()
            for word, value in words.items()
            if not is_entry(key, value)
        }
        return Words(
            {
                key: {word: value for word, value in words.items() if (key, word) not in gone}
                for key, words in self.said.items()
            },
            {
                key: [word for word in words if (key, word) not in gone]
                for key, words in self.asked.items()
            },
            self.ai_problem,
        )

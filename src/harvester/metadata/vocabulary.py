"""Lists of values, and how a word from a page finds its entry. Nothing is guessed: what is not
in the list under one of its names is not in the list."""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, Final

from pydantic import Field, StringConstraints, model_validator

from harvester.metadata.definition import Key, Label, Strict, refuse, twice, validated
from harvester.metadata.errors import Problem

MAX_ENTRIES: Final = 5000
_DASHES: Final = re.compile("[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
_INVISIBLE: Final = re.compile("[\u00ad\u200b\ufeff]")  # the first is the soft hyphen

_URI: Final = r"(?i)^https?://[^\s/?#]\S*$"

type _Word = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class Entry(Strict):
    value: _Word  # what is stored and exported, often a URI
    label: Label
    synonyms: tuple[_Word, ...] = Field(default=(), max_length=100)
    # Where the value is a code. Without one it is not there, also not in a file.
    uri: Annotated[str, StringConstraints(max_length=500, pattern=_URI)] = ""

    @model_validator(mode="before")
    @classmethod
    def _without_a_needless_uri(cls, data: Any) -> Any:
        """An empty input of a form, or the value once more, says nothing."""
        if isinstance(data, dict) and "uri" in data:
            uri, value = data["uri"], data.get("value")
            is_same = isinstance(uri, str) and isinstance(value, str) and fold(uri) == fold(value)
            if uri is None or is_same or (isinstance(uri, str) and not uri.strip()):
                return {name: one for name, one in data.items() if name != "uri"}
        return data

    @property
    def address(self) -> str:
        """The URI of what the entry stands for; empty if nobody has said one."""
        return self.uri or (self.value if is_uri(self.value) else "")


class Vocabulary(Strict):
    key: Key
    name: Label
    closed: bool = True  # else a field may also have a value that is not in the list
    entries: tuple[Entry, ...] = Field(default=(), max_length=MAX_ENTRIES)

    @property
    def fingerprint(self) -> str:
        """Another one whenever a word could find another entry."""
        text = json.dumps([self.closed, self.dump_entries()], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def dump_entries(self) -> list[dict[str, Any]]:
        return [one.model_dump(mode="json", exclude_defaults=True) for one in self.entries]


def parse_vocabulary(data: object) -> Vocabulary:
    """A checked vocabulary; `DefinitionError` with all that is wrong."""
    vocabulary = validated(Vocabulary, data)
    refuse(vocabulary_problems(vocabulary))
    return vocabulary


def vocabulary_problems(vocabulary: Vocabulary) -> Iterator[Problem]:
    if not vocabulary.name:
        yield Problem("name", "missing")
    yield from twice("entries", "value", (fold(one.value) for one in vocabulary.entries))
    for number, entry in enumerate(vocabulary.entries):
        if not entry.label:
            yield Problem(f"entries.{number}.label", "missing")


def is_uri(text: object) -> bool:
    """Whether a text is a web address, and not a code such as ``de`` or ``oeh:format/online``."""
    return isinstance(text, str) and re.fullmatch(_URI, text) is not None


def fold(text: str) -> str:
    """What two ways to write the same word have in common: case, spaces, soft hyphens and the
    kind of dash do not count, nor http or https and a slash at the end of an address."""
    text = _INVISIBLE.sub("", unicodedata.normalize("NFC", text))
    text = _DASHES.sub("-", " ".join(text.split())).casefold()
    # Without a pattern, which would take very long for a text of many slashes.
    scheme, separator, rest = text.partition("://")
    return f"//{rest.rstrip('/')}" if separator and scheme in ("http", "https") else text


class Matcher:
    """Finds the entries of one vocabulary. Safe to use from several threads."""

    def __init__(self, vocabulary: Vocabulary) -> None:
        self.vocabulary = vocabulary
        entries = vocabulary.entries
        self._names = (
            _index((one, [one.value]) for one in entries),
            _index((one, [one.uri]) for one in entries),
            _index((one, [one.label.de, one.label.en]) for one in entries),
            _index((one, one.synonyms) for one in entries),
        )

    def match(self, raw: str) -> Entry | None:
        """The entry with this value, else with this URI, this label or this synonym. None if there
        is none, or if two entries have the same."""
        name = fold(raw)
        for names in self._names:
            if name in names:
                return names[name]
        return None


def _index(named: Iterable[tuple[Entry, Iterable[str]]]) -> dict[str, Entry | None]:
    """The entries by their names; None where two entries share one."""
    index: dict[str, Entry | None] = {}
    for entry, names in named:
        for name in {fold(name) for name in names} - {""}:
            index[name] = entry if index.get(name, entry) is entry else None
    return index

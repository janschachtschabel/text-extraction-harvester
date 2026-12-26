"""What the page with the rules of a source shows: where the values of its fields are, and what the
words that were found there mean."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import ValidationError

from harvester.accounts.service import Language
from harvester.metadata.definition import FieldDef
from harvester.metadata.engine import role_of
from harvester.metadata.licenses import read_license
from harvester.metadata.values import normalize
from harvester.metadata.vocabulary import Entry, Matcher, Vocabulary, fold
from harvester.rules.assign import fits
from harvester.rules.candidates import Candidate, Place
from harvester.rules.drafts import Places, Words
from harvester.rules.news import OpenWord
from harvester.ui.forms import Form
from harvester.workers.client import Selector

_MOST_CHOICES: Final = 40  # places that are offered for a field
_MOST_MENU: Final = 60  # entries of a list that are a menu; of a longer one one types the beginning
_MOST_OPTIONS: Final = 6000  # in all menus of a field together
MOST_ROWS: Final = 100  # words of one form, which may have 500 inputs
MOST_DECIDED: Final = 300  # that are listed for a field
_ATTRIBUTE: Final = re.compile(r"(.*\S)\s+@([\w:.-]+)", re.DOTALL)
_SHOWN_VALUES: Final = 3  # of a page

type Meanings = Mapping[str, Mapping[str, str | None]]  # as `Source.value_map`


# Where is what?


@dataclass(frozen=True)
class PlaceChoice:
    value: str  # for the form, see `place_in`
    text: str
    chosen: bool


@dataclass(frozen=True)
class PlaceRow:
    key: str
    label: str
    place: Place | None
    choices: Sequence[PlaceChoice]
    found: Sequence[str]  # on each sample page, empty: nothing; none if it was not looked at
    becomes: Sequence[str]  # where that is something else
    unknown: Sequence[str]  # words without an entry
    is_new: bool  # not saved yet
    is_refused: bool  # no worker understands it
    lost: int  # pages where it does not find anything any more

    @property
    def code(self) -> str:
        return code_of(self.place) if self.place else ""


def place_text(place: Place | None) -> str:
    """The value of a choice in the form; empty: no place."""
    return "" if place is None else json.dumps(place.dump(), ensure_ascii=False)


def place_in(text: str) -> Place | None:
    """What such a text means. What is none, or too long for a worker, is no place."""
    try:
        css, attr = json.loads(text)
        chosen = Selector(css=css.strip(), attr=attr.strip() or None)
    except (ValueError, TypeError, AttributeError, ValidationError):
        return None
    return Place(chosen.css, chosen.attr or "")


def typed_place(text: str) -> Place | None:
    """A place as `code_of` writes it: a selector, and `` @name`` behind it for an attribute."""
    parts = _ATTRIBUTE.fullmatch(text := text.strip())
    css, attr = (parts[1], parts[2]) if parts else (text, "")
    return place_in(json.dumps([css, attr]))


def code_of(place: Place) -> str:
    return f"{place.css} @{place.attr}" if place.attr else place.css


def places_in_form(form: Form, fields: Sequence[FieldDef]) -> dict[str, Place | None]:
    """The place for each field. One that was typed wins over the menu."""
    found: dict[str, Place | None] = {}
    for one in fields:
        own = form[f"own/{one.key}"].strip()
        found[one.key] = typed_place(own) if own else place_in(form[f"place/{one.key}"])
    return found


def selectors_of(
    places: Mapping[str, Place | None], fields: Sequence[FieldDef]
) -> dict[str, Selector]:
    several = {one.key: one.multiple for one in fields}
    return {
        key: Selector(css=one.css, attr=one.attr or None, all=several[key])
        for key, one in places.items()
        if one is not None
    }


def place_rows(
    language: Language,
    fields: Sequence[FieldDef],
    matchers: Mapping[str, Matcher],
    chosen: Mapping[str, Place | None],
    saved: Mapping[str, Place],
    found: Places,
    value_map: Meanings,
    lost: Mapping[str, int],
) -> list[PlaceRow]:
    rows = []
    for one in fields:
        place = chosen.get(one.key)
        candidate = found.at(place) if place else None
        offered = [each for each in found.candidates if fits(one, each, matchers)][:_MOST_CHOICES]
        if candidate is not None and candidate not in offered:
            offered.insert(0, candidate)
        choices = [
            PlaceChoice(place_text(each.place), _choice_text(each), each.place == place)
            for each in offered
        ]
        if place is not None and candidate is None:
            choices.insert(0, PlaceChoice(place_text(place), code_of(place), True))
        values = candidate.values if candidate else ()
        becomes, unknown = _outcome(one, values, matchers, value_map.get(one.key, {}), language)
        shown = [", ".join(_kept(page, one.multiple)) for page in values]
        plain = [text for page in values for text in _kept(page, one.multiple)]
        rows.append(
            PlaceRow(
                one.key,
                one.label.get(language) or one.key,
                place,
                choices,
                shown,
                [] if set(becomes) <= set(plain) else becomes,
                unknown,
                place != saved.get(one.key),
                place in found.refused,
                lost.get(one.key, 0) if place == saved.get(one.key) else 0,
            )
        )
    return rows


def _kept(values: Sequence[str], several: bool) -> list[str]:
    values = [one for one in values if one]
    if not several:
        return values[:1]
    return [*values[:_SHOWN_VALUES], *("…" for _ in values[_SHOWN_VALUES : _SHOWN_VALUES + 1])]


def _choice_text(one: Candidate) -> str:
    """What is there, since nobody has to know the name of a place; a label says even more."""
    seen = dict.fromkeys(page[0] for page in one.values if page)
    texts = " · ".join(text if len(text) <= 40 else f"{text[:39]}…" for text in list(seen)[:3])
    return f"{one.name}: {texts}" if one.kind == "label" else texts


def _outcome(
    field: FieldDef,
    pages: Iterable[Sequence[str]],
    matchers: Mapping[str, Matcher],
    decided: Mapping[str, str | None],
    language: Language,
) -> tuple[list[str], list[str]]:
    """What the values of the pages become, and the words that nobody knows."""
    texts: list[str] = []
    unknown: list[str] = []
    for page in pages:
        if not field.vocabulary:
            value = normalize(field, list(page), matchers).value
            values = value if isinstance(value, list) else [value]
            texts += [str(one) for one in values if one is not None]
            continue
        matcher = matchers[field.vocabulary]
        for word in page if field.multiple else page[:1]:
            meant = decided.get(fold(word), word)
            if meant is not None and matcher.match(meant) is None:
                meant = word  # that entry has left the list, so nothing is decided
            entry = matcher.match(meant) if meant is not None else None
            if entry is not None:
                texts.append(entry.label.get(language) or entry.value)
            elif role_of(field) == "license" and read_license(word) is not None:
                continue  # the harvester knows how licences are written
            elif meant is not None and not matcher.vocabulary.closed:
                texts.append(word)
            elif meant is not None:
                unknown.append(word)
    return list(dict.fromkeys(texts))[:4], list(dict.fromkeys(unknown))[:4]


# Which word means what?


@dataclass(frozen=True)
class WordRow:
    key: str  # folded
    text: str
    pages: int
    meaning: str = ""  # an entry, as the input has it; empty: none yet
    dropped: bool = False
    is_suggested: bool = False
    is_wrong: bool = False  # what was typed is no entry


@dataclass(frozen=True)
class Decided:
    word: str  # folded
    meaning: str  # the label of an entry; empty: it is left out
    is_gone: bool = False  # the list has no such entry any more


@dataclass(frozen=True)
class WordField:
    key: str
    label: str
    entries: Sequence[tuple[str, str]]  # what the input has for each, and its label
    is_menu: bool
    rows: Sequence[WordRow]
    decided: Sequence[Decided]
    more: int = 0  # words that are not shown yet
    more_decided: int = 0

    @property
    def suggested(self) -> int:
        return sum(one.is_suggested for one in self.rows)


@dataclass(frozen=True)
class SentWords:
    """What a form has said about words."""

    meanings: dict[str, dict[str, str | None]] = field(default_factory=dict)
    wrong: dict[tuple[str, str], str] = field(default_factory=dict)  # what is no entry


def word_fields(
    language: Language,
    fields: Mapping[str, FieldDef],
    lists: Mapping[str, Vocabulary],
    open_words: Mapping[str, Sequence[OpenWord]],
    value_map: Meanings,
    said: Words,
    sent: SentWords | None = None,
) -> list[WordField]:
    """What a form shows at once is limited; the next words follow when these are decided."""
    sent, room = sent or SentWords(), MOST_ROWS
    found = []
    for key, one in fields.items():
        words, decided = open_words.get(key, ()), value_map.get(key, {})
        vocabulary = lists.get(one.vocabulary or "")
        if vocabulary is None or not (words or decided):
            continue
        shown = words[:room]
        room -= len(shown)
        count = len(vocabulary.entries)
        is_menu = count <= _MOST_MENU and count * len(shown) <= _MOST_OPTIONS
        names = _names(vocabulary, language, by_value=is_menu)
        labels = {entry.value: _label(entry, language) for entry in vocabulary.entries}
        given, suggested = sent.meanings.get(key, {}), said.said.get(key, {})
        rows = []
        for each in shown:
            word = each.key
            if wrong := sent.wrong.get((key, word)):
                rows.append(WordRow(word, each.text, each.pages, wrong, is_wrong=True))
            elif word in given:
                meaning = names.get(given[word] or "", "")
                rows.append(WordRow(word, each.text, each.pages, meaning, given[word] is None))
            else:
                meaning = names.get(suggested.get(word, ""), "")
                rows.append(
                    WordRow(word, each.text, each.pages, meaning, is_suggested=bool(meaning))
                )
        matcher = Matcher(vocabulary) if decided else None
        listed = []
        for word, to in sorted(decided.items()):
            entry = matcher.match(to) if matcher and to is not None else None
            meaning = _label(entry, language) if entry else ""
            listed.append(Decided(word, meaning, is_gone=to is not None and entry is None))
        found.append(
            WordField(
                key,
                one.label.get(language) or key,
                [(names[value], label) for value, label in labels.items()],
                is_menu,
                rows,
                listed[:MOST_DECIDED],
                len(words) - len(shown),
                max(len(listed) - MOST_DECIDED, 0),
            )
        )
    return found


def _label(entry: Entry, language: Language) -> str:
    return entry.label.get(language) or entry.value


def _names(vocabulary: Vocabulary, language: Language, *, by_value: bool) -> dict[str, str]:
    """What stands for an entry in the form, by its value: a label only if it is that of one."""
    if by_value:
        return {one.value: one.value for one in vocabulary.entries}
    matcher = Matcher(vocabulary)
    named = {}
    for one in vocabulary.entries:
        text = one.label.get(language)
        named[one.value] = text if text and matcher.match(text) is one else one.value
    return named


def words_in_form(
    form: Form, fields: Mapping[str, FieldDef], matchers: Mapping[str, Matcher], *, drop_rest: bool
) -> SentWords:
    """``drop_rest``: what has got no entry is left out from now on, too."""
    sent = SentWords()
    for key in form.all("word_field"):
        if key not in fields:
            continue
        matcher, dropped = matchers[fields[key].vocabulary or ""], set(form.all(f"drop/{key}"))
        said = zip(form.all(f"word/{key}"), form.all(f"entry/{key}"), strict=False)
        for word, text in said:
            meanings = sent.meanings.setdefault(key, {})
            text = text.strip()
            if word in dropped:
                meanings[word] = None
            elif text:
                if (entry := matcher.match(text)) is None:
                    sent.wrong[key, word] = text
                else:
                    meanings[word] = entry.value
            elif drop_rest:
                meanings[word] = None
    return sent


def merged(before: Meanings, sent: SentWords) -> dict[str, dict[str, str | None]]:
    """The map after a form. What it does not name stays."""
    found = {key: dict(one) for key, one in before.items()}
    for key, words in sent.meanings.items():
        found.setdefault(key, {}).update(words)
    return {key: one for key, one in found.items() if one}


# As a file


FORMAT: Final = "harvester-rules"


def as_file(selectors: Mapping[str, Mapping[str, Any]], value_map: Meanings) -> bytes:
    data = {
        "format": FORMAT,
        "version": 1,
        "selectors": {key: dict(one) for key, one in selectors.items()},
        "value_map": {key: dict(one) for key, one in value_map.items()},
    }
    return json.dumps(data, ensure_ascii=False, indent=2).encode()


def from_file(content: bytes) -> tuple[dict[str, Place], dict[str, dict[str, str | None]]] | None:
    """The places and the map of such a file, with what a user may say; None: it is none."""
    try:
        data = json.loads(content)
        if data["format"] != FORMAT or data["version"] != 1:
            return None
        places = {
            str(key): place
            for key, one in data["selectors"].items()
            if (place := place_in(json.dumps([one["css"], one.get("attr") or ""]))) is not None
        }
        words = {
            str(key): {
                fold(word): value
                for word, value in one.items()
                if value is None or isinstance(value, str)
            }
            for key, one in data["value_map"].items()
        }
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return places, words

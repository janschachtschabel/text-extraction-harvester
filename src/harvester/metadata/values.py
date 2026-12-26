"""Values in the form that their field asks for. What does not fit is left out and named in a
note; nothing is cut, completed or guessed."""

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import Any, Final, Self

from harvester.metadata.definition import FieldDef
from harvester.metadata.licenses import read_license
from harvester.metadata.patterns import fits
from harvester.metadata.vocabulary import Entry, Matcher
from harvester.sources.urls import clean_url

_MAX_NOTE: Final = 500
_MAX_MATCHED: Final = 1000  # characters that a pattern gets to see
_LINES: Final = re.compile(r"[|\r\n]+")
_ISO_DATE: Final = re.compile(r"(\d{4}-\d{2}-\d{2})([T ]\d.*)?")
_GERMAN_DATE: Final = re.compile(
    r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:,? (?:um )?(\d{1,2}:\d{2}(?::\d{2})?)(?: Uhr)?)?"
)
_TIME: Final = re.compile(r"(\d{1,2})[:.](\d{2})(?::(\d{2}))?(?: Uhr)?|(\d{1,2}) Uhr")
_NUMBER: Final = re.compile(r"[+-]?\d{1,15}(\.\d{1,15})?")
_LONG_NUMBER: Final = re.compile(r"-?\d{1,309}(\.\d{1,340})?")
_MAX_INTEGER: Final = 2**63 - 1  # as databases and most programs have them
_THOUSANDS: Final = (  # with their decimal sign, German and English
    (re.compile(r"[+-]?\d{1,3}(\.\d{3})+(,\d+)?"), "."),
    (re.compile(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?"), ","),
)
_BOOLEANS: Final = {
    **dict.fromkeys(("true", "yes", "1", "ja", "wahr"), True),
    **dict.fromkeys(("false", "no", "0", "nein", "falsch"), False),
}


class Word(str):
    """A name together with the other words for the same thing, such as its address."""

    others: tuple[str, ...]

    def __new__(cls, word: str, others: tuple[str, ...]) -> Self:
        self = super().__new__(cls, word)
        self.others = others
        return self


class ScreenshotPath(str):
    """The address of a screenshot on this server. The exports put the name of the server before
    it, so nobody else may name one: the same characters in a page or a file are no address."""


@dataclass(frozen=True)
class Normalized:
    """``value`` as JSON has it, a list if the field is ``multiple``; None: nothing usable.
    ``note``: what stood there and was left out."""

    value: Any = None
    note: str | None = None


def normalize(
    field: FieldDef, raw: object, matchers: Mapping[str, Matcher], *, imported: bool = False
) -> Normalized:
    """``raw`` is a text, a number, a list of such or an object. A text is several values only
    where the field takes several and ``|`` or a line break stands between them. In a column of
    an ``imported`` file ``;`` and ``,`` separate, too. ``matchers`` has one for every vocabulary
    of the field, by its key.

    A field with one value takes the first usable one; the others go into the note."""
    values: list[Any] = []
    seen = set()
    left: list[str] = []
    for part in parts_of(field, raw, matchers, imported=imported):
        value, unused = _one(field, part, matchers)
        same = json.dumps(value, sort_keys=True) if isinstance(value, dict) else value
        if value is not None and same not in seen:
            seen.add(same)
            if values and not field.multiple:
                unused = _shown(part)
            else:
                values.append(value)
        if unused:
            left.append(unused)
    return Normalized((values if field.multiple else values[0]) if values else None, as_note(left))


def as_note(left: Iterable[str]) -> str | None:
    """What was left out, each once."""
    note = " | ".join(dict.fromkeys(left))
    return (note if len(note) <= _MAX_NOTE else note[: _MAX_NOTE - 1] + "…") or None


def parts_of(
    field: FieldDef, raw: object, matchers: Mapping[str, Matcher], *, imported: bool = False
) -> list[Any]:
    """The single values in ``raw``, as `normalize` tells them apart."""
    if field.type == "object" and isinstance(raw, str):
        raw = _from_json(raw)  # an object in a cell, as the exports write it
    if isinstance(raw, list | tuple):
        return [one for one in raw if not _is_blank(one)]
    if not isinstance(raw, str) or not field.multiple:
        return [] if _is_blank(raw) else [raw]
    parts = _LINES.split(raw)
    if imported:
        matcher = matchers[field.vocabulary] if field.vocabulary else None
        # "Müller, Anna; Weber, Max" are two names, and "1,5; 2" two numbers.
        names = field.type in ("text", "long_text") and ";" in raw
        for separator in ";" if names or field.type == "number" else ";,":
            parts = [piece for one in parts for piece in _cut(field, one, separator, matcher)]
    return [one for one in parts if not _is_blank(one)]


def _cut(field: FieldDef, text: str, separator: str, matcher: Matcher | None) -> list[str]:
    """The cells of a list in a column. An entry like "Methode, Konzept" stays whole, as does an
    address, which may have both signs."""
    if matcher and matcher.match(text):
        return [text]
    if field.type == "url":
        return re.split(rf"{separator}\s*(?=https?://)", text)
    return text.split(separator)


def _from_json(text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


def _is_blank(raw: object) -> bool:
    return raw is None or raw in ([], {}) or (isinstance(raw, str) and not raw.strip())


def _shown(raw: object) -> str:
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
    return _clean(" ".join(text.split()))


def _clean(text: str) -> str:
    """Without half characters, which JSON can carry and the database cannot store."""
    return text.encode("utf-8", "replace").decode()


def _one(field: FieldDef, raw: Any, matchers: Mapping[str, Matcher]) -> tuple[Any, str]:
    """The value or None, and what was left out."""
    if field.type == "object":
        return _object(field, raw, matchers)
    value: Any = None
    if isinstance(raw, bool):
        value = raw if field.type == "boolean" else None
    elif field.type in ("number", "integer") and isinstance(raw, int | float):
        value = _of_number(raw, whole=field.type == "integer")
    elif isinstance(raw, str | int | float):
        text = _clean(str(raw)).strip()
        if field.vocabulary:
            matcher = matchers[field.vocabulary]
            entry = entry_of(matcher, text, raw.others if isinstance(raw, Word) else ())
            value = entry.value if entry else None
            if value is None and not matcher.vocabulary.closed:
                value = " ".join(text.split())
        elif field.type == "long_text":
            value = _fitting(field, text)
        elif field.type == "url" and isinstance(raw, ScreenshotPath):
            value = text
        else:
            text = " ".join(text.split())
            value = _fitting(field, text) if field.type == "text" else _READERS[field.type](text)
    return value, "" if value is not None else _shown(raw)


def words_of(raw: str | float) -> tuple[str, ...]:
    """The text of a single value, then the other names for the same."""
    return _clean(str(raw)).strip(), *(raw.others if isinstance(raw, Word) else ())


def entry_for(matcher: Matcher, raw: str | float) -> Entry | None:
    """The entry of the list that a single value means."""
    text, *others = words_of(raw)
    return entry_of(matcher, text, others)


def entry_of(matcher: Matcher, text: str, others: Iterable[str]) -> Entry | None:
    """The same for a text that is clean already, and its other names."""
    # The key of a licence is that of our templates; other lists have it as people write it.
    if (known := read_license(text)) and known.key == text:
        others = (*others, known.name)
    # An address says more than a name, which another list may have, too.
    words = sorted((text, *others), key=lambda one: not one.startswith("http"))
    return next(filter(None, map(matcher.match, words)), None)


def _object(field: FieldDef, raw: Any, matchers: Mapping[str, Matcher]) -> tuple[Any, str]:
    if not isinstance(raw, dict):
        return None, _shown(raw)
    known = {one.key: one for one in field.fields}
    value: dict[str, Any] = {}
    left = [f"{key}: {_shown(one)}" for key, one in raw.items() if key not in known]
    for key, sub_field in known.items():
        found = normalize(sub_field, raw.get(key), matchers)
        if found.value is not None:
            value[key] = found.value
        if found.note:
            left.append(f"{key}: {found.note}")
    return value or None, _clean(", ".join(left))


def _fitting(field: FieldDef, text: str) -> str | None:
    if field.max_length is not None and len(text) > field.max_length:
        return None
    if field.pattern and (len(text) > _MAX_MATCHED or not fits(field.pattern, text)):
        return None
    return text


def _of_number(raw: float, *, whole: bool) -> float | None:
    """A number that is one already, as in JSON: "1.234" may be a text with thousands, 1.234 not."""
    if isinstance(raw, int):
        return raw if abs(raw) <= _MAX_INTEGER else None
    if not math.isfinite(raw):
        return None
    if raw.is_integer() and abs(raw) <= _MAX_INTEGER:
        return int(raw)
    return None if whole else raw


def read_number(text: str) -> float | None:
    for grouped, sign in _THOUSANDS:
        both = grouped.fullmatch(text)
        # "1.234" alone may be either; without a second sign the dot is the decimal one.
        if both and (both[2] or text.count(sign) > 1):
            text = text.replace(sign, "")
    text = text.replace(",", ".")
    is_long = not _NUMBER.fullmatch(text)
    if is_long and not _LONG_NUMBER.fullmatch(text):
        return None
    value = float(text)
    if is_long and number_text(value) != text:  # it has more digits than we could keep
        return None
    return _of_number(value, whole=False)


def number_text(value: float) -> str:
    """As people write it, without an exponent; `read_number` gives the same number back."""
    return format(Decimal(repr(value)), "f")


def _integer(text: str) -> int | None:
    for grouped, sign in _THOUSANDS:
        both = grouped.fullmatch(text)
        if both and not both[2]:
            text = text.replace(sign, "")
    value = read_number(text)
    return value if isinstance(value, int) else None


def read_boolean(text: str) -> bool | None:
    return _BOOLEANS.get(text.casefold())


def _date(text: str) -> str | None:
    value = _datetime(text)
    return value and value[:10]


def _datetime(text: str) -> str | None:
    """In ISO form with the time zone that was given; a day without a time stays one."""
    german = _GERMAN_DATE.fullmatch(text)
    if german:
        day, month, year, clock = german.groups()
        text = f"{year}-{month:0>2}-{day:0>2}" + (f"T{clock:0>5}" if clock else "")
    iso = _ISO_DATE.fullmatch(text)
    if iso is None:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value.isoformat() if iso[2] else iso[1]


def _time(text: str) -> str | None:
    found = _TIME.fullmatch(text)
    if found is None:
        return None
    try:
        value = time(int(found[1] or found[4]), int(found[2] or 0), int(found[3] or 0))
    except ValueError:
        return None
    return value.isoformat("seconds" if found[3] else "minutes")


def is_address(text: str) -> bool:
    """Whether a field for addresses takes the text."""
    return _url(text) is not None


def _url(text: str) -> str | None:
    whole = re.fullmatch(r"https?://\S+", text, re.IGNORECASE)
    return text if whole and clean_url(text) else None


_READERS: Final = {
    "number": read_number,
    "integer": _integer,
    "boolean": read_boolean,
    "date": _date,
    "datetime": _datetime,
    "time": _time,
    "url": _url,
}

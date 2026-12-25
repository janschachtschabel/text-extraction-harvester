"""What the LLM has answered, and what of it counts.

The model may invent, and a page may have told it to. So nothing here trusts it: what needs a
quote counts only with words that are in the page, an address only if the page has it, and an
entry of a list only if the list has it, which `normalize` looks after. What is left out is named
in a note, in German like the pages.
"""

import html
import json
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from itertools import islice
from typing import Any, Final
from urllib.parse import urljoin

from harvester.llm import notice
from harvester.llm.notice import IMAGE, LINE, PARAGRAPH, Whose
from harvester.llm.question import FIT, Question, sub_fields
from harvester.metadata.definition import FieldDef
from harvester.metadata.engine import role_of
from harvester.metadata.licenses import (
    License,
    is_statement,
    license_in,
    license_places,
    place_of,
    read_license,
)
from harvester.metadata.values import as_note
from harvester.metadata.vocabulary import fold

_QUOTE: Final = range(3, 301)  # characters
_MAX_SHOWN: Final = 100
_MAX_REASON: Final = 300
_MAX_NUMBER: Final = 10**15
_MAX_PLACES: Final = 50  # of the same quote in a page
_MAX_LICENSES: Final = 300  # that a page names, the same one counted each time
# What some models write instead of null. An entry of a list may have such a name.
_NOTHINGS: Final = frozenset(
    (
        *("", "-", "null", "n/a", "unbekannt", "unknown", "keine angabe", "nicht angegeben"),
        "not specified",
    )
)

# All kinds of quotation marks, also those that people write in their place.
_MARKS: Final = str.maketrans(
    dict.fromkeys(
        "\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f\u2039\u203a\u2032\u2033\u00ab\u00bb\u00b4'`",
        '"',
    )
)
_LINK: Final = re.compile(r"!?\[([^\[\]]{0,1000})\]\([^()\s]{0,2000}(?: \"[^\"\n]{0,300}\")?\)")
_EMPHASIS: Final = re.compile(r"[*`\\]|(?<![^\W_])_{1,3}|_{1,3}(?![^\W_])")
_IMAGE_LINK: Final = re.compile(r"!\[(?=[^\[\]]{0,1000}\]\()")
# Between two parts of a quote that names several people at several places.
_GAP: Final = re.compile(r"\s*(?:\[\.\.\.\]|\[…\]|\.\.\.|…)\s*")
_TITLES: Final = frozenset(
    ("dr", "prof", "med", "phil", "rer", "nat", "dipl", "ing", "h", "c", "mult", "mag")
)
_NAME_PART: Final = re.compile(r"\w+|[,;:/|&]")
# Why something was left out. A note is stored so, in German, and has ": " and the words behind it;
# pages in another language have texts of their own, `answer_note.<key>`.
NOTES: Final[Mapping[str, str]] = {
    "no_quote": "Kein Zitat von der Seite",
    "quote_length": "Das Zitat ist zu kurz oder zu lang",
    "quote_not_there": "Dieses Zitat steht nicht auf der Seite",
    "address_not_there": "Diese Adresse steht nicht auf der Seite",
    "no_other_license": "Dieses Zitat nennt keine andere Lizenz",
    "different": "Die Seite nennt verschiedene Lizenzen",
    "model_other": "Die KI nannte eine andere Lizenz",
    "not_in_quote": "Steht nicht im Zitat",
    "no_version": "Dieses Zitat nennt keine Version einer Lizenz",
    "no_license": "Dieses Zitat nennt keine eindeutige Lizenz",
    # A `notice.Doubt`.
    "half": "Das Zitat lässt einen Teil der Lizenz weg",
    "unclear": "An dieser Stelle steht keine eindeutige Lizenz",
    "denied": "Diese Lizenz gilt nicht oder nur mit Einschränkung",
    "other_part": "Diese Lizenz gilt vielleicht nur für ein Bild oder einen anderen Teil",
    "no_image": "An dieser Stelle steht nichts von einem Bild",
    "alone": "Es ist nicht klar, wofür diese Lizenz gilt",
    "reserved": "Die Seite behält sich an anderer Stelle alle Rechte vor",
}
# A sentence about rights has one of these.
_RIGHTS: Final = re.compile(
    r"©|\(c\)|copyright|\b\w*rechte?[ns]?\b|\w*lizenz|\w*nutz(?:en|ung|bar)|"
    r"\bgemeinfreie?[nrs]?\b|\bfreie?[nrs]? (?:zugäng|verfüg)|nachdruck|\w*vervielfältig|"
    r"verwend(?:en|ung|bar)|kopier(?:en|t)|"
    r"weiter(?:gabe|geben|verbreit)|\brights?\b|licen[cs]|\bterms\b|permi(?:t|ssion)|public domain|"
    r"\bcc\b|creative commons|\breus(?:e|able)\b|"
    r"\bfree(?:ly)? (?:to (?:use|share|copy|adapt)|available)|https?://|www\."
)
_TOKEN: Final = re.compile(r"\w+|[^\w\s]")
_WORD: Final = re.compile(r"\w+")
_ADDRESS: Final = re.compile(r"(?:https?://|www\.)[^\s<>\"'|\\^`{}\[\]]+", re.IGNORECASE)
_TARGET: Final = re.compile(r"\]\(([^()\s]{1,2000})")
_SCHEME: Final = re.compile(r"https?://", re.IGNORECASE)


@dataclass(frozen=True)
class PageText:
    """A page as the harvester has stored it. ``text`` is all of it, also what was too long for
    the question."""

    text: str
    page_data: Mapping[str, Any]
    url: str
    final_url: str | None = None

    @cached_property
    def _strings(self) -> list[str]:
        return [self.text, *_strings(self.page_data)]

    @cached_property
    def _words(self) -> str:
        """All texts, each once as it is and once as people see it, without Markdown. Between two
        of them is a sign that no quote has; `notice` has signs for lines and images."""
        plain = _EMPHASIS.sub("", _LINK.sub(r"\1", _IMAGE_LINK.sub(f"{IMAGE}[", self.text)))
        raw = _IMAGE_LINK.sub(f"{IMAGE}![", self.text)
        # `fold` does more with a text that is an address, so none may be the first thing here.
        texts = [raw, plain, *(text for _, text in _data_texts(self.page_data))]
        words = _same_marks("\0".join(["", *map(_in_lines, texts), ""]))
        return re.sub(f" ?([{LINE}{PARAGRAPH}{IMAGE}]) ?", r"\1", words)

    @cached_property
    def _starts(self) -> list[int]:
        """Where each of the texts in `_words` begins."""
        return [one.end() for one in re.finditer("\0", self._words)][:-1]

    @cached_property
    def _data_keys(self) -> list[str]:
        return [_same_marks(keys) for keys, _ in _data_texts(self.page_data)]

    @cached_property
    def _addresses(self) -> dict[str, str]:
        """As the page writes them, by what two ways to write the same have in common."""
        own = self.final_url or self.url
        found = [self.url, own]
        for text in self._strings:
            for one in _ADDRESS.findall(text):
                found += [one, one.rstrip(".,;:!?*_)")]
        for target in _TARGET.findall(self.text):
            try:
                found.append(urljoin(own, target))
            except ValueError:  # such as http://[x
                continue
        return {_address(one): one for one in reversed(found)}

    def places(self, quote: str, *, any_dash: bool = False) -> Iterator[tuple[int, int]]:
        """Where the page has these words. Case, spaces, soft hyphens and the kinds of quotation
        marks do not count; half a word is not that word. ``any_dash``: "CC-BY" is "CC BY"."""
        tokens = _TOKEN.findall(_same_marks(quote))
        between = f"{notice.BLANKS}{{0,2}}"
        if any_dash:
            tokens = [one for one in tokens if one != "-"]
            between = rf"{notice.BLANKS}{{0,2}}(?:-{notice.BLANKS}?)?"
        if not tokens:
            return
        pattern = between.join(map(re.escape, tokens))
        before = r"(?<!\w)" if re.match(r"\w", tokens[0]) else ""
        after = r"(?!\w)" if re.match(r"\w", tokens[-1]) else ""
        for found in re.finditer(f"{before}{pattern}{after}", self._words):
            yield found.span()

    def address(self, raw: str) -> str | None:
        """The address as the page has it, or None if it has it nowhere."""
        raw = raw.strip()
        found = self._addresses.get(_address(raw))
        return found if found is None or _SCHEME.match(found) else raw

    def _text_at(self, place: int) -> tuple[int, str, str | None]:
        """The text with this place: where it begins, itself, and its keys if it is page data."""
        number = bisect_right(self._starts, place) - 1
        start = self._starts[number]
        text = self._words[start : self._words.index("\0", start)]
        return start, text, self._data_keys[number - 2] if number >= 2 else None

    def doubt(
        self,
        quote: str,
        whose: Whose,
        license_: License | None,
        find: Callable[[str], tuple[int, int] | None],
    ) -> notice.Doubt | None:
        """What speaks against the licence of the quote; None if one of its places is good.
        ``find``: where the licence is in the words of the quote."""
        doubts: list[notice.Doubt] = []
        for start, end in islice(self.places(quote, any_dash=True), _MAX_PLACES):
            place = find(notice.plain(self._words[start:end]))
            if place is None:
                continue
            first, text, keys = self._text_at(start)
            begin, stop = (start - first + one for one in place)
            found = notice.doubt(text, begin, stop, whose, license_, keys, self._names)
            if found is None:
                return None
            doubts.append(found)
        return doubts[0] if doubts else "unclear"

    @cached_property
    def is_reserved(self) -> bool:
        return notice.is_reserved(self._words)

    @cached_property
    def _names(self) -> frozenset[str]:
        """The words that only have a capital letter, folded: names, or nouns of a German page."""
        small: set[str] = set()
        large: set[str] = set()
        for text in self._strings:
            for word in _WORD.findall(unicodedata.normalize("NFC", text)):
                (small if word[0].islower() else large).add(word)
        return frozenset(one.casefold() for one in large) - {one.casefold() for one in small}

    @cached_property
    def _own_licenses(self) -> list[License]:
        """Those that sentences name for the page itself."""
        found: dict[License, None] = {}
        for start, end in islice(license_places(self._words), _MAX_LICENSES):
            first, text, keys = self._text_at(start)
            begin, stop = start - first, end - first
            license_ = notice.sentence_license(text, begin, stop)
            if (
                license_
                and license_ not in found
                and notice.doubt(text, begin, stop, "page", license_, keys, self._names) is None
            ):
                found[license_] = None
        return list(found)

    def other_license(self, license_: License) -> License | None:
        """Another one that the page names for itself."""
        for one in self._own_licenses:
            versions = {one.version, license_.version} - {None}
            if one.key != license_.key or len(versions) > 1:
                return one
        return None


@dataclass(frozen=True)
class Fit:
    """Whether a page is one that the user wants."""

    fits: bool | None  # None: the model cannot tell
    reason: str = ""  # why not


@dataclass(frozen=True)
class Answer:
    """``fields``: by the keys of the fields, each with ``value`` and ``quote``, as `Facts` has
    them, and with a ``note`` if something was left out; ``value`` may be None then. A field that
    the model left empty is not there.

    ``problems``: why the answer could not be read at all; one more try may help, see
    `repair_message`."""

    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    fit: Fit | None = None  # None: nobody has asked, or the answer does not say it


def read(question: Question, completion_text: str, page: PageText) -> Answer:
    data = _parsed(completion_text)
    if not isinstance(data, dict):
        return Answer(problems=["Die Antwort ist kein lesbares JSON-Objekt."])
    numbered = {f"f{number}": one for number, one in enumerate(question.fields, 1)}
    if data and not data.keys() & numbered.keys():
        return Answer(problems=["Die Antwort hat keines der Felder, nach denen gefragt war."])
    fields = {}
    for name, one in numbered.items():
        if found := _checked(one, data.get(name), question, page):
            fields[one.key] = found
    return Answer(fields, fit=_fit(data.get(FIT)) if question.has_fit else None)


def _fit(raw: object) -> Fit | None:
    if not isinstance(raw, dict) or not isinstance(fits := raw.get("fits"), bool | None):
        return None
    said = raw.get("reason")
    reason = " ".join(_clean(said).split()) if isinstance(said, str) else ""
    return Fit(fits, "" if fold(reason) in _NOTHINGS else reason[:_MAX_REASON])


def repair_message(problems: list[str], fields: str = "the fields f1, f2, ...") -> dict[str, Any]:
    """Asks for the same answer again, after the messages of the question and the answer.
    ``fields``: what it has to have."""
    text = f"Your answer could not be used. Send it again as one complete JSON object with {fields}"
    text += " and nothing else: no comments, no Markdown.\n"
    return {"role": "user", "content": text + "\n".join(problems)}


# The JSON


def _parsed(text: str) -> object:
    text = text.rpartition("</think>")[2]
    start = text.find("{")
    # Without an object around it there is none in it, such as in a list of them.
    if start < 0 or text[:start].rstrip().endswith("["):
        return None
    try:
        # Python reads NaN and Infinity, which are no JSON. What comes after the object is left.
        return json.JSONDecoder(parse_constant=lambda _: None).raw_decode(text, start)[0]
    except (ValueError, RecursionError):
        return None


# One field


def _checked(
    field: FieldDef, raw: object, question: Question, page: PageText
) -> dict[str, Any] | None:
    quote = ""
    if field.needs_quote and isinstance(raw, dict) and "value" in raw:
        said = raw.get("quote")
        raw, quote = raw["value"], _clean(said).strip() if isinstance(said, str) else ""
    notes: list[str] = []
    value = _cleaned(field, raw, question, page, notes)
    if value is None:
        return _result(None, None, notes) if notes else None
    if not field.needs_quote:
        return _result(value, None, notes)
    if fold(quote) in _NOTHINGS:
        problem = f"{NOTES['no_quote']}: {_shown(value)}"
    elif len(quote) not in _QUOTE:
        problem = f"{NOTES['quote_length']}: {_shown(quote)}"
    elif not _is_there(field, quote, page):
        problem = f"{NOTES['quote_not_there']}: {_shown(quote)}"
    else:
        value = _proven(field, value, quote, question, page, notes)
        return _result(value, None if value is None else quote, notes)
    return _result(None, None, [problem])


def _is_there(field: FieldDef, quote: str, page: PageText) -> bool:
    """Whether the page has the quote. People may stand at several places, a licence may not: what
    is between them could deny it."""
    if license_in(quote):
        return next(page.places(quote, any_dash=True), None) is not None
    is_people = field.multiple and field.type == "text" and not role_of(field)
    parts = _GAP.split(quote) if is_people else [quote]
    return next(page.places(quote), None) is not None or (
        len(parts) > 1 and all(len(one) >= _QUOTE.start and any(page.places(one)) for one in parts)
    )


def _result(value: Any, quote: str | None, notes: list[str]) -> dict[str, Any]:
    note = as_note(notes)
    return {"value": value, "quote": quote} | ({"note": note} if note else {})


def _cleaned(
    field: FieldDef, raw: object, question: Question, page: PageText, notes: list[str]
) -> Any:
    """The value without what says nothing, what nobody has asked for, and addresses that the
    page does not have; None if nothing is left."""
    if isinstance(raw, list):
        values = [_cleaned(field, one, question, page, notes) for one in raw]
        return [one for one in values if one is not None] or None
    if field.type == "object":
        if not isinstance(raw, dict):
            return None
        inner = {
            one.key: _cleaned(one, raw.get(name), question, page, notes)
            for name, one in sub_fields(field).items()
        }
        return {key: one for key, one in inner.items() if one is not None} or None
    if not isinstance(raw, str):
        # 1e999 is infinite in Python, and a number of a page is never as large as this.
        is_number = isinstance(raw, int | float) and abs(raw) <= _MAX_NUMBER
        return raw if is_number else None
    text = _clean(raw)
    if field.vocabulary:
        return question.renamed.get(field.vocabulary, {}).get(text, text) if text.strip() else None
    if fold(text) in _NOTHINGS:
        return None
    if field.type == "url":
        address = page.address(text)
        if address is None:
            notes.append(f"{NOTES['address_not_there']}: {_shown(text)}")
        return address
    return text


def _proven(
    field: FieldDef,
    value: Any,
    quote: str,
    question: Question,
    page: PageText,
    notes: list[str],
) -> Any:
    """What of the value the quote says. A licence is what the quote names, whatever the model
    makes of it. A name and every other short text stands in the quote as a whole."""
    role = role_of(field)
    if role == "custom_license":
        # The page's own words: a sentence about rights is not to be told in other ones.
        has_other = any(role_of(one) == "license" for one in question.fields)
        is_other = not (license_in(quote) and has_other) or notice.denies(_same_marks(quote))
        words = _same_marks(quote)
        of_image = notice.is_credit_of_image(words) and not license_in(quote)
        if is_statement(quote) and _RIGHTS.search(words) and is_other and not of_image:
            return quote
        notes.append(f"{NOTES['no_other_license']}: {_shown(quote)}")
        return None
    texts = [one for one in (value if isinstance(value, list) else [value]) if isinstance(one, str)]
    is_text = field.type == "text" or (field.type == "long_text" and field.names_license)
    of_image = is_text and is_image_license(field)
    may_name = of_image or (is_text and any(map(read_license, texts)))
    if role in ("license", "license_version") or (may_name and not field.vocabulary):
        whose: Whose = "page" if role else "image" if of_image else "any"
        return _proven_license(field, value, texts, quote, whose, page, notes)
    if field.type == "object":
        return _proven_object(field, value, quote, notes)
    if field.vocabulary and field.names_license:
        return _proven_entry(value, texts, quote, notes)
    if not is_text or field.vocabulary:
        return value
    kept = _said_in(texts, quote, notes)
    return (kept if isinstance(value, list) else kept[0]) if kept else None


def _proven_license(
    field: FieldDef,
    value: Any,
    texts: list[str],
    quote: str,
    whose: Whose,
    page: PageText,
    notes: list[str],
) -> Any:
    role = role_of(field)
    named = license_in(quote)
    result: Any
    if named:
        result = {"license": named.key, "license_version": named.version}.get(
            role or "", named.name
        )
        found = page.doubt(quote, whose, named, _place_of_license)
    elif role != "license_version" and not any(map(read_license, texts)):
        # A licence of a list that a user has made, or that of an image, such as of Pixabay.
        kept = _said_in(texts, quote, notes)
        if not kept:
            return None
        result = value if len(kept) == len(texts) else kept
        first = _same_marks(kept[0])
        found = page.doubt(quote, whose, None, lambda words: place_of(first, words))
    else:
        result, found = None, None
    if result is None:
        what = "no_version" if role == "license_version" else "no_license"
        notes.append(f"{NOTES[what]}: {_shown(quote)}")
        return None
    if found:
        notes.append(f"{NOTES[found]}: {_shown(quote)}")
        return None
    if whose == "page" and page.is_reserved:
        notes.append(f"{NOTES['reserved']}: {_shown(quote)}")
        return None
    if named and whose == "page" and (other := page.other_license(named)):
        notes.append(f"{NOTES['different']}: {named.name}, {other.name}")
        return None
    said = next(filter(None, map(read_license, texts)), None)
    if named and said and said.key != named.key:
        notes.append(f"{NOTES['model_other']}: {_shown(value)}")
    return result


def _proven_entry(value: Any, texts: list[str], quote: str, notes: list[str]) -> Any:
    """An entry of a list of licences that has no place in the page data: another licence than
    that of the quote is none."""
    named = license_in(quote)
    if named and any((said := read_license(one)) and said.key != named.key for one in texts):
        notes.append(f"{NOTES['model_other']}: {_shown(value)}")
        return None
    return value


def _place_of_license(words: str) -> tuple[int, int] | None:
    places = list(license_places(words))
    return (min(one[0] for one in places), max(one[1] for one in places)) if places else None


def is_image_license(field: FieldDef) -> bool:
    """Whether it is about the licence of an image, and not that of the page."""
    names = f"{field.key} {field.label.get('de')} {field.label.get('en')}"
    names = fold(re.sub(r"[\W_]+", " ", names))
    return bool(re.search("lizenz|licen[cs]e", names)) and notice.names_image(names)


def _proven_object(field: FieldDef, value: Any, quote: str, notes: list[str]) -> Any:
    """An object, or a list of them, without the short texts that the quote does not have."""
    if isinstance(value, list):
        return [one for raw in value if (one := _proven_object(field, raw, quote, notes))] or None
    if not isinstance(value, dict):
        return None
    kept = {}
    for one in field.fields:
        inner = value.get(one.key)
        if one.type == "object" and inner is not None:
            inner = _proven_object(one, inner, quote, notes)
        elif one.type == "text" and not one.vocabulary and inner is not None:
            texts = [text for text in _listed(inner) if isinstance(text, str)]
            said = _said_in(texts, quote, notes)
            inner = (said if isinstance(inner, list) else said[0]) if said else None
        if inner is not None:
            kept[one.key] = inner
    return kept or None


def _listed(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _said_in(texts: list[str], quote: str, notes: list[str]) -> list[str]:
    kept = [one for one in texts if _has_name(quote, one)]
    if left := [one for one in texts if one not in kept]:
        notes.append(f"{NOTES['not_in_quote']}: {_shown(left)}")
    return kept


def _has_name(quote: str, name: str) -> bool:
    """Whether the words stand side by side in the quote, as they are or as in "Müller, Anna".
    Titles such as "Dr." may be between them, but the quote must have those of the name."""
    there = _name_parts(_GAP.sub(" | ", quote))
    wanted = _name_parts(name)
    if not re.search(r"\w", name) or not set(re.findall(r"\w+", " ".join(wanted))) <= set(there):
        return False
    there, wanted = _without_titles(there), _without_titles(wanted)
    if wanted.count(",") == 1:
        comma = wanted.index(",")
        ways = [wanted, wanted[comma + 1 :] + wanted[:comma]]
    else:
        ways = [wanted]
        ways += [[*wanted[at:], ",", *wanted[:at]] for at in range(1, len(wanted))]
    return any(_has_run(there, way) for way in ways)


def _has_run(there: list[str], way: list[str]) -> bool:
    size = len(way)
    for at in range(len(there) - size + 1):
        # One word before a colon is no name: "Text: Anna".
        is_label = size == 1 and there[at + 1 : at + 2] == [":"]
        if size and there[at : at + size] == way and not is_label:
            return True
    return False


def _name_parts(text: str) -> list[str]:
    return _NAME_PART.findall(_same_marks(text))


def _without_titles(parts: list[str]) -> list[str]:
    return [one for one in parts if one not in _TITLES]


# Texts


def _same_marks(text: str) -> str:
    return fold(text.translate(_MARKS))


def _in_lines(text: str) -> str:
    """With the signs of `notice` for its lines. One that begins with a small letter goes on with
    the sentence before."""
    parts: list[str] = []
    is_new = False
    for line in text.replace("\0", " ").splitlines():
        if not (line := line.strip()):
            is_new = True
            continue
        if parts:
            parts.append(PARAGRAPH if is_new else " " if line[0].islower() else LINE)
        parts.append(line)
        is_new = False
    return "".join(parts)


def _address(text: str) -> str:
    return _SCHEME.sub("", html.unescape(text.strip())).rstrip("/").casefold()


def _clean(text: str) -> str:
    """Without half characters, which JSON can carry and the database cannot store."""
    return text.encode("utf-8", "replace").decode()


def _shown(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(map(_shown, value))[:_MAX_SHOWN]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= _MAX_SHOWN else f"{text[:_MAX_SHOWN]}…"


def _strings(data: object) -> Iterator[str]:
    """Every text in the page data."""
    return (text for _, text in _data_texts(data))


def _data_texts(data: object) -> Iterator[tuple[str, str]]:
    """Every text in the page data, after the keys that lead to it."""
    waiting = [("", data)]
    while waiting:
        keys, one = waiting.pop()
        if isinstance(one, str):
            yield keys, one
        elif isinstance(one, Mapping):
            waiting += [
                (f"{keys} {re.sub(r'[\W_]+', ' ', str(key))}", it) for key, it in one.items()
            ]
        elif isinstance(one, list):
            waiting += [(keys, it) for it in one]

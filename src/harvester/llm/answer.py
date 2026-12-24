"""What the LLM has answered, and what of it counts.

The model may invent, and a page may have told it to. So nothing here trusts it: what needs a
quote counts only with words that are in the page, an address only if the page has it, and an
entry of a list only if the list has it, which `normalize` looks after. What is left out is named
in a note, in German like the pages.
"""

import html
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from itertools import islice
from typing import Any, Final
from urllib.parse import urljoin

from harvester.llm.question import Question, sub_fields
from harvester.metadata.definition import FieldDef
from harvester.metadata.engine import role_of
from harvester.metadata.licenses import License, is_statement, read_license
from harvester.metadata.values import as_note
from harvester.metadata.vocabulary import fold

_QUOTE: Final = range(3, 301)  # characters
_MAX_SHOWN: Final = 100
_MAX_PLACES: Final = 50  # of the same quote in a page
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
_TOKEN: Final = re.compile(r"\w+|[^\w\s]")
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
        of them is a sign that no quote has."""
        plain = _EMPHASIS.sub("", _LINK.sub(r"\1", self.text))
        # `fold` does more with a text that is an address, so none may be the first thing here.
        return _same_marks("\0".join(["", *self._strings, plain, ""]))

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

    def places(self, quote: str) -> Iterator[tuple[int, int]]:
        """Where the page has these words. Case, spaces, soft hyphens and the kinds of quotation
        marks do not count; half a word is not that word."""
        tokens = _TOKEN.findall(_same_marks(quote))
        if not tokens:
            return
        pattern = " ?".join(map(re.escape, tokens))
        before = r"(?<!\w)" if re.match(r"\w", tokens[0]) else ""
        after = r"(?!\w)" if re.match(r"\w", tokens[-1]) else ""
        for found in re.finditer(f"{before}{pattern}{after}", self._words):
            yield found.span()

    def address(self, raw: str) -> str | None:
        """The address as the page has it, or None if it has it nowhere."""
        raw = raw.strip()
        found = self._addresses.get(_address(raw))
        return found if found is None or _SCHEME.match(found) else raw

    def has_whole(self, license_: License, quote: str) -> bool:
        """Whether the licence does not go on after the quote: "CC BY" is another one than the
        "CC BY-SA" it may be cut from."""
        for start, end in islice(self.places(quote), _MAX_PLACES):
            rest = self._words[end : end + 200].partition("\0")[0]
            longer = (
                read_license(self._words[start : end + one.end()].rstrip('.,;:)]>|*"'))
                for one in islice(re.finditer(r"\S+", rest), 15)
            )
            if all(one is None or one.key == license_.key for one in longer):
                return True
        return False


@dataclass(frozen=True)
class Answer:
    """``fields``: by the keys of the fields, each with ``value`` and ``quote``, as `Facts` has
    them, and with a ``note`` if something was left out; ``value`` may be None then. A field that
    the model left empty is not there.

    ``problems``: why the answer could not be read at all; one more try may help, see
    `repair_message`."""

    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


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
    return Answer(fields)


def repair_message(problems: list[str]) -> dict[str, Any]:
    """Asks for the same answer again, after the messages of the question and the answer."""
    text = "Your answer could not be used. Send it again as one complete JSON object with the "
    text += "fields f1, f2, ... and nothing else: no comments, no Markdown.\n"
    return {"role": "user", "content": text + "\n".join(problems)}


# The JSON


def _parsed(text: str) -> object:
    text = text.rpartition("</think>")[2]
    start, end = text.find("{"), text.rfind("}")
    # Without an object around it there is none in it, such as in a list of them.
    if start < 0 or text[:start].rstrip().endswith("["):
        return None
    try:
        # Python reads NaN and Infinity, which are no JSON.
        return json.loads(text[start : end + 1], parse_constant=lambda _: None)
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
        problem = f"Kein Zitat von der Seite: {_shown(value)}"
    elif len(quote) not in _QUOTE:
        problem = f"Das Zitat ist zu kurz oder zu lang: {_shown(quote)}"
    elif next(page.places(quote), None) is None:
        problem = f"Dieses Zitat steht nicht auf der Seite: {_shown(quote)}"
    else:
        value = _proven(field, value, quote, question, page, notes)
        return _result(value, None if value is None else quote, notes)
    return _result(None, None, [problem])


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
        return raw if isinstance(raw, bool | int | float) else None
    text = _clean(raw)
    if field.vocabulary:
        return question.renamed.get(field.vocabulary, {}).get(text, text) if text.strip() else None
    if fold(text) in _NOTHINGS:
        return None
    if field.type == "url":
        address = page.address(text)
        if address is None:
            notes.append(f"Diese Adresse steht nicht auf der Seite: {_shown(text)}")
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
    makes of it. A name and every other short text has only words of the quote."""
    role = role_of(field)
    named = read_license(quote)
    if role == "custom_license":
        # The page's own words: a sentence about rights is not to be told in other ones.
        has_other = any(role_of(one) == "license" for one in question.fields)
        if is_statement(quote) and not (named and has_other):
            return quote
        notes.append(f"Dieses Zitat nennt keine andere Lizenz: {_shown(quote)}")
        return None
    texts = [one for one in (value if isinstance(value, list) else [value]) if isinstance(one, str)]
    said = next(filter(None, map(read_license, texts)), None)
    if role in ("license", "license_version") or (said and field.type == "text"):
        if role == "license" and named is None and fold(quote) in map(fold, texts):
            return value  # a licence of a list that a user has made
        if named is None or (role == "license_version" and not named.version):
            what = "Version einer Lizenz" if role == "license_version" else "eindeutige Lizenz"
            notes.append(f"Dieses Zitat nennt keine {what}: {_shown(quote)}")
            return None
        if not page.has_whole(named, quote):
            notes.append(f"Das Zitat lässt einen Teil der Lizenz weg: {_shown(quote)}")
            return None
        if role == "license_version":
            return named.version
        if said and said.key != named.key:
            notes.append(f"Die KI nannte eine andere Lizenz: {_shown(value)}")
        return named.key if role == "license" else _name(named)
    if field.type != "text" or field.vocabulary:
        return value
    words = _words(quote)
    kept = [one for one in texts if _words(one) and _words(one) <= words]
    if left := [one for one in texts if one not in kept]:
        notes.append(f"Steht nicht im Zitat: {_shown(left)}")
    return (kept if isinstance(value, list) else kept[0]) if kept else None


def _name(license_: License) -> str:
    """As people write it: ``CC BY-SA 4.0``."""
    parts = license_.key.split("_")[1:]
    name = "CC0" if parts == ["0"] else f"CC {'-'.join(parts)}"
    return f"{name} {license_.version}" if license_.version else name


# Texts


def _same_marks(text: str) -> str:
    return fold(text.translate(_MARKS))


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", _same_marks(text)))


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
    waiting = [data]
    while waiting:
        one = waiting.pop()
        if isinstance(one, str):
            yield one
        elif isinstance(one, Mapping):
            waiting += one.values()
        elif isinstance(one, list):
            waiting += one

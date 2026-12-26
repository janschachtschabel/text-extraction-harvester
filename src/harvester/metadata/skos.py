"""Lists of values in SKOS, as SkoHub publishes them: a concept scheme with its top concepts, a
graph of JSON-LD, or a plain list of concepts.

A list of this app has no levels. So the concepts come in the order of the tree, each one above
those below it, and whoever reads the file is told that the levels are gone.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from harvester.metadata.definition import MAX_LABEL, Label, validated
from harvester.metadata.vocabulary import MAX_ENTRIES, Entry, fold, is_uri

_PREFIXES: Final = ("", "skos:", "http://www.w3.org/2004/02/skos/core#", "dct:", "dcterms:")
_LANGUAGES: Final = ("de", "en")
_SYNONYMS: Final = 100  # as in `Entry`
type _Json = Mapping[str, Any]


@dataclass(frozen=True)
class Scheme:
    name: Label  # empty if the file has none
    entries: Sequence[Entry]
    has_levels: bool  # which are gone now


def part(item: _Json, *names: str) -> Any:
    """The first of these that the concept has, with or without a prefix."""
    for name in names:
        for prefix in _PREFIXES:
            if (value := item.get(prefix + name)) is not None:
                return value
    return None


def words(value: Any) -> dict[str, list[str]]:
    """The words of a label by their languages, in each way to write them: a text, texts by
    language, and the values of JSON-LD. One without a language is there under ``""``."""
    found: dict[str, list[str]] = {}

    def add(language: str, text: Any) -> None:
        if isinstance(text, str) and text.strip():
            found.setdefault(language.lower().partition("-")[0], []).append(text.strip())

    for one in value if isinstance(value, list) else [value]:
        if isinstance(one, str):
            add("", one)
        elif isinstance(one, dict) and "@value" in one:
            add(str(one.get("@language", "")), one["@value"])
        elif isinstance(one, dict):
            for language, texts in one.items():
                for text in texts if isinstance(texts, list) else [texts]:
                    add(language, text)
    return found


def label_of(value: Any) -> dict[str, str]:
    """German and English. Is there neither, the first word of another language is better than
    none."""
    known = words(value)
    label = {one: known[one][0] for one in _LANGUAGES if one in known}
    if not label and known:
        label = {"de": next(iter(known.values()))[0]}
    return {language: text[:MAX_LABEL] for language, text in label.items()}


def _id(item: Any) -> str:
    if isinstance(item, dict):
        item = part(item, "id", "@id", "uri")
    return item.strip() if isinstance(item, str) else ""


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _is(item: _Json, kind: str) -> bool:
    kinds = _items(item.get("type")) + _items(item.get("@type"))
    return any(isinstance(one, str) and one.endswith(kind) for one in kinds)


def read_scheme(data: object) -> Scheme | None:
    """The list in a file; None if it is no SKOS. `DefinitionError` if an entry is unusable."""
    scheme: _Json = {}
    if isinstance(data, dict) and isinstance(data.get("@graph"), list):
        graph = [one for one in data["@graph"] if isinstance(one, dict)]
        scheme = next((one for one in graph if _is(one, "ConceptScheme")), {})
        tops = [one for one in graph if _is(one, "Concept")]
    elif isinstance(data, dict) and part(data, "hasTopConcept") is not None:
        scheme = data
        tops = _items(part(data, "hasTopConcept"))
    elif isinstance(data, list) and any(
        isinstance(one, dict) and part(one, "prefLabel") is not None for one in data
    ):
        tops = data
    else:
        return None
    entries, has_levels = _in_order(tops, _items(part(scheme, "hasTopConcept")))
    name = label_of(part(scheme, "title", "prefLabel", "name"))
    return Scheme(Label(**name), entries, has_levels)


def _in_order(tops: Sequence[Any], first: Sequence[Any]) -> tuple[list[Entry], bool]:
    """Every concept once, each one before those below it. ``first``: the order of the top ones,
    where the concepts themselves are in a graph."""
    concepts: dict[str, _Json] = {}
    below: dict[str, dict[str, None]] = {}  # in their order, each once
    waiting: list[tuple[Any, str]] = [(one, "") for one in reversed(tops)]
    while waiting and len(concepts) <= MAX_ENTRIES:
        item, parent = waiting.pop()
        key = _id(item)
        parents = [parent]
        if isinstance(item, dict):
            # Without an address it is known by its word.
            key = key or next(iter(label_of(part(item, "prefLabel", "label")).values()), "")
            parents += map(_id, _items(part(item, "broader")))
        for one in parents:
            if key and one and one != key:
                below.setdefault(one, {})[key] = None
        # One that is only named is elsewhere in the graph.
        is_whole = isinstance(item, dict) and part(item, "prefLabel", "label") is not None
        if key and is_whole and key not in concepts:
            concepts[key] = item
            waiting += [(one, key) for one in reversed(_items(part(item, "narrower")))]
    children = {child for one in concepts for child in below.get(one, ()) if child in concepts}
    tops_first = [_id(one) for one in first]
    # What is only below itself, in a circle, comes last.
    roots = [*tops_first, *(one for one in concepts if one not in children), *concepts]
    entries: list[Entry] = []
    known: set[str] = set()
    for key in _walk(roots, below):
        if key in concepts and fold(key) not in known:
            known.add(fold(key))
            entries.append(_entry(key, concepts[key]))
    return entries, bool(children)


def _walk(roots: Sequence[str], below: Mapping[str, Mapping[str, None]]) -> Iterator[str]:
    seen: set[str] = set()
    for root in roots:
        waiting = [root]
        while waiting:
            key = waiting.pop()
            if key not in seen:
                seen.add(key)
                yield key
                waiting += reversed(list(below.get(key, ())))


def _entry(key: str, item: _Json) -> Entry:
    label = label_of(part(item, "prefLabel", "label"))
    others = [
        text
        for name in ("altLabel", "altLabels")
        for texts in words(part(item, name)).values()
        for text in texts
    ]
    # An id that is a code may have the address beside it.
    uri = part(item, "uri")
    return entry(key, label or {"de": key.rpartition("/")[2] or key}, others, uri=uri)


def entry(
    value: str, label: Mapping[str, str], synonyms: Sequence[str], *, uri: object = None
) -> Entry:
    """``uri``: left out if it is no web address."""
    known = {fold(one) for one in label.values()}
    others = [one for one in dict.fromkeys(synonyms) if fold(one) not in known]
    known_uri = uri.strip() if isinstance(uri, str) and is_uri(uri.strip()) else ""
    data = {"value": value, "label": label, "synonyms": others[:_SYNONYMS], "uri": known_uri}
    return validated(Entry, data)

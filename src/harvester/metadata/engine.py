"""From the facts about a page to the values of its record. Pure: the same facts, definition and
vocabularies always give the same values."""

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal, Self

from harvester.metadata.definition import FieldDef, Origin, PageSource, SetDefinition
from harvester.metadata.licenses import (
    License,
    is_statement,
    license_address,
    license_in,
    place_of,
    read_license,
    read_version,
)
from harvester.metadata.page_values import Facts, declared_license, doubt, port, read
from harvester.metadata.values import (
    ScreenshotPath,
    as_note,
    entry_for,
    is_address,
    normalize,
    parts_of,
    words_of,
)
from harvester.metadata.vocabulary import Matcher, fold, is_uri
from harvester.previews.paths import is_path

type ValueOrigin = Origin | Literal["manual"]
# The first question to the LLM, and with a type of content that only its answer has named, the
# second one with the fields of the extension.
type Stage = Literal["base", "extension"]
type _Candidate = tuple[Any, str | _Model | None]  # a raw value, and the detail of `Value`
type _Found = tuple[Value | None, str | None]  # with the note


@dataclass(frozen=True)
class Value:
    """A value of a record. A ``manual`` one may be None: the user wants the field empty, or has
    corrected another part of the same licence or image, or the field has changed and the value
    does not fit any more, which a note says then."""

    value: Any  # as JSON has it; a list if the field takes several
    label: Any  # of an entry of a vocabulary: {"de": ..., "en": ...}, or a list with them
    origin: ValueOrigin
    detail: str | None  # the column of the file, the place in the page, or the model
    computed: "Value | None" = None  # what stands here again without the ``manual`` one
    evidence: str | None = None  # the words of the page that prove an answer of the model
    # Of entries whose value is a code, in the form of the value; `uris_of` has the others, too.
    uri: Any = None

    def shown(self, language: Literal["de", "en"]) -> Any:
        """The value with the labels of its entries in their place."""
        if isinstance(self.label, list):
            pairs = zip(self.value, self.label, strict=True)
            return [label[language] if label else one for one, label in pairs]
        return self.label[language] if self.label else self.value

    def dump(self) -> dict[str, Any]:
        """As JSON, without what is not there."""
        parts = {"value": self.value, "label": self.label, "origin": self.origin}
        parts |= {"detail": self.detail, "computed": self.computed and self.computed.dump()}
        parts |= {"evidence": self.evidence, "uri": self.uri}
        return {name: part for name, part in parts.items() if part is not None}

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> Self:
        computed = data.get("computed")
        return cls(
            data.get("value"),
            data.get("label"),
            data["origin"],
            data.get("detail"),
            computed and cls.load(computed),
            data.get("evidence"),
            data.get("uri"),
        )


@dataclass(frozen=True)
class _Model:
    """Where an answer is from, and what it quotes."""

    name: str | None
    quote: str | None


@dataclass(frozen=True)
class Computed:
    """All by the keys of the fields. ``notes``: what stood somewhere and was left out;
    ``words``: those that are not in the list of their field and that no user has decided about,
    each once; None: nobody has asked for them."""

    values: dict[str, Value]
    notes: dict[str, str]
    words: dict[str, list[str]] | None = None


def compute(
    definition: SetDefinition,
    extension: str | None,
    facts: Facts,
    manual: Mapping[str, Any],
    matchers: Mapping[str, Matcher],
    *,
    with_words: bool = False,
) -> Computed:
    """The values of the active fields. ``extension``: the one of the source for all its pages;
    None: the type of content that a page has chooses it. ``matchers`` as for `normalize`.
    ``with_words``: only where somebody says what they mean, since it takes its time."""
    chosen = next((one for one in definition.extensions if one.key == extension), None)
    if chosen and chosen.type_value and definition.type_field:
        said = {definition.type_field: chosen.type_value}
        facts = replace(facts, fixed=said | dict(facts.fixed))
    base = definition.fields_for(None)
    kind = [one for one in base if one.key == definition.type_field]
    values, _ = _filled(kind, facts, manual, matchers)
    fields = definition.fields_for(extension_of(definition, extension, values))
    values, notes = _filled(fields, facts, manual, matchers)
    words = None
    if with_words:
        words = {
            one.key: found
            for one in fields
            if one.vocabulary
            and matchers[one.vocabulary].vocabulary.closed  # else every word is a value
            and one.key not in manual
            and (found := _open_words(one, facts, matchers[one.vocabulary], matchers))
        }
    return Computed(settled(fields, values, manual, matchers), notes, words)


def asked(definition: SetDefinition, stage: Stage, extension: str | None) -> list[FieldDef]:
    """The fields of a question to the LLM. With the ``extension`` of the source, the first
    question has its fields, too."""
    fields = definition.fields_for(extension)
    if stage == "extension":
        fields = fields[len(definition.fields_for(None)) :]
    return [one for one in fields if "llm" in one.origins]


def wanted(
    definition: SetDefinition,
    extension: str | None,
    facts: Facts,
    manual: Mapping[str, Any],
    matchers: Mapping[str, Matcher],
    stage: Stage,
) -> bool:
    """Whether a field of this question is empty without its answer. ``extension`` as for
    `compute`."""
    if stage == "extension" and extension is not None:
        return False
    others = {name: answer for name, answer in facts.answers.items() if name != stage}
    facts = replace(facts, answers=others)
    values = compute(definition, extension, facts, manual, matchers).values
    if stage == "extension":
        extension = extension_of(definition, None, values)
    done = closed(definition, values)
    return any(one.key not in done for one in asked(definition, stage, extension))


def closed(definition: SetDefinition, values: Mapping[str, Value]) -> set[str]:
    """The fields that need no answer beside these values: those that have one, and the other
    parts of a licence or an image that is named already."""
    keys = set(values)
    every = [*definition.fields, *(field for one in definition.extensions for field in one.fields)]
    for _, members in _groups(every):
        named = [one.key for one in members if role_of(one) in _NAMES]
        if any(key in values and values[key].value is not None for key in named):
            keys |= {one.key for one in members}
    return keys


def _filled(
    fields: Sequence[FieldDef],
    facts: Facts,
    manual: Mapping[str, Any],
    matchers: Mapping[str, Matcher],
) -> tuple[dict[str, Value], dict[str, str]]:
    values: dict[str, Value] = {}
    notes: dict[str, str] = {}
    together: dict[str, _Found] = {}
    fields = [_selector_first(one) if facts.selected.get(one.key) else one for one in fields]
    for sources, members in _groups(fields):
        together |= _compute_group(sources, members, facts, matchers)
    for field in fields:
        value, note = together.get(field.key) or _compute(field, facts, matchers)
        if value is None or value.origin == "llm":
            note = as_note(filter(None, (note, _note_of_model(field, facts))))
        if field.key in manual:
            value, left = corrected(field, manual[field.key], matchers, value)
            note = left or note
        if value is not None:
            values[field.key] = value
        if note:
            notes[field.key] = note
    return values, notes


def extension_of(
    definition: SetDefinition, extension: str | None, values: Mapping[str, Value]
) -> str | None:
    """The key of the extension that a record with these values has."""
    if extension is not None:
        return extension
    kind = values.get(definition.type_field or "")
    if kind is None or kind.value is None:
        return None
    fitting = (one for one in definition.extensions if one.type_value == kind.value)
    return next((one.key for one in fitting if one.by_llm or kind.origin != "llm"), None)


def corrected(
    field: FieldDef, raw: object, matchers: Mapping[str, Matcher], computed: Value | None
) -> tuple[Value, str | None]:
    """The value of a user in place of the ``computed`` one, and what of it does not fit. None:
    the field stays empty."""
    text, role = _text_of(raw), role_of(field)
    if is_path(raw) and computed is not None and raw == computed.value:
        raw = ScreenshotPath(raw)  # a form was sent as it was
    if text and role == "license" and (license_ := read_license(text)):
        raw = _key_for(field, text, license_, matchers)
    elif text and role == "license_version":
        raw = read_version(text) or raw
    found = normalize(field, raw, matchers)
    label = _label(field, found.value, matchers)
    uri = _entry_uri(field, found.value, matchers)
    return Value(found.value, label, "manual", None, computed, uri=uri), found.note


# One field


def _selector_first(field: FieldDef) -> FieldDef:
    """The field with its selector directly before the page: a user has written it for this
    source, mostly because the page says something wrong."""
    return field.model_copy(update={"origins": _before_page(field.origins)})


def _before_page(origins: Sequence[Origin]) -> tuple[Origin, ...]:
    if "page" not in origins or "selector" not in origins[origins.index("page") :]:
        return tuple(origins)
    rest: list[Origin] = [one for one in origins if one != "selector"]
    rest.insert(rest.index("page"), "selector")
    return tuple(rest)


def _compute(field: FieldDef, facts: Facts, matchers: Mapping[str, Matcher]) -> _Found:
    """The first usable value in the order of the field's origins. Without one, the note has what
    all of them had."""
    left: list[str] = []
    for origin in field.origins:
        value, notes = _first(field, origin, _candidates(origin, field, facts, matchers), matchers)
        if value is not None:
            return value, as_note(notes)
        left += notes
        if origin == "page":
            left += _doubts(field, facts)
    return None, as_note(left)


def _first(
    field: FieldDef,
    origin: Origin,
    candidates: Iterable[_Candidate],
    matchers: Mapping[str, Matcher],
) -> tuple[Value | None, list[str]]:
    """The first usable value of these, with what was left out of it, or of all without one."""
    left = []
    for raw, detail in candidates:
        found = normalize(field, raw, matchers, imported=origin == "import")
        note = [found.note] if found.note else []
        if found.value is not None:
            label = _label(field, found.value, matchers)
            said = detail if isinstance(detail, _Model) else _Model(detail, None)
            uri = _entry_uri(field, found.value, matchers)
            return Value(found.value, label, origin, said.name, None, said.quote, uri), note
        left += note
    return None, left


def _doubts(field: FieldDef, facts: Facts) -> list[str]:
    return [one for name in field.page_sources if (one := doubt(name, facts))]


def _candidates(
    origin: Origin, field: FieldDef, facts: Facts, matchers: Mapping[str, Matcher]
) -> Iterator[_Candidate]:
    """The raw values, with the entries that a user has named in the place of found words."""
    found = _raw(origin, field, facts)
    if not field.vocabulary or origin not in _FOUND:
        return found
    if origin != "selector" and not facts.value_map.get(field.key):
        return found  # as it is without rules, so that these cost nothing there
    matcher = matchers[field.vocabulary]
    return ((_meant(field, origin, raw, facts, matcher, matchers), one) for raw, one in found)


def _raw(origin: Origin, field: FieldDef, facts: Facts) -> Iterator[_Candidate]:
    if origin == "import":
        cells = facts.imported.get(field.key, {})
        if field.multiple and cells:
            yield "\n".join(cells.values()), ", ".join(cells)
        else:
            yield from ((cell, column) for column, cell in cells.items())
    elif origin == "fixed":
        yield facts.fixed.get(field.key), None
    elif origin == "selector":
        yield facts.selected.get(field.key), None
    elif origin == "page":
        yield from filter(None, (read(name, facts) for name in field.page_sources))
    elif role_of(field) not in LICENSE_PARTS and (answer := _answer(field, facts)):
        yield answer  # the parts of a licence are read together in `_said_by_model`


# Words of people or of the page. An answer of a model already has the entries of the list.
_FOUND: Final[tuple[Origin, ...]] = ("import", "selector", "page")
_MOST_WORDS: Final = 50  # of a field of one page that are listed
_LONGEST_WORD: Final = 200  # characters; more is a text, and no word for an entry


def _single(
    field: FieldDef, origin: Origin, raw: Any, facts: Facts, matchers: Mapping[str, Matcher]
) -> list[Any]:
    """The single values in the raw one. A place on the page often has all in one text, as a
    column of a file does: "Mathematik, Physik". A word that a user has decided about stays
    whole."""
    if origin != "selector" or not field.multiple:
        return parts_of(field, raw, matchers, imported=origin == "import")
    known = facts.value_map.get(field.key, {})
    found: list[Any] = []
    for one in raw if isinstance(raw, list) else [raw]:
        if isinstance(one, str) and fold(one) not in known:
            found += parts_of(field, one, matchers, imported=True)
        elif one is not None:
            found.append(one)
    return found


def _meant(
    field: FieldDef,
    origin: Origin,
    raw: Any,
    facts: Facts,
    matcher: Matcher,
    matchers: Mapping[str, Matcher],
) -> Any:
    """The raw value with the entries that a user has named; without them, as it was."""
    known = facts.value_map.get(field.key, {})
    parts, found = _single(field, origin, raw, facts, matchers), []
    for part in parts:
        word = _decided(part, known, matcher)
        if word is None:
            found.append(part)
        elif known[word] is not None:
            found.append(known[word])
    return raw if found == parts and origin != "selector" else found


def _decided(part: Any, known: Mapping[str, str | None], matcher: Matcher) -> str | None:
    """The folded word for this value about which a user has decided. An entry that has left the
    list decides nothing any more."""
    if not isinstance(part, str | int | float) or isinstance(part, bool):
        return None
    for name in map(fold, words_of(part)):
        if name in known and ((entry := known[name]) is None or matcher.match(entry)):
            return name
    return None


def _open_words(
    field: FieldDef, facts: Facts, matcher: Matcher, matchers: Mapping[str, Matcher]
) -> list[str]:
    """The words that are not in the list, from where the value would come from: what a later
    origin says does not matter once an earlier one has a value."""
    known = facts.value_map.get(field.key, {})
    found: dict[str, str] = {}
    origins = _selector_first(field).origins if facts.selected.get(field.key) else field.origins
    for origin in origins:
        if origin == "fixed" and facts.fixed.get(field.key) is not None:
            break
        if origin not in _FOUND:
            continue
        for raw, _ in _raw(origin, field, facts):
            has_value = False
            for part in _single(field, origin, raw, facts, matchers):
                if not isinstance(part, str | int | float) or isinstance(part, bool):
                    continue
                if (word := _decided(part, known, matcher)) is not None:
                    has_value = has_value or known[word] is not None
                    continue
                text = " ".join(words_of(part)[0].split())
                is_license = role_of(field) == "license" and read_license(text) is not None
                if is_license or entry_for(matcher, part) is not None:
                    has_value = True
                    continue
                if text and len(text) <= _LONGEST_WORD:
                    found.setdefault(fold(text), text)
            if has_value:
                return list(found.values())[:_MOST_WORDS]
    return list(found.values())[:_MOST_WORDS]


def _answer(field: FieldDef, facts: Facts) -> tuple[Any, _Model] | None:
    """The value of the LLM, if it has the quote that the field needs."""
    for answers in facts.answers.values():
        said = answers.get(field.key, {})
        if said.get("value") is not None and (said.get("quote") or not field.needs_quote):
            return said["value"], _Model(said.get("model"), said.get("quote"))
    return None


def _note_of_model(field: FieldDef, facts: Facts) -> str | None:
    if "llm" not in field.origins:
        return None
    notes = (answers.get(field.key, {}).get("note") for answers in facts.answers.values())
    return next(filter(None, notes), None)


# Fields that belong together: the parts of a licence, an image and where it comes from. Parts of
# two licences would make a third one that nobody has named, so all come from the same origin.

LICENSE_PARTS: Final[tuple[PageSource, ...]] = ("license", "license_version", "custom_license")
IMAGE_PARTS: Final[tuple[PageSource, ...]] = ("image", "image_origin")
_NAMES: Final = ("license", "custom_license", "image")  # the others name nothing alone


def role_of(field: FieldDef) -> PageSource | None:
    """What the field is within its group; its first page source says it."""
    first = field.page_sources[0] if field.page_sources else None
    return first if first in LICENSE_PARTS + IMAGE_PARTS else None


def _by_role(members: Sequence[FieldDef]) -> dict[PageSource | None, FieldDef]:
    """The first one of each kind: a set may have two fields for the same."""
    return {role_of(one): one for one in reversed(members)}


def _groups(
    fields: Iterable[FieldDef],
) -> Iterator[tuple[tuple[PageSource, ...], list[FieldDef]]]:
    fields = [one for one in fields if role_of(one)]
    for sources in (LICENSE_PARTS, IMAGE_PARTS):
        members = [one for one in fields if role_of(one) in sources]
        if members:
            yield sources, members


def _compute_group(
    sources: tuple[PageSource, ...],
    members: Sequence[FieldDef],
    facts: Facts,
    matchers: Mapping[str, Matcher],
) -> dict[str, _Found]:
    """The values of all members from the first origin that names a licence or an image. What the
    others say about a licence is in the notes of the members that stay empty."""
    # A version or an origin alone names nothing, unless the set has no field for more.
    names = [one for one in members if role_of(one) not in ("license_version", "image_origin")]
    if not any(role_of(one) == sources[0] for one in members):
        names = list(members)
    names.sort(key=lambda one: sources.index(role_of(one) or sources[0]))
    chosen: dict[str, tuple[Value | None, list[str]]] | None = None
    left: dict[str, list[str]] = {one.key: [] for one in members}
    order: tuple[Origin, ...] = tuple(
        dict.fromkeys(origin for one in names for origin in one.origins)
    )
    if any(facts.selected.get(one.key) for one in names):
        order = _before_page(order)
    is_of_page = False
    for origin in order:
        here = [one for one in members if origin in one.origins]
        said = _said(origin, sources, here, facts, matchers)
        found = {
            one.key: _first(one, origin, _in_group(origin, one, said, facts, matchers), matchers)
            for one in here
        }
        is_named = any(found[one.key][0] for one in names if one in here)
        if chosen is None and (is_named or "license" in said or "custom_license" in said):
            chosen, is_of_page = found, origin == "page"
            if said.get("port"):
                keys = [one.key for one in here if role_of(one) == "license_version"]
                for key in keys:
                    found[key][1].append(said["port"][0])
        for one in here:
            value, notes = found[one.key]
            left[one.key] += notes
            if value is not None and found is not chosen and sources is LICENSE_PARTS:
                left[one.key].append(_in_words(value))
            if origin == "page":
                left[one.key] += _doubts(one, facts)
    result: dict[str, _Found] = {}
    chosen = chosen or {}
    if is_of_page:
        # A selector for the version or the origin alone corrects that of the page.
        for one in members:
            if one not in names and "selector" in one.origins:
                found_there = _in_group("selector", one, {}, facts, matchers)
                value, notes = _first(one, "selector", found_there, matchers)
                if value is not None:
                    chosen[one.key] = value, notes
    taken = [value.value for value, _ in chosen.values() if value]  # nobody misses these
    for one in members:
        value, notes = chosen.get(one.key, (None, []))
        if value is None:
            notes = [note for note in left[one.key] if note not in taken]
        result[one.key] = value, as_note(notes)
    return result


def _said(
    origin: Origin,
    sources: tuple[PageSource, ...],
    members: Sequence[FieldDef],
    facts: Facts,
    matchers: Mapping[str, Matcher],
) -> dict[str, _Candidate]:
    """What an origin says about a licence or an image as a whole, by the page sources. One text
    may name a licence with its version, or another licence. ``port``: its name, if it was made
    for one country."""
    if origin == "page":
        found: dict[str, _Candidate] = {}
        for name in sources:
            if one := read(name, facts):
                found[name] = one
        if text := port(facts):
            found["port"] = text, None
        return found
    if origin == "llm" and sources is LICENSE_PARTS:
        return _said_by_model(members, facts, matchers)
    if sources is IMAGE_PARTS:
        by_role = _by_role(members)
        image, place = by_role.get("image"), by_role.get("image_origin")
        if (
            not image
            or not _first(image, origin, _candidates(origin, image, facts, matchers), matchers)[0]
        ):
            return {}
        # Most lists of origins know only that of the page.
        fits = place is not None and normalize(place, origin, matchers).value is not None
        return {"image_origin": (origin, None)} if fits else {}
    other: dict[str, _Candidate] = {}
    for field in members:
        if role_of(field) != "license":
            continue
        for raw, detail in _candidates(origin, field, facts, matchers):
            text = _text_of(raw)
            license_ = read_license(text) if text else None
            if text and license_:
                found = {"license": (_key_for(field, text, license_, matchers), detail)}
                if license_.version:
                    found["license_version"] = license_.version, detail
                if license_.is_port:
                    found["port"] = text, None
                return found
            if normalize(field, raw, matchers, imported=origin == "import").value is not None:
                return {"license": (raw, detail)}
            if text and is_statement(text):
                other = other or {"custom_license": (text, detail)}
    return other


def _said_by_model(
    members: Sequence[FieldDef], facts: Facts, matchers: Mapping[str, Matcher]
) -> dict[str, _Candidate]:
    """The licence as the quotes of the page name it, whatever the LLM makes of them."""
    fields = _by_role(members) | _by_role([one for one in members if _answer(one, facts)])
    quotes = {
        role: (answer[1].quote or "", answer[1])
        for role, one in fields.items()
        if (answer := _answer(one, facts))
    }
    said: dict[str, _Candidate] = {}
    license_ = None
    if "license" in quotes:
        field, (text, model) = fields["license"], quotes["license"]
        license_ = license_in(text)
        if license_:
            said["license"] = _key_for(field, text, license_, matchers), model
            if license_.version:
                said["license_version"] = license_.version, model
            if license_.is_port:
                said["port"] = text, None
        elif field.vocabulary and (own := _own_license(field, text, facts, matchers)):
            said["license"] = own, model
    if "license_version" in quotes and "license_version" not in said:
        text, model = quotes["license_version"]
        other = license_in(text)
        is_same = other and license_ and other.key == license_.key
        if other and other.version and (is_same or "license" not in fields):
            said["license_version"] = other.version, model
    if "custom_license" in quotes and "license" not in said:
        text, model = quotes["custom_license"]
        if is_statement(text):
            said["custom_license"] = text, model
    return said


def _own_license(
    field: FieldDef, quote: str, facts: Facts, matchers: Mapping[str, Matcher]
) -> str | None:
    """A licence of a list that a user has made: the quote, or what of the answer is in it."""
    matcher = matchers[field.vocabulary or ""]
    if matcher.match(quote):
        return quote
    answer = _answer(field, facts)
    text = _text_of(answer[0]) if answer else None
    is_there = text and matcher.match(text) and place_of(fold(text), fold(quote))
    return text if is_there else None


def _in_group(
    origin: Origin,
    field: FieldDef,
    said: Mapping[str, _Candidate],
    facts: Facts,
    matchers: Mapping[str, Matcher],
) -> Iterator[_Candidate]:
    """The candidates of a member: its own ones, then what was said as a whole."""
    role = role_of(field) or ""
    if origin != "page" and role == "license" and role in said:
        yield said[role]
        return
    if origin == "page" and role == "license" and (declared := declared_license(facts)):
        found = read("license", facts)
        license_, texts = declared
        yield _as_field_has_it(field, texts, license_, matchers), found[1] if found else None
        return
    for raw, detail in _candidates(origin, field, facts, matchers):
        text = _text_of(raw) if role == "license_version" else None
        yield (read_version(text) or raw if text else raw), detail
    if origin != "page" and role in said:
        yield said[role]


def settled(
    fields: Sequence[FieldDef],
    values: Mapping[str, Value],
    manual: Collection[str],
    matchers: Mapping[str, Matcher],
) -> dict[str, Value]:
    """The values after the users have set those with the keys in ``manual``: what is left of
    another licence or image is hidden behind an empty value, which goes with the correction."""
    result = {}
    for key, value in values.items():
        shown = value.computed if value.origin == "manual" and key not in manual else value
        if shown is not None:
            result[key] = shown
    for sources, members in _groups(fields):
        by_hand = {
            role_of(one): result[one.key].value
            for one in reversed(members)  # so that the first one wins
            if one.key in manual and one.key in result
        }
        if sources is IMAGE_PARTS:
            hidden = {"image_origin"} if "image" in by_hand else set()
        elif by_hand.get("license") is not None or by_hand.get("custom_license") is not None:
            hidden = set(LICENSE_PARTS)
        else:
            hidden = {"license_version"} if "license" in by_hand else set()
        for one in members:
            if one.key in manual or role_of(one) not in hidden:
                continue
            new = "manual" if by_hand.get("image") is not None else None
            value, _ = corrected(one, new, matchers, result.get(one.key))
            if value.value is not None or value.computed is not None:
                result[one.key] = value
    return result


def version_in(field: FieldDef, raw: object) -> str | None:
    """The version in what a user enters for the licence itself."""
    text = _text_of(raw) if role_of(field) == "license" else None
    found = read_license(text) if text else None
    return found.version if found else None


def _key_for(field: FieldDef, text: str, license_: License, matchers: Mapping[str, Matcher]) -> str:
    return _as_field_has_it(field, [text], license_, matchers)


def _as_field_has_it(
    field: FieldDef, texts: Sequence[str], license_: License, matchers: Mapping[str, Matcher]
) -> str:
    """The licence as the field has it: a list of a user may have a whole text, the address, or
    the name with or without the version. A field for texts has the name as people write it."""
    if field.type == "url":
        addresses = (one for one in texts if is_address(one))
        return next(addresses, None) or license_.address or license_.key
    plain = replace(license_, version=None).name
    if not field.vocabulary:
        return plain if license_.is_port else license_.name  # the version is of that country
    matcher = matchers[field.vocabulary]
    names = [*texts, license_.name, license_.address, plain]
    return next((one for one in names if one and matcher.match(one)), license_.key)


def _text_of(raw: object) -> str | None:
    if isinstance(raw, list | tuple) and len(raw) == 1:
        raw = raw[0]
    is_text = isinstance(raw, str | int | float) and not isinstance(raw, bool)
    return str(raw).strip() if is_text else None


def _in_words(value: Value) -> str:
    shown = value.shown("de")
    return ", ".join(map(str, shown)) if isinstance(shown, list) else str(shown)


def _label(field: FieldDef, value: Any, matchers: Mapping[str, Matcher]) -> Any:
    if not field.vocabulary or value is None:
        return None
    matcher = matchers[field.vocabulary]

    def one(text: str) -> dict[str, str] | None:
        entry = matcher.match(text)
        if entry is None:
            return None
        return {"de": entry.label.get("de"), "en": entry.label.get("en")}

    return [one(text) for text in value] if isinstance(value, list) else one(value)


def _entry_uri(field: FieldDef, value: Any, matchers: Mapping[str, Matcher]) -> Any:
    """`Value.uri`; None if there is none in it."""

    def one(part: Any) -> Any:
        if isinstance(part, dict):
            inner = {sub.key: _entry_uri(sub, part.get(sub.key), matchers) for sub in field.fields}
            return {key: uri for key, uri in inner.items() if uri is not None} or None
        entry = matchers[field.vocabulary].match(str(part)) if field.vocabulary else None
        return entry.uri or None if entry else None

    return _in_form_of(value, one)


def _in_form_of(value: Any, one: Callable[[Any], Any]) -> Any:
    """What ``one`` says of the value, or of each in a list; None if that is nothing at all."""
    if not isinstance(value, list):
        return None if value is None else one(value)
    found = [one(part) for part in value]
    return found if any(part is not None for part in found) else None


def uris_of(
    fields: Iterable[FieldDef], values: Mapping[str, Value], notes: Mapping[str, str]
) -> dict[str, Any]:
    """The URIs of what the values stand for, by the keys of the fields. Each has the form of its
    value, with None in a list for one without. Nothing is guessed: a code has only the URI that
    its list says, and a licence that of its version."""
    fields = [one for one in fields if one.key in values]
    found = {one.key: _known_uri(one, values[one.key].value, values[one.key].uri) for one in fields}
    roles = {role_of(one): one.key for one in reversed(fields)}
    for one in fields:
        if role_of(one) == "license" and one.type != "url" and found[one.key] is None:
            version = roles.get("license_version", "")
            text = _text_of(values[one.key].value)
            said = _text_of(values[version].value) if version else None
            uri = _license_uri(text or "", said, notes.get(version, ""))
            found[one.key] = [uri] if uri and isinstance(values[one.key].value, list) else uri
    return {key: uri for key, uri in found.items() if uri}


def _known_uri(field: FieldDef, value: Any, stored: Any) -> Any:
    def one(part: Any, known: Any) -> Any:
        if isinstance(part, dict):
            known = known or {}
            inner = {
                sub.key: _known_uri(sub, part.get(sub.key), known.get(sub.key))
                for sub in field.fields
            }
            return {key: uri for key, uri in inner.items() if uri} or None
        return known or (part if field.vocabulary and is_uri(part) else None)

    if not isinstance(value, list):
        return None if value is None else one(value, stored)
    pairs = zip(value, stored or [None] * len(value), strict=True)
    found = [one(part, known) for part, known in pairs]
    return found if any(found) else None


def _license_uri(text: str, version: str | None, note: str) -> str | None:
    """``note``: that at the version, which has the name of a licence for one country."""
    here = read_license(text)
    for said in note.split(" | "):
        other = license_in(said)
        if here and other and other.is_port and (other.key, other.version) == (here.key, version):
            return said if is_uri(said) else None  # another one than that for all countries
    return license_address(text, version)

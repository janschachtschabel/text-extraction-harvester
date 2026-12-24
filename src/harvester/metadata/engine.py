"""From the facts about a page to the values of its record. Pure: the same facts, definition and
vocabularies always give the same values."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, Self

from harvester.metadata.definition import FieldDef, Origin, SetDefinition
from harvester.metadata.page_values import Facts, doubt, read
from harvester.metadata.values import normalize
from harvester.metadata.vocabulary import Matcher

type ValueOrigin = Origin | Literal["manual"]


@dataclass(frozen=True)
class Value:
    """A value of a record. A ``manual`` one may be None: the user wants the field empty, or the
    field has changed and the value does not fit any more, which a note says then."""

    value: Any  # as JSON has it; a list if the field takes several
    label: Any  # of an entry of a vocabulary: {"de": ..., "en": ...}, or a list with them
    origin: ValueOrigin
    detail: str | None  # the column of the file, or the place in the page
    computed: "Value | None" = None  # what stands here again without the ``manual`` one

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
        )


@dataclass(frozen=True)
class Computed:
    """Both by the keys of the fields. ``notes``: what stood somewhere and was left out."""

    values: dict[str, Value]
    notes: dict[str, str]


def compute(
    definition: SetDefinition,
    extension: str | None,
    facts: Facts,
    manual: Mapping[str, Any],
    matchers: Mapping[str, Matcher],
) -> Computed:
    """The values of the active fields. ``extension``: the one of the source for all its pages;
    None: the type of content that a page has chooses it. ``matchers`` as for `normalize`."""
    chosen = next((one for one in definition.extensions if one.key == extension), None)
    if chosen and chosen.type_value and definition.type_field:
        said = {definition.type_field: chosen.type_value}
        facts = replace(facts, fixed=said | dict(facts.fixed))
    values: dict[str, Value] = {}
    notes: dict[str, str] = {}

    def fill(fields: list[FieldDef]) -> None:
        for field in fields:
            value, note = _compute(field, facts, matchers)
            if field.key in manual:
                value, left = corrected(field, manual[field.key], matchers, value)
                note = left or note
            if value is not None:
                values[field.key] = value
            if note:
                notes[field.key] = note

    base = definition.fields_for(None)
    fill(base)
    fill(definition.fields_for(extension_of(definition, extension, values))[len(base) :])
    return Computed(values, notes)


def extension_of(
    definition: SetDefinition, extension: str | None, values: Mapping[str, Value]
) -> str | None:
    """The key of the extension that a record with these values has."""
    if extension is not None:
        return extension
    kind = values.get(definition.type_field or "")
    if kind is None or kind.value is None:
        return None
    return next((one.key for one in definition.extensions if one.type_value == kind.value), None)


def corrected(
    field: FieldDef, raw: object, matchers: Mapping[str, Matcher], computed: Value | None
) -> tuple[Value, str | None]:
    """The value of a user in place of the ``computed`` one, and what of it does not fit. None:
    the field stays empty."""
    found = normalize(field, raw, matchers)
    label = _label(field, found.value, matchers)
    return Value(found.value, label, "manual", None, computed), found.note


def _compute(
    field: FieldDef, facts: Facts, matchers: Mapping[str, Matcher]
) -> tuple[Value | None, str | None]:
    """The first usable value in the order of the field's origins. Without one, the note has what
    all of them had."""
    left: dict[str, None] = {}  # in order, each once
    for origin in field.origins:
        for raw, detail in _candidates(origin, field, facts):
            found = normalize(field, raw, matchers, imported=origin == "import")
            if found.value is not None:
                label = _label(field, found.value, matchers)
                return Value(found.value, label, origin, detail), found.note
            if found.note:
                left[found.note] = None
        if origin == "page":
            left |= dict.fromkeys(filter(None, (doubt(name, facts) for name in field.page_sources)))
    return None, " | ".join(left) or None


def _candidates(origin: Origin, field: FieldDef, facts: Facts) -> Iterator[tuple[Any, str | None]]:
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
    # `llm` has nothing here: its values need a call.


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

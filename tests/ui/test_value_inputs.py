"""The inputs for the values of fields: every value comes back from its form as it was."""

import re
from html import unescape
from typing import Any

import pytest

from harvester.metadata.definition import FieldDef, Label
from harvester.metadata.values import normalize
from harvester.metadata.vocabulary import Entry, Matcher, Vocabulary
from harvester.ui.forms import Form
from harvester.ui.value_inputs import ValueInput, checked, input_for, raw_of


def _list(key: str, count: int, *, closed: bool = True) -> Vocabulary:
    entries = tuple(Entry(value=f"{key}/{n}", label=Label(de=f"Wort {n}")) for n in range(count))
    return Vocabulary(key=key, name=Label(de=key), closed=closed, entries=entries)


LISTS = {
    one.key: one for one in (_list("short", 3), _list("long", 40), _list("open", 3, closed=False))
}
MATCHERS = {key: Matcher(one) for key, one in LISTS.items()}


def _field(type_: Any, **more: Any) -> FieldDef:
    return FieldDef(key="x", label=Label(de="Feld"), type=type_, **more)


def _sent(one: ValueInput) -> list[tuple[str, str]]:
    """What a browser sends for the input when nobody touches it."""
    if one.kind == "object":
        inner = [pair for parts in one.items for part in parts for pair in _sent(part)]
        return [(f"{one.name}/n", str(len(one.items))), *inner]
    if one.kind == "boxes":
        return [(one.name, choice.value) for choice in one.choices if choice.chosen]
    if one.kind in ("menu", "words"):
        return [(one.name, value) for value in one.menus]
    return [(one.name, one.value)]


PARTS = (
    FieldDef(key="name", label=Label(de="Name"), type="text"),
    FieldDef(
        key="kinds", label=Label(de="Art"), type="vocabulary", vocabulary="long", multiple=True
    ),
)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (_field("text"), "Physik | Optik"),
        (_field("text", multiple=True), ["Physik | Optik", "Mechanik"]),
        (_field("long_text"), "Eine Zeile\nund noch eine"),
        (_field("number"), 1.234),
        (_field("number"), 1e-05),
        (_field("number"), -1.5e-09),
        (_field("number"), 0.1 + 0.2),
        (_field("number"), 1e300),
        (_field("number"), 10**16),
        (_field("number", multiple=True), [1e-05, 2]),
        (_field("integer"), 12),
        (_field("boolean"), False),
        (_field("date"), "2026-12-24"),
        (_field("datetime"), "2026-12-24T10:00:00+01:00"),
        (_field("time"), "10:30:15"),
        (_field("url"), "https://a.example/x?y=1"),
        (_field("vocabulary", vocabulary="short"), "short/1"),
        (_field("vocabulary", vocabulary="short", multiple=True), ["short/0", "short/2"]),
        (_field("vocabulary", vocabulary="long", multiple=True), ["long/7", "long/30"]),
        (_field("vocabulary", vocabulary="open"), "Etwas anderes"),
        (_field("object", fields=PARTS), {"name": "Ada", "kinds": ["long/1"]}),
        (_field("object", fields=PARTS, multiple=True), [{"name": "Ada"}, {"kinds": ["long/2"]}]),
    ],
)
def test_a_value_comes_back_as_it_was(field: FieldDef, value: Any) -> None:
    form = Form.of(_sent(input_for(field, "v", value, LISTS, "de")))
    assert normalize(field, raw_of(field, form, "v"), MATCHERS).value == value

    nothing = Form.of(_sent(input_for(field, "v", None, LISTS, "de")))
    assert raw_of(field, nothing, "v") is None


def test_what_does_not_fit_is_said_in_words() -> None:
    subject = _field("vocabulary", vocabulary="short", multiple=True)
    assert checked("de", subject, ["wort 1"], MATCHERS) == (["short/1"], None)
    value, text = checked("de", subject, ["Wort 1", "Mathe LK"], MATCHERS)
    assert value is None
    assert text == "„Mathe LK“ steht nicht in der Liste."
    for field, raw in (
        (_field("date"), "morgen"),
        (_field("number"), "viel"),
        (_field("url"), "x"),
        (_field("text", max_length=2), "abc"),
        (_field("text", pattern="[0-9]+"), "abc"),
        (_field("object", fields=PARTS), {"name": "Ada", "kinds": ["Unsinn"]}),
    ):
        _, text = checked("de", field, raw, MATCHERS)
        assert text
        assert not re.search(r"value_problem|\{", unescape(text))

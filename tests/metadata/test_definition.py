"""What a set may look like."""

from typing import Any

import pytest

from harvester.metadata.definition import (
    MAX_ALL_FIELDS,
    MAX_FIELDS,
    MAX_INSTRUCTION,
    ORIGINS,
    Extension,
    FieldDef,
    Label,
    SetDefinition,
    make_key,
    parse_definition,
)
from harvester.metadata.errors import DefinitionError

LABEL = {"de": "Feld", "en": "Field"}


def field(key: str = "a", **values: Any) -> dict[str, Any]:
    return {"key": key, "label": LABEL, "type": "text"} | values


def problems(definition: object) -> set[tuple[str, str]]:
    with pytest.raises(DefinitionError) as caught:
        parse_definition(definition)
    return {(one.path, one.code) for one in caught.value.problems}


def in_field(**values: Any) -> set[tuple[str, str]]:
    return problems({"fields": [field(**values)]})


def nested(levels: int) -> dict[str, Any]:
    one = field("deepest")
    for _ in range(levels):
        one = field("o", type="object", fields=[one])
    return one


def test_a_field_needs_only_a_key_a_label_and_a_type() -> None:
    (one,) = parse_definition({"fields": [field()]}).fields
    assert one.active
    assert not one.multiple
    assert not one.required
    assert one.origins == ORIGINS == ("import", "fixed", "page", "selector", "llm")


def test_what_is_dumped_reads_the_same_and_has_no_defaults() -> None:
    data = {
        "groups": [{"id": "g", "label": LABEL}],
        "fields": [field(group="g", origins=["llm"], pattern="[a-z]+")],
    }
    definition = parse_definition(data)
    assert definition.dump() == data
    assert parse_definition(definition.dump()) == definition


@pytest.mark.parametrize(
    ("values", "path", "code"),
    [
        ({"type": "picture"}, "type", "invalid"),
        ({"type": "vocabulary"}, "vocabulary", "missing"),
        ({"vocabulary": "x"}, "vocabulary", "not_for_type"),
        ({"type": "object"}, "fields", "missing"),
        ({"fields": [field()]}, "fields", "not_for_type"),
        ({"type": "number", "pattern": "a"}, "pattern", "not_for_type"),
        ({"type": "date", "max_length": 5}, "max_length", "not_for_type"),
        ({"max_length": 0}, "max_length", "invalid"),
        ({"label": {}}, "label", "missing"),
        ({"label": {"de": " "}}, "label", "missing"),
        ({"group": "g"}, "group", "unknown"),
        ({"key": "a b"}, "key", "invalid"),
        ({"key": ""}, "key", "invalid"),
        ({"origins": ["page", "page"]}, "origins", "twice"),
        ({"origins": ["manual"]}, "origins.0", "invalid"),
        ({"page_sources": ["weather"]}, "page_sources.0", "invalid"),
        ({"instruction": {"de": "x" * (MAX_INSTRUCTION + 1)}}, "instruction.de", "too_long"),
        ({"colour": "red"}, "colour", "unknown"),
        ({"pattern": "("}, "pattern", "invalid"),
        ({"pattern": r"(a)\1"}, "pattern", "invalid"),  # RE2 has no such thing
        ({"pattern": "(?=a)a"}, "pattern", "invalid"),
        ({"pattern": "(?x)(a+) +b"}, "pattern", "invalid"),
        ({"pattern": r"\p{L}{1000}"}, "pattern", "invalid"),  # too large
        ({"pattern": "\ud800"}, "pattern", "invalid"),
    ],
)
def test_a_field_that_does_not_fit_is_named(values: dict[str, Any], path: str, code: str) -> None:
    assert in_field(**values) == {(f"fields.0.{path}", code)}


@pytest.mark.parametrize(
    "pattern", [r"\d{4}(-\d{2})?", "(a+)+b", r"(\p{L}+ ?)+", r"[\p{L} -]{1,40}"]
)
def test_what_re2_can_do_is_allowed(pattern: str) -> None:
    parse_definition({"fields": [field(pattern=pattern)]})


def test_a_missing_key_is_named() -> None:
    assert problems({"fields": [{"label": LABEL, "type": "text"}]}) == {("fields.0.key", "missing")}


def test_keys_are_there_once() -> None:
    assert problems({"fields": [field(), field()]}) == {("fields.1.key", "twice")}
    inner = [field("x"), field("x")]
    assert in_field(type="object", fields=inner) == {("fields.0.fields.1.key", "twice")}
    twice = {"id": "g", "label": LABEL}
    assert problems({"groups": [twice, twice]}) == {("groups.1.id", "twice")}


def test_sub_fields_go_two_levels_deep() -> None:
    parse_definition({"fields": [nested(2)]})
    parse_definition({"extensions": [extension(fields=[nested(2)])]})
    assert {code for _, code in problems({"fields": [nested(3)]})} == {"too_deep"}
    deep = {"extensions": [extension(fields=[nested(3)])]}
    assert {code for _, code in problems(deep)} == {"too_deep"}
    assert problems({"fields": [nested(5000)]})  # neither a crash nor accepted


def test_a_definition_that_holds_itself_is_refused() -> None:
    loop = field("o", type="object")
    loop["fields"] = [loop]
    assert {code for _, code in problems({"fields": [loop]})} == {"too_deep"}


def extension(key: str = "e", **values: Any) -> dict[str, Any]:
    return {"key": key, "label": LABEL, "by_llm": False} | values


def test_an_extension_adds_its_active_fields() -> None:
    definition = parse_definition(
        {
            "fields": [field("a"), field("off", active=False)],
            "extensions": [extension(fields=[field("b"), field("c", active=False)])],
        }
    )
    assert [one.key for one in definition.fields_for(None)] == ["a"]
    assert [one.key for one in definition.fields_for("e")] == ["a", "b"]
    assert [one.key for one in definition.fields_for("gone")] == ["a"]


def test_an_extension_has_no_field_of_the_set() -> None:
    data = {"fields": [field()], "extensions": [extension(fields=[field()])]}
    assert problems(data) == {("extensions.0.fields.0.key", "twice")}


def test_two_extensions_may_have_the_same_field() -> None:
    both = [extension("e", fields=[field()]), extension("f", fields=[field()])]
    parse_definition({"extensions": both})


def test_the_bound_is_what_one_record_can_have() -> None:
    fields = [field(f"f{number}") for number in range(MAX_FIELDS)]
    parse_definition({"fields": fields})
    assert problems({"fields": [*fields, field("more")]}) == {("fields", "too_many")}
    data = {"fields": fields, "extensions": [extension(fields=[field("more")])]}
    assert problems(data) == {("extensions.0.fields", "too_many")}


def test_a_set_has_a_bound_for_all_fields_together() -> None:
    """With the sub-fields, which no other bound counts."""

    def definition(last: int) -> dict[str, Any]:
        parts = [field(f"p{number}") for number in range(49)]
        objects = [field(f"o{one}", type="object", fields=parts) for one in range(20)]
        return {
            "extensions": [extension(fields=objects[:19]), extension("f", fields=objects[19:])],
            "fields": [field(f"f{number}") for number in range(last)],
        }

    assert len(list(parse_definition(definition(0)).walk())) == MAX_ALL_FIELDS
    assert problems(definition(1)) == {("fields", "too_many")}


def test_the_type_field_is_a_vocabulary_with_one_value() -> None:
    more = {"extensions": [extension(type_value="x")]}
    assert problems(more) == {("type_field", "missing")}
    assert problems(more | {"type_field": "a"}) == {("type_field", "unknown")}
    assert problems(more | {"type_field": "a", "fields": [field()]}) == {("type_field", "invalid")}
    several = field(type="vocabulary", vocabulary="v", multiple=True)
    assert problems({"type_field": "a", "fields": [several]}) == {("type_field", "invalid")}
    parse_definition(more | {"type_field": "a", "fields": [several | {"multiple": False}]})


def test_a_type_value_belongs_to_one_extension() -> None:
    data = {
        "type_field": "a",
        "fields": [field(type="vocabulary", vocabulary="v")],
        "extensions": [extension("e", type_value="x"), extension("f", type_value="x")],
    }
    assert problems(data) == {("extensions.1.type_value", "twice")}


def test_the_llm_can_only_choose_an_extension_with_a_type_value() -> None:
    assert problems({"extensions": [extension(by_llm=True)]}) == {
        ("extensions.0.type_value", "missing")
    }


def test_a_definition_that_was_put_together_is_checked_too() -> None:
    one = FieldDef(key="a", label=Label(de="A"), type="text")
    unchecked = SetDefinition().model_copy(update={"fields": (one, one)})
    assert problems(unchecked) == {("fields.1.key", "twice")}
    more = Extension(key="e", label=Label(de="E"), by_llm=False)
    assert parse_definition(SetDefinition(extensions=(more,))).extensions == (more,)


def test_no_error_repeats_what_was_entered() -> None:
    with pytest.raises(DefinitionError) as caught:
        parse_definition({"fields": [field(type="secret-value")]})
    assert "secret-value" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_a_label_falls_back_to_the_other_language() -> None:
    assert Label(de="Fach").get("en") == "Fach"
    assert Label(de="Fach", en="Subject").get("en") == "Subject"
    assert Label(en="Subject").get("de") == "Subject"


@pytest.mark.parametrize(
    ("name", "taken", "key"),
    [
        ("Zielgruppe (Alter)", [], "zielgruppe_alter"),
        ("Größe", [], "groesse"),
        ("Fach", ["fach", "fach_2"], "fach_3"),
        ("Предмет", [], "x"),
    ],
)
def test_a_key_is_made_from_a_name(name: str, taken: list[str], key: str) -> None:
    assert make_key(name, taken) == key

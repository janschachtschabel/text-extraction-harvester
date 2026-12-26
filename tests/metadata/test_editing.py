"""Changes of one place in a definition."""

from typing import Any

import pytest

from harvester.metadata.definition import FieldDef, Label, SetDefinition, parse_definition
from harvester.metadata.editing import (
    BASE,
    PlaceGoneError,
    add_field,
    add_group,
    copy_field,
    field_at,
    fields_in,
    groups_in,
    move_field,
    move_group,
    path_of,
    place_field,
    remove_extension,
    remove_field,
    remove_group,
    rename_group,
    replace_field,
    switch_field,
    taken_keys,
)


def text(key: str, **more: Any) -> dict[str, Any]:
    return {"key": key, "label": {"de": key}, "type": "text"} | more


SET = parse_definition(
    {
        "groups": [{"id": "g", "label": {"de": "G"}}],
        "fields": [
            text("a"),
            text("kind", type="vocabulary", vocabulary="kinds", group="g"),
            text("b"),
            text("place", type="object", fields=[text("street"), text("town")]),
        ],
        "extensions": [
            {"key": "event", "label": {"de": "E"}, "type_value": "1", "fields": [text("start")]}
        ],
        "type_field": "kind",
    }
)


def keys(definition: SetDefinition, *parent: str) -> list[str]:
    return [one.key for one in fields_in(definition, parent)]


def test_places() -> None:
    assert keys(SET, BASE, "place") == ["street", "town"]
    assert field_at(SET, ("event", "start")).key == "start"
    assert path_of(SET, (BASE, "place", "town")) == "fields.3.fields.1"
    assert path_of(SET, ("event", "start")) == "extensions.0.fields.0"
    assert taken_keys(SET, (BASE,)) == {"a", "kind", "b", "place", "start"}
    assert taken_keys(SET, ("event",)) == {"a", "kind", "b", "place", "start"}
    assert taken_keys(SET, (BASE, "place")) == {"street", "town"}


@pytest.mark.parametrize("place", [(BASE, "x"), ("x", "start"), (BASE, "a", "x")])
def test_a_place_that_is_gone(place: tuple[str, ...]) -> None:
    for call in (
        lambda: field_at(SET, place),
        lambda: move_field(SET, place, 1),
        lambda: remove_field(SET, place),
        lambda: switch_field(SET, place, False),
    ):
        with pytest.raises(PlaceGoneError):
            call()


def test_a_field_moves_within_its_group() -> None:
    assert keys(move_field(SET, (BASE, "a"), 1), BASE) == ["b", "kind", "a", "place"]
    assert move_field(SET, (BASE, "a"), -1) == SET
    assert move_field(SET, (BASE, "kind"), 1) == SET
    moved = move_field(SET, (BASE, "place", "town"), -1)
    assert keys(moved, BASE, "place") == ["town", "street"]


def test_a_field_is_put_somewhere_else() -> None:
    assert keys(place_field(SET, (BASE, "b"), "", "a"), BASE) == ["b", "a", "kind", "place"]
    assert keys(place_field(SET, (BASE, "a"), ""), BASE) == ["kind", "b", "place", "a"]
    moved = place_field(SET, (BASE, "a"), "g")
    assert (keys(moved, BASE), field_at(moved, (BASE, "a")).group) == (
        ["kind", "a", "b", "place"],
        "g",
    )
    assert place_field(SET, (BASE, "kind"), "g", "kind") == SET
    with pytest.raises(PlaceGoneError):
        place_field(SET, (BASE, "a"), "", "start")


def test_a_copy_stands_behind_the_original() -> None:
    changed, key = copy_field(SET, (BASE, "place"), Label(de="a"))
    assert key not in ("a", "start")
    assert keys(changed, BASE) == ["a", "kind", "b", "place", key]
    assert keys(changed, BASE, key) == ["street", "town"]
    assert parse_definition(changed) == changed


@pytest.mark.parametrize(
    "role", ["license", "license_version", "custom_license", "image", "image_origin"]
)
def test_a_copy_is_no_second_licence_or_image(role: str) -> None:
    """There is one of each on a page, and the original has it."""
    old = FieldDef.model_validate(text("a", page_sources=[role, "title"]))
    before = parse_definition({"fields": [old.model_dump()]})
    changed, key = copy_field(before, (BASE, "a"), Label(de="A (Kopie)"))
    assert field_at(changed, (BASE, "a")) == old
    assert field_at(changed, (BASE, key)).page_sources == ("title",)


def test_changes() -> None:
    new = FieldDef.model_validate(text("new"))
    assert keys(add_field(SET, ("event",), new), "event") == ["start", "new"]
    assert keys(add_field(SET, (BASE, "place"), new), BASE, "place") == ["street", "town", "new"]
    assert keys(remove_field(SET, (BASE, "place", "town")), BASE, "place") == ["street"]
    assert not field_at(switch_field(SET, ("event", "start"), False), ("event", "start")).active
    assert remove_extension(SET, "event").extensions == ()

    kind = field_at(SET, (BASE, "kind")).model_copy(update={"key": "sort"})
    renamed = replace_field(SET, (BASE, "kind"), kind)
    assert renamed.type_field == "sort"
    assert keys(renamed, BASE) == ["a", "sort", "b", "place"]
    assert parse_definition(renamed) == renamed


def test_groups() -> None:
    event = ("event",)

    def shown(definition: SetDefinition, parent: tuple[str, ...] = (BASE,)) -> list[str]:
        return [one.id for one in groups_in(definition, parent)]

    changed, new = add_group(SET, Label(de="Zeit & Ort"))
    assert shown(changed) == ["g", new]  # an empty one is seen with the fields of the set
    assert shown(changed, event) == []
    changed = place_field(changed, ("event", "start"), new)
    assert (shown(changed), shown(changed, event)) == (["g"], [new])
    changed = place_field(changed, (BASE, "a"), new)
    assert shown(move_group(changed, (BASE,), new, -1)) == [new, "g"]
    assert move_group(changed, (BASE,), new, 1) == changed
    changed = rename_group(changed, new, Label(de="Wann"))
    assert [one.label.de for one in changed.groups] == ["G", "Wann"]
    changed = remove_group(changed, new)
    assert keys(changed, BASE) == keys(SET, BASE)  # its fields stay
    assert changed == SET
    with pytest.raises(PlaceGoneError):
        place_field(SET, (BASE, "a"), "gone")
    with pytest.raises(PlaceGoneError):
        rename_group(SET, "gone", Label(de="x"))
    with pytest.raises(PlaceGoneError):
        remove_group(SET, "gone")

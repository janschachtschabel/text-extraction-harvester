"""Changes of one place in a definition. All of them are pure and return a new definition, which
is checked when it is saved.

A place is a tuple: `BASE` or the key of an extension, then the keys of a field and its
sub-fields. Without the last key it names the fields there. Keys instead of numbers, so that a
page that has been open for a while still means the same field.
"""

from collections.abc import Callable, Sequence
from typing import Final

from harvester.metadata.definition import FieldDef, Group, Label, SetDefinition, make_key
from harvester.metadata.engine import IMAGE_PARTS, LICENSE_PARTS
from harvester.metadata.errors import MetadataError

BASE: Final = "-"  # no key begins with it

type Place = tuple[str, ...]
type _Fields = tuple[FieldDef, ...]


class PlaceGoneError(MetadataError):
    """Somebody has removed the field or the extension in between."""

    def __init__(self) -> None:
        super().__init__("no such place in the metadata set")


def _index(keys: Sequence[str], key: str) -> int:
    try:
        return keys.index(key)
    except ValueError:
        raise PlaceGoneError from None


def fields_in(definition: SetDefinition, parent: Place) -> _Fields:
    """The fields of the set, of an extension or of an object."""
    where, *keys = parent
    if where == BASE:
        fields = definition.fields
    else:
        extensions = definition.extensions
        fields = extensions[_index([one.key for one in extensions], where)].fields
    for key in keys:
        fields = fields[_index([one.key for one in fields], key)].fields
    return fields


def field_at(definition: SetDefinition, place: Place) -> FieldDef:
    fields = fields_in(definition, place[:-1])
    return fields[_index([one.key for one in fields], place[-1])]


def path_in(definition: SetDefinition, parent: Place) -> str:
    """The path of the fields there in the problems of a definition: ``extensions.0.fields``."""
    path = "fields"
    if parent[0] != BASE:
        number = _index([one.key for one in definition.extensions], parent[0])
        path = f"extensions.{number}.fields"
    for depth, key in enumerate(parent[1:], 1):
        keys = [one.key for one in fields_in(definition, parent[:depth])]
        path += f".{_index(keys, key)}.fields"
    return path


def path_of(definition: SetDefinition, place: Place) -> str:
    keys = [one.key for one in fields_in(definition, place[:-1])]
    return f"{path_in(definition, place[:-1])}.{_index(keys, place[-1])}"


def taken_keys(definition: SetDefinition, parent: Place) -> set[str]:
    """The keys that a new field there cannot have: a record has the fields of the set together
    with those of an extension."""
    taken = {one.key for one in fields_in(definition, parent)}
    if len(parent) == 1:
        extensions = definition.extensions if parent == (BASE,) else ()
        for fields in (definition.fields, *(one.fields for one in extensions)):
            taken |= {one.key for one in fields}
    return taken


def _changed(
    definition: SetDefinition, parent: Place, change: Callable[[_Fields], _Fields]
) -> SetDefinition:
    where, *keys = parent

    def within(fields: _Fields, keys: Sequence[str]) -> _Fields:
        if not keys:
            return change(fields)
        number = _index([one.key for one in fields], keys[0])
        inner = within(fields[number].fields, keys[1:])
        return _with(fields, number, fields[number].model_copy(update={"fields": inner}))

    if where == BASE:
        return definition.model_copy(update={"fields": within(definition.fields, keys)})
    number = _index([one.key for one in definition.extensions], where)
    extension = definition.extensions[number]
    changed = extension.model_copy(update={"fields": within(extension.fields, keys)})
    extensions = (*definition.extensions[:number], changed, *definition.extensions[number + 1 :])
    return definition.model_copy(update={"extensions": extensions})


def _with(fields: _Fields, number: int, *new: FieldDef) -> _Fields:
    return (*fields[:number], *new, *fields[number + 1 :])


def add_field(definition: SetDefinition, parent: Place, field: FieldDef) -> SetDefinition:
    return _changed(definition, parent, lambda fields: (*fields, field))


def replace_field(definition: SetDefinition, place: Place, field: FieldDef) -> SetDefinition:
    """If it is the one that chooses the extension, it still is under its new key."""

    def change(fields: _Fields) -> _Fields:
        return _with(fields, _index([one.key for one in fields], place[-1]), field)

    changed = _changed(definition, place[:-1], change)
    if place == (BASE, definition.type_field):
        changed = changed.model_copy(update={"type_field": field.key})
    return changed


def remove_field(definition: SetDefinition, place: Place) -> SetDefinition:
    def change(fields: _Fields) -> _Fields:
        return _with(fields, _index([one.key for one in fields], place[-1]))

    return _changed(definition, place[:-1], change)


def copy_field(definition: SetDefinition, place: Place, label: Label) -> tuple[SetDefinition, str]:
    """With the key of the copy, which stands behind the original. That stays the only one for the
    licence or the image of a page."""
    old = field_at(definition, place)
    key = make_key(label.de or label.en, taken_keys(definition, place[:-1]))
    parts = LICENSE_PARTS + IMAGE_PARTS
    sources = tuple(one for one in old.page_sources if one not in parts)
    copy = old.model_copy(update={"key": key, "label": label, "page_sources": sources})

    def change(fields: _Fields) -> _Fields:
        return _with(fields, _index([one.key for one in fields], old.key), old, copy)

    return _changed(definition, place[:-1], change), key


def switch_field(definition: SetDefinition, place: Place, active: bool) -> SetDefinition:
    field = field_at(definition, place)
    return replace_field(definition, place, field.model_copy(update={"active": active}))


def move_field(definition: SetDefinition, place: Place, step: int) -> SetDefinition:
    """Before (-1) or behind (1) its neighbour in the same group, since they are shown by group.
    At the end of the group it stays."""

    def change(fields: _Fields) -> _Fields:
        number = _index([one.key for one in fields], place[-1])
        group = [at for at, one in enumerate(fields) if one.group == fields[number].group]
        position = group.index(number) + step
        if not 0 <= position < len(group):
            return fields
        moved = list(fields)
        other = group[position]
        moved[number], moved[other] = moved[other], moved[number]
        return tuple(moved)

    return _changed(definition, place[:-1], change)


# Groups. A set has one list of them for all of its fields; a reader sees those of one place.


def groups_in(definition: SetDefinition, parent: Place) -> list[Group]:
    """The groups that are shown there: those of its fields, and with the fields of the set those
    that no field has yet."""
    here = {one.group for one in fields_in(definition, parent)}
    if parent == (BASE,):
        used = {one.group for _, one in definition.walk()}
        here |= {one.id for one in definition.groups if one.id not in used}
    return [one for one in definition.groups if one.id in here]


def _group_at(definition: SetDefinition, id_: str) -> int:
    return _index([one.id for one in definition.groups], id_)


def add_group(definition: SetDefinition, label: Label) -> tuple[SetDefinition, str]:
    """With the id of the new group."""
    id_ = make_key(label.de or label.en, {one.id for one in definition.groups})
    groups = (*definition.groups, Group.model_construct(id=id_, label=label))
    return definition.model_copy(update={"groups": groups}), id_


def rename_group(definition: SetDefinition, id_: str, label: Label) -> SetDefinition:
    number, groups = _group_at(definition, id_), list(definition.groups)
    groups[number] = groups[number].model_copy(update={"label": label})
    return definition.model_copy(update={"groups": tuple(groups)})


def move_group(definition: SetDefinition, parent: Place, id_: str, step: int) -> SetDefinition:
    """Before (-1) or behind (1) the next group that is shown there."""
    shown = [one.id for one in groups_in(definition, parent)]
    position = _index(shown, id_) + step
    if not 0 <= position < len(shown):
        return definition
    groups = list(definition.groups)
    one, other = _group_at(definition, id_), _group_at(definition, shown[position])
    groups.insert(other, groups.pop(one))
    return definition.model_copy(update={"groups": tuple(groups)})


def remove_group(definition: SetDefinition, id_: str) -> SetDefinition:
    """Its fields stay, without a group."""
    number = _group_at(definition, id_)

    def freed(fields: _Fields) -> _Fields:
        return tuple(
            one.model_copy(update={"group": ""}) if one.group == id_ else one for one in fields
        )

    return definition.model_copy(
        update={
            "groups": (*definition.groups[:number], *definition.groups[number + 1 :]),
            "fields": freed(definition.fields),
            "extensions": tuple(
                one.model_copy(update={"fields": freed(one.fields)})
                for one in definition.extensions
            ),
        }
    )


def place_field(
    definition: SetDefinition, place: Place, group: str, before: str = ""
) -> SetDefinition:
    """Put a field into a ``group`` (empty: none), before the field with this key or behind the
    last one there. Alone in its group it stays where it is."""
    if group:
        _group_at(definition, group)
    moved = field_at(definition, place).model_copy(update={"group": group})
    if before == moved.key:
        before = ""  # its own place

    def change(fields: _Fields) -> _Fields:
        old = _index([one.key for one in fields], moved.key)
        others = [one for one in fields if one.key != moved.key]
        if before:
            number = _index([one.key for one in others], before)
        else:
            beside = [at for at, one in enumerate(others) if one.group == group]
            number = beside[-1] + 1 if beside else old
        return (*others[:number], moved, *others[number:])

    return _changed(definition, place[:-1], change)


def remove_extension(definition: SetDefinition, key: str) -> SetDefinition:
    """Without an extension that depends on it, the field that chooses one is like any other."""
    number = _index([one.key for one in definition.extensions], key)
    extensions = (*definition.extensions[:number], *definition.extensions[number + 1 :])
    chosen = any(one.type_value is not None for one in extensions)
    type_field = definition.type_field if chosen else None
    return definition.model_copy(update={"extensions": extensions, "type_field": type_field})

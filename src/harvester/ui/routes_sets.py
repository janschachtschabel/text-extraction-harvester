"""The metadata sets: the templates, own sets, and the form of a field."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final, get_args
from urllib.parse import quote, urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.metadata.definition import (
    MAX_LEVELS,
    ORIGINS,
    Extension,
    FieldDef,
    FieldType,
    Group,
    Label,
    PageSource,
    SetDefinition,
    make_key,
    validated,
)
from harvester.metadata.editing import (
    BASE,
    Place,
    PlaceGoneError,
    add_field,
    field_at,
    fields_in,
    move_field,
    path_in,
    path_of,
    remove_extension,
    remove_field,
    replace_field,
    switch_field,
    taken_keys,
)
from harvester.metadata.errors import (
    BuiltinError,
    DefinitionError,
    InUseError,
    MetadataFileError,
    MetadataInputError,
    SetChangedError,
)
from harvester.metadata.errors import (
    Problem as Mistake,
)
from harvester.metadata.service import SetView, VocabularyView
from harvester.sources.errors import AdminNeededError
from harvester.ui.forms import (
    Form,
    Problem,
    RowId,
    SentForm,
    SentUpload,
    incomplete,
    whole_number,
)
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.lists import other_rows, pager_of, place_of, sheet_of
from harvester.ui.metadata_words import (
    OtherwiseChangedError,
    ask,
    file_problem,
    in_use,
    json_file,
    mark,
    metadata_of,
    sentences,
    set_name,
    some_names,
)
from harvester.ui.session import AdminUser, CurrentUser, for_live_part, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

TYPES: Final[tuple[FieldType, ...]] = (
    *("text", "long_text", "vocabulary", "boolean", "date", "datetime", "time"),
    *("number", "integer", "url", "object"),
)
assert set(TYPES) == set(get_args(FieldType.__value__))  # noqa: S101 - in the order of use
PAGE_SOURCES: Final[tuple[str, ...]] = get_args(PageSource.__value__)
_ATTEMPTS: Final = 5  # when others save at the same time
_NOTES: Final = frozenset(  # texts `sets.note.<key>`
    {"copied", "created", "imported", "saved", "removed", "field_removed", "extension_removed"}
    | {"default", "hidden", "shown"}
)
_HIDDEN: Final = {"yes": True, "no": False}
_SWITCHES: Final = {"on": True, "off": False}
_STEPS: Final = {"up": -1, "down": 1}
_NAME_FIELDS: Final = {"description_too_long": "description"}  # the others belong to the name


def _note(request: Request) -> str | None:
    note = request.query_params.get("note")
    return note if note in _NOTES else None


def _name(language: Language, view: SetView) -> str:
    return set_name(language, view.name) if view.builtin_key else view.name


def _description(language: Language, view: SetView) -> str:
    if view.builtin_key:
        return translate(language, f"set_template.{view.builtin_key}.text")
    return view.description


def _update(
    request: Request, set_id: int, change: Callable[[SetView], tuple[SetDefinition, str, str]]
) -> SetView:
    """Save what ``change`` makes of the set as it is now, so that nothing gets lost that somebody
    else has just saved. Returns the set before the change."""
    service = metadata_of(request)
    for left in reversed(range(_ATTEMPTS)):
        view = service.get_set(set_id)
        if view.builtin_key:
            raise BuiltinError
        try:
            service.save(set_id, *change(view), expected_edits=view.edits)
        except SetChangedError:
            if not left:
                raise
        else:
            return view
    raise AssertionError


def _update_fields(
    request: Request, set_id: int, change: Callable[[SetDefinition], SetDefinition]
) -> SetView:
    return _update(
        request, set_id, lambda view: (change(view.definition), view.name, view.description)
    )


# The list


@dataclass(frozen=True)
class SetCard:
    id: int
    name: str
    description: str
    builtin: bool
    fields: int
    switched_off: int
    extensions: int
    used_by: str
    is_default: bool
    hidden: bool


def _card(language: Language, view: SetView) -> SetCard:
    fields = view.definition.fields
    return SetCard(
        view.id,
        _name(language, view),
        _description(language, view),
        view.builtin_key is not None,
        sum(one.active for one in fields),
        sum(not one.active for one in fields),
        len(view.definition.extensions),
        some_names(language, view.used_by),
        view.is_default,
        view.hidden,
    )


@router.get("/metadata")
def sets(request: Request, _user: CurrentUser) -> Response:
    return _sets_page(request)


def _sets_page(request: Request, problem: Problem | None = None) -> Response:
    place = place_of(request, request.query_params)
    if elsewhere := other_rows(request, place, _sets_path(place.page)):
        return elsewhere
    cards = [_card(language_of(request), one) for one in metadata_of(request).list_sets()]
    own = sheet_of([one for one in cards if not one.builtin], place)
    return render(
        request,
        "sets.html",
        own=own,
        pager=pager_of(own, place.rows, _sets_path, card="own"),
        templates=[one for one in cards if one.builtin],
        note=_note(request) if problem is None else None,
        problem=problem,
    )


def _sets_path(page: int) -> str:
    return f"/metadata?page={page}" if page > 1 else "/metadata"


@router.post("/metadata/sets/{set_id}/default")
def choose_default(request: Request, _admin: AdminUser, set_id: RowId) -> Response:
    """The set for new sources."""
    metadata_of(request).make_default(set_id)
    return see_other(f"/metadata?note=default#set-{set_id}")


@router.post("/metadata/sets/{set_id}/hidden")
def hide_template(request: Request, _admin: AdminUser, set_id: RowId, form: SentForm) -> Response:
    """Offer a template no more, or again."""
    hidden = _HIDDEN.get(form["hidden"])
    if hidden is None:
        return _sets_page(request, incomplete(request))
    try:
        metadata_of(request).hide(set_id, hidden)
    except MetadataInputError as error:
        text = translate(language_of(request), f"metadata_input.{error.problem}")
        return _sets_page(request, Problem(409, text))
    return see_other(f"/metadata?note={'hidden' if hidden else 'shown'}#set-{set_id}")


def _name_problem(request: Request, error: MetadataInputError) -> Problem:
    text = translate(language_of(request), f"metadata_input.{error.problem}")
    return Problem(422, text, _NAME_FIELDS.get(error.problem, "name"))


def _new_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    return render(request, "set_new.html", form=form, problem=problem, return_to="/metadata/new")


@router.get("/metadata/new")
def new_set(request: Request, _user: CurrentUser) -> Response:
    return _new_page(request, Form())


@router.post("/metadata/new")
def create_set(request: Request, user: CurrentUser, form: SentForm) -> Response:
    try:
        set_id = metadata_of(request).create(
            SetDefinition(), form["name"], form["description"], user.id
        )
    except MetadataInputError as error:
        return _new_page(request, form, _name_problem(request, error))
    return see_other(f"/metadata/sets/{set_id}?note=created")


@router.post("/metadata/upload")
def import_set(request: Request, user: CurrentUser, upload: SentUpload) -> Response:
    if not upload.name:
        text = translate(language_of(request), "metadata_file.missing")
        return _new_page(request, Form(), Problem(422, text, "file"))
    try:
        set_id = metadata_of(request).import_file(upload.content, user.id)
    except (MetadataFileError, DefinitionError) as error:
        return _new_page(request, Form(), file_problem(request, error))
    return see_other(f"/metadata/sets/{set_id}?note=imported")


@router.post("/metadata/sets/{set_id}/copy")
def copy_set(request: Request, user: CurrentUser, set_id: RowId) -> Response:
    """At once, under a name that can be changed later."""
    service, language = metadata_of(request), language_of(request)
    first = _name(language, service.get_set(set_id))[:170]
    name = translate(language, "sets.copy_name", name=first)
    number = 2
    while True:
        try:
            new = service.copy(set_id, name, user.id)
        except MetadataInputError as error:
            if error.problem != "name_taken":
                raise
            name = translate(language, "sets.copy_name_again", name=first, number=number)
            number += 1
        else:
            return see_other(f"/metadata/sets/{new}?note=copied")


@router.get("/metadata/sets/{set_id}/file")
def set_file(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    service = metadata_of(request)
    name = _name(language_of(request), service.get_set(set_id))
    return json_file(service.export_file(set_id), name)


# One set


@dataclass(frozen=True)
class FieldRow:
    field: FieldDef
    at: str  # its place, for forms and addresses
    first: bool  # of its group
    last: bool


@dataclass(frozen=True)
class FieldGroup:
    id: str  # for the page
    title: str  # empty: the fields without a group
    rows: Sequence[FieldRow]

    @property
    def is_off(self) -> bool:
        return not any(one.field.active for one in self.rows)


def _address(set_id: int, parent: Place) -> str:
    """The page that shows the fields of this place."""
    base = f"/metadata/sets/{set_id}"
    if len(parent) > 1:
        return f"{base}/field?{urlencode({'at': '/'.join(parent)})}"
    return base if parent == (BASE,) else f"{base}?{urlencode({'open': parent[0]})}"


def _anchor(place: str) -> str:
    return f"field-{place.replace('/', '-')}"


def field_groups(definition: SetDefinition, parent: Place, language: Language) -> list[FieldGroup]:
    """The fields as they are shown. A sub-field needs no group."""
    fields = fields_in(definition, parent)
    known = {one.id: one.label.get(language) for one in definition.groups}
    titles = known | {"": ""} if len(parent) == 1 else {"": ""}
    found = []
    for id_, title in titles.items():
        rows = [one for one in fields if len(parent) > 1 or one.group == id_]
        if rows:
            places = ["/".join((*parent, one.key)) for one in rows]
            found.append(
                FieldGroup(
                    f"group-{_anchor('/'.join((*parent, id_)))}",
                    title,
                    [
                        FieldRow(one, at, number == 0, number == len(rows) - 1)
                        for number, (one, at) in enumerate(zip(rows, places, strict=True))
                    ],
                )
            )
    return found


def _fields_values(
    request: Request, view: SetView, parent: Place, touched: str = ""
) -> dict[str, Any]:
    """What `_set_fields.html` needs, for the page of a set or of an object. ``touched``: the
    place of the field that was just changed, which stays in sight."""
    definition, language = view.definition, language_of(request)
    open_ = parent[0] if len(parent) == 1 and parent != (BASE,) else ""
    opened = next((one for one in definition.extensions if one.key == open_), None)
    shown = (BASE,) if open_ else parent
    chooser = next((one for one in definition.fields if one.key == definition.type_field), None)
    return {
        "set_id": view.id,
        "editable": view.builtin_key is None,
        "parent": "/".join(shown),
        "groups": field_groups(definition, shown, language),
        "whole_set": len(parent) == 1,
        "extensions": definition.extensions if len(parent) == 1 else (),
        "open": open_,
        "open_groups": field_groups(definition, parent, language) if open_ else [],
        "open_seen": mark(opened.model_dump()) if opened else "",
        "open_remove_text": _extension_consequence(request, view, opened) if opened else "",
        "chooser": chooser.label.get(language) if chooser else "",
        "anchor": _anchor,
        "touched": touched,
        "return_to": _address(view.id, parent),
    }


def _set_page(
    request: Request, set_id: int, open_: str = "", problem: Problem | None = None
) -> Response:
    view = metadata_of(request).get_set(set_id)
    if not any(one.key == open_ for one in view.definition.extensions):
        open_ = ""
    language = language_of(request)
    return render(
        request,
        "set.html",
        problem=problem,
        view=view,
        card=_card(language, view),
        note=_note(request) if problem is None else None,
        **_fields_values(request, view, (open_ or BASE,)),
    )


@router.get("/metadata/sets/{set_id}")
def one_set(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    return _set_page(request, set_id, request.query_params.get("open", ""))


def _gone(request: Request, set_id: int, open_: str = "") -> Response:
    """The set as it is now, for a field that somebody has just removed."""
    text = translate(language_of(request), "sets.place_gone")
    return _set_page(request, set_id, open_, Problem(409, text))


@router.post("/metadata/sets/{set_id}/fields")
def change_fields(request: Request, _user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """The buttons of the rows. ``shown`` is the place whose fields the page shows."""
    parent = tuple(form["shown"].split("/"))
    name = next((one for one in (*_SWITCHES, *_STEPS) if form[one]), None)
    if name is None:
        return _set_page(request, set_id, problem=incomplete(request))
    place = tuple(form[name].split("/"))
    problem = None

    def change(definition: SetDefinition) -> SetDefinition:
        if name in _SWITCHES:
            return switch_field(definition, place, _SWITCHES[name])
        return move_field(definition, place, _STEPS[name])

    try:
        if len(place) < 2:
            raise PlaceGoneError
        _update_fields(request, set_id, change)
    except PlaceGoneError:
        problem = Problem(409, translate(language_of(request), "sets.place_gone"))
    except DefinitionError as error:
        problem = Problem(422, sentences(language_of(request), error.problems))
    if not for_live_part(request):
        if problem is not None:
            return _set_page(request, set_id, parent[0], problem)
        anchor = quote(_anchor(form[name]))
        return see_other(f"{_address(set_id, parent)}#{anchor}")
    view = metadata_of(request).get_set(set_id)
    try:
        values = _fields_values(request, view, parent, form[name])
    except PlaceGoneError:  # the whole extension or object
        values = _fields_values(request, view, (BASE,))
    # With the status of the problem htmx would not show the answer.
    message = None if problem is None else problem.text
    return render(request, "_set_fields.html", message=message, **values)


def _extension_consequence(request: Request, view: SetView, extension: Extension) -> str:
    """What is lost with it, and by which sources."""
    language, definition = language_of(request), view.definition
    others = [one.fields for one in definition.extensions if one.key != extension.key]
    kept = {field.key for fields in (definition.fields, *others) for field in fields}
    keys = {field.key for field in extension.fields} - kept
    names = [] if view.builtin_key else _users(request, view, keys, extension.key)
    text = translate(language, "sets.extension_remove_text")
    if names:
        users = translate(language, "sets.extension_users", names=some_names(language, names))
        text = f"{text} {users}"
    return text


def _users(
    request: Request, view: SetView, keys: Collection[str], extension: str | None = None
) -> list[str]:
    return metadata_of(request).sources_using(view.id, keys, extension)


@router.post("/metadata/sets/{set_id}/extension/remove")
def drop_extension(request: Request, _user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    key, language = form["key"], language_of(request)

    def found(definition: SetDefinition) -> Extension:
        extension = next((one for one in definition.extensions if one.key == key), None)
        if extension is None:
            raise PlaceGoneError
        return extension

    def change(definition: SetDefinition) -> SetDefinition:
        if form["seen"] != mark(found(definition).model_dump()):
            raise OtherwiseChangedError
        return remove_extension(definition, key)

    def question(*, changed: bool = False) -> Response:
        view = _own_set(request, set_id)
        extension = found(view.definition)
        return ask(
            request,
            changed=changed,
            question=translate(
                language, "sets.extension_remove_title", name=extension.label.get(language)
            ),
            consequence=_extension_consequence(request, view, extension),
            yes=translate(language, "workers.remove_yes"),
            action=f"/metadata/sets/{set_id}/extension/remove",
            kept={"key": key, "seen": mark(extension.model_dump())},
            return_to=_address(set_id, (key,)),
        )

    try:
        if form["sure"] != "yes":
            return question()
        try:
            _update_fields(request, set_id, change)
        except OtherwiseChangedError:
            return question(changed=True)
    except PlaceGoneError:
        return _gone(request, set_id)
    return see_other(f"/metadata/sets/{set_id}?note=extension_removed#extensions")


# Its name


def _settings_page(
    request: Request, view: SetView, form: Form | None = None, problem: Problem | None = None
) -> Response:
    form = form or Form(name=view.name, description=view.description)
    return render(
        request,
        "set_settings.html",
        view=view,
        form=form,
        problem=problem,
        seen=mark(view.name, view.description),
        used_by=some_names(language_of(request), view.used_by),
        remove_text=_removal(request, view),
        return_to=f"/metadata/sets/{view.id}/settings",
    )


def _removal(request: Request, view: SetView) -> str:
    """What is lost with the set, and what new sources get if they have got this one so far."""
    language = language_of(request)
    text = translate(language, "sets.remove_text")
    if view.is_default:
        name = _name(language, metadata_of(request).get_set(None))
        then = translate(language, "sets.remove_default", name=name)
        text = f"{text} {then}"
    return text


def _own_set(request: Request, set_id: int) -> SetView:
    view = metadata_of(request).get_set(set_id)
    if view.builtin_key:
        raise BuiltinError
    return view


@router.get("/metadata/sets/{set_id}/settings")
def set_settings(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    return _settings_page(request, _own_set(request, set_id))


@router.post("/metadata/sets/{set_id}/settings")
def change_settings(
    request: Request, _user: CurrentUser, set_id: RowId, form: SentForm
) -> Response:
    def change(view: SetView) -> tuple[SetDefinition, str, str]:
        if form["seen"] != mark(view.name, view.description):
            raise OtherwiseChangedError
        return view.definition, form["name"], form["description"]

    try:
        _update(request, set_id, change)
    except OtherwiseChangedError:
        view = _own_set(request, set_id)
        text = translate(language_of(request), "sets.name_changed", name=view.name)
        return _settings_page(request, view, form, Problem(409, text))
    except MetadataInputError as error:
        view = _own_set(request, set_id)
        return _settings_page(request, view, form, _name_problem(request, error))
    return see_other(f"/metadata/sets/{set_id}?note=saved")


@router.post("/metadata/sets/{set_id}/remove")
def remove_set(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    view, language = _own_set(request, set_id), language_of(request)
    if view.is_default and user.role != "admin":
        raise AdminNeededError
    became_default = view.is_default and not form["default"]  # since the question was asked
    if form["sure"] != "yes" or became_default:
        return ask(
            request,
            changed=form["sure"] == "yes",
            question=translate(language, "source.remove_title", name=view.name),
            consequence=_removal(request, view),
            kept={"default": "yes" if view.is_default else ""},
            yes=translate(language, "source.remove_yes"),
            action=f"/metadata/sets/{set_id}/remove",
            return_to=f"/metadata/sets/{set_id}/settings",
        )
    try:
        metadata_of(request).remove(set_id, user.id)
    except InUseError as error:
        return _settings_page(request, view, problem=in_use(request, error, "sets.in_use"))
    return see_other("/metadata?note=removed")


# One field


@dataclass(frozen=True)
class Fact:
    """A setting of a field in words."""

    name: str  # the text `field_form.<name>`
    value: str


def _facts(
    field: FieldDef,
    definition: SetDefinition,
    vocabularies: Sequence[VocabularyView],
    language: Language,
) -> list[Fact]:
    def words(key: str) -> str:
        return translate(language, key)

    names = {one.vocabulary.key: one.vocabulary.name.get(language) for one in vocabularies}
    groups = {one.id: one.label.get(language) for one in definition.groups}
    return [
        Fact("label_de", field.label.de),
        Fact("label_en", field.label.en),
        Fact("type", words(f"field_type.{field.type}")),
        Fact("vocabulary", names.get(field.vocabulary or "", field.vocabulary or "")),
        Fact("multiple", words("field_form.yes") if field.multiple else ""),
        Fact("required", words("field_form.yes") if field.required else ""),
        Fact("instruction_de", field.instruction.de),
        Fact("instruction_en", field.instruction.en),
        Fact("origins", ", ".join(words(f"origin.{one}") for one in field.origins)),
        Fact("page_sources", ", ".join(words(f"page_source.{one}") for one in field.page_sources)),
        Fact("group", groups.get(field.group, "")),
        Fact("key", field.key),
        Fact("pattern", field.pattern or ""),
        Fact("max_length", str(field.max_length or "")),
        Fact("quote", words("field_form.yes") if field.quote else ""),
        Fact("parts", ", ".join(one.label.get(language) for one in field.fields)),
    ]


def _field_form(field: FieldDef) -> Form:
    values = {
        "label_de": field.label.de,
        "label_en": field.label.en,
        "type": field.type,
        "vocabulary": field.vocabulary or "",
        "multiple": "on" if field.multiple else "",
        "required": "on" if field.required else "",
        "instruction_de": field.instruction.de,
        "instruction_en": field.instruction.en,
        "group": field.group,
        "key": field.key,
        "pattern": field.pattern or "",
        "max_length": str(field.max_length or ""),
        "quote": "on" if field.quote else "",
    }
    several: list[tuple[str, str]] = [("origin", one) for one in field.origins]
    several += [("page_source", one) for one in field.page_sources]
    return Form.of([*values.items(), *several])


def _field_of(
    form: Form, old: FieldDef | None, definition: SetDefinition, parent: Place, language: Language
) -> tuple[FieldDef, SetDefinition]:
    """The field that the form describes, and the definition with the group it may have brought.
    What a kind of value does not have is left out, whatever its hidden inputs say."""
    type_ = form["type"]
    label = {"de": form["label_de"], "en": form["label_en"]}
    data: dict[str, Any] = {} if old is None else old.model_dump()
    data |= {
        "label": label,
        "type": type_,
        "multiple": form["multiple"] == "on",
        "required": form["required"] == "on",
        "vocabulary": (form["vocabulary"] or None) if type_ == "vocabulary" else None,
        # Browsers send every line break as CR and LF.
        "instruction": {
            one: form[f"instruction_{one}"].replace("\r\n", "\n") for one in ("de", "en")
        },
        "pattern": None,
        "max_length": None,
        "quote": form["quote"] == "on",
    }
    if type_ in ("text", "long_text"):
        data["pattern"] = form["pattern"].strip() or None
        if typed := form["max_length"].strip():
            data["max_length"] = whole_number(typed) or 0  # 0 is refused as out of range
    if type_ != "object":
        data["fields"] = ()
    elif not data.get("fields"):  # it needs one to begin with
        words = {one: translate(one, "field_form.first_part") for one in ("de", "en")}
        data["fields"] = ({"key": "name", "label": words, "type": "text"},)
    if len(parent) == 1:
        data["origins"] = [one for one in form.all("origin") if one]
        data["page_sources"] = list(dict.fromkeys(one for one in form.all("page_source") if one))
        data["group"] = form["group"]
        if name := form["new_group"].strip():
            known = {one.id for one in definition.groups}
            title = validated(Label, {language: name})
            group = Group(id=make_key(name, known), label=title)
            definition = definition.model_copy(update={"groups": (*definition.groups, group)})
            data["group"] = group.id
    taken = taken_keys(definition, parent) - ({old.key} if old else set())
    data["key"] = form["key"].strip() or make_key(label["de"] or label["en"], taken)
    if data["key"] in taken:  # found later, the mistake could be the other field's
        raise DefinitionError([Mistake("key", "twice")])
    return validated(FieldDef, data), definition


_INPUTS: Final = {  # where the page shows a mistake in a part of the field
    "label": "label_de",
    "label.de": "label_de",
    "label.en": "label_en",
    "instruction.de": "instruction_de",
    "instruction.en": "instruction_en",
    "origins": "origin",
    "de": "new_group",
    "en": "new_group",
    **{one: one for one in ("key", "type", "vocabulary", "pattern", "max_length", "group")},
}


def _field_problem(request: Request, error: DefinitionError, path: str) -> Problem:
    """At its input, if the first mistake is one of the field at ``path``."""
    language = language_of(request)
    first = error.problems[0]
    part = first.path.removeprefix(path).lstrip(".")
    if first.path.startswith(path) and part in _INPUTS:
        key = f"field_problem.{part.replace('.', '_')}_{first.code}"
        if key not in CATALOGUES[language]:
            key = f"definition_problem.{first.code}"
        return Problem(422, translate(language, key), _INPUTS[part])
    if first.path == "type_field":
        return Problem(422, translate(language, "field_problem.chooser"))
    if first.code == "too_many":
        return Problem(422, translate(language, "field_problem.fields_too_many"))
    return Problem(422, sentences(language, error.problems))


def _seen(field: FieldDef) -> str:
    """The mark of what the form changes. The list below it changes the parts, and the page of the
    set switches the field on and off."""
    return mark(field.model_dump(exclude={"fields", "active"}))


def _groups_for(definition: SetDefinition, parent: Place, language: Language) -> list[Group]:
    """Those of the fields beside it, and those that no field has."""
    here = {one.group for one in fields_in(definition, parent)}
    used = {one.group for _, one in definition.walk()}
    groups = [one for one in definition.groups if one.id in here or one.id not in used]
    return sorted(groups, key=lambda one: one.id not in here)


def _field_page(
    request: Request,
    view: SetView,
    parent: Place,
    field: FieldDef | None,
    form: Form | None = None,
    problem: Problem | None = None,
    changed: Sequence[Fact] = (),
) -> Response:
    """The form of a field, or a new one without it. ``changed``: what somebody else has saved in
    between, where the form says something else."""
    language, definition = language_of(request), view.definition
    vocabularies = metadata_of(request).list_vocabularies()
    place = (*parent, field.key) if field else parent
    base = f"/metadata/sets/{view.id}"
    # A sub-field goes back to its object, everything else to the set.
    back = _address(view.id, parent)
    values: dict[str, Any] = {}
    if field and field.type == "object":
        values = _fields_values(request, view, place)
    values |= {
        "return_to": f"{base}/field?{urlencode({'at' if field else 'in': '/'.join(place)})}",
    }
    known = [one for one in vocabularies if one.vocabulary.key == (field and field.vocabulary)]
    return render(
        request,
        "field.html",
        problem=problem,
        view=view,
        set_name=_name(language, view),
        field=field,
        facts=_facts(field, definition, vocabularies, language) if field else [],
        known_list=known[0] if known else None,
        form=form or (_field_form(field) if field else Form.of(("origin", o) for o in ORIGINS)),
        seen=_seen(field) if field else "",
        seen_parts=mark(field.model_dump()["fields"]) if field else "",
        seen_whole=mark(field.model_dump()) if field else "",
        users=_field_users(request, view, place) if field else "",
        remove_text=_field_consequence(request, view, place) if field else "",
        changed=changed,
        types=[one for one in TYPES if one != "object" or len(parent) <= MAX_LEVELS],
        vocabularies=vocabularies,
        origins=ORIGINS,
        page_sources=PAGE_SOURCES,
        choices=_groups_for(definition, parent, language) if len(parent) == 1 else [],
        is_part=len(parent) > 1,
        chooses=field is not None and place == (BASE, definition.type_field),
        action=values["return_to"],
        remove_action=f"{base}/field/remove?{urlencode({'at': '/'.join(place)})}",
        back=back,
        note=_note(request) if problem is None else None,
        **values,
    )


def _place(request: Request, name: str) -> Place:
    place = tuple(request.query_params.get(name, "").split("/"))
    if name == "at" and len(place) < 2:
        raise PlaceGoneError
    return place


@router.get("/metadata/sets/{set_id}/field")
def field_page(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    """``at``: the place of a field; ``in``: where a new one belongs."""
    view = metadata_of(request).get_set(set_id)
    try:
        if "in" in request.query_params:
            parent = _place(request, "in")
            fields_in(view.definition, parent)
            if view.builtin_key:
                raise BuiltinError
            return _field_page(request, view, parent, None)
        place = _place(request, "at")
        return _field_page(request, view, place[:-1], field_at(view.definition, place))
    except PlaceGoneError:
        return _gone(request, set_id)


def _differences(request: Request, set_id: int, place: Place, form: Form) -> list[Fact]:
    """What somebody else has just saved, where the form says something else."""
    language = language_of(request)
    definition = metadata_of(request).get_set(set_id).definition
    stored = field_at(definition, place)
    vocabularies = metadata_of(request).list_vocabularies()
    now = _facts(stored, definition, vocabularies, language)
    try:
        mine, with_group = _field_of(form, stored, definition, place[:-1], language)
    except DefinitionError:
        return now
    typed = _facts(mine, with_group, vocabularies, language)
    return [one for one, other in zip(now, typed, strict=True) if one != other]


@router.post("/metadata/sets/{set_id}/field")
def save_field(request: Request, _user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    language = language_of(request)
    is_new = "in" in request.query_params
    path = ""  # of the field; also while its mistakes are found before it is in the definition
    key = ""

    def change(definition: SetDefinition) -> SetDefinition:
        nonlocal path, key
        path = ""
        old = None if is_new else field_at(definition, place)
        if old is not None:
            # With another type the parts get lost, so they count, too.
            loses_parts = old.type == "object" != form["type"]
            parts = mark(old.model_dump()["fields"]) if loses_parts else form["seen_parts"]
            if (form["seen"], form["seen_parts"]) != (_seen(old), parts):
                raise OtherwiseChangedError
        field, definition = _field_of(form, old, definition, parent, language)
        key = field.key
        if old is None:
            path = f"{path_in(definition, parent)}.{len(fields_in(definition, parent))}"
            return add_field(definition, parent, field)
        path = path_of(definition, place)
        return replace_field(definition, place, field)

    def again(problem: Problem, changed: Sequence[Fact] = ()) -> Response:
        view = _own_set(request, set_id)
        field = None if is_new else field_at(view.definition, place)
        return _field_page(request, view, parent, field, form, problem, changed)

    try:
        place = _place(request, "in" if is_new else "at")
        parent = place if is_new else place[:-1]
        try:
            before = _update_fields(request, set_id, change).definition
        except OtherwiseChangedError:
            changed = _differences(request, set_id, place, form)
            return again(Problem(409, translate(language, "field_form.changed")), changed)
        except DefinitionError as error:
            return again(_field_problem(request, error, path))
        was_object = not is_new and field_at(before, place).type == "object"
    except PlaceGoneError:
        return _gone(request, set_id)
    saved = (*parent, key)
    if form["type"] == "object" and not was_object:  # its parts come next
        return see_other(f"{_noted(_address(set_id, saved))}#parts")
    return see_other(f"{_noted(_address(set_id, parent))}#{quote(_anchor('/'.join(saved)))}")


def _noted(address: str, note: str = "saved") -> str:
    return f"{address}{'&' if '?' in address else '?'}note={note}"


def _field_users(request: Request, view: SetView, place: Place) -> str:
    """The names of the sources that fill the field, in words. Only a whole field can be filled."""
    names = _users(request, view, [place[-1]]) if len(place) == 2 and not view.builtin_key else []
    if not names:
        return ""
    language = language_of(request)
    return translate(language, "field_form.users", names=some_names(language, names))


def _field_consequence(request: Request, view: SetView, place: Place) -> str:
    text = translate(language_of(request), "field_form.remove_text")
    return f"{text} {_field_users(request, view, place)}".rstrip()


@router.post("/metadata/sets/{set_id}/field/remove")
def drop_field(request: Request, _user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    language = language_of(request)

    def change(definition: SetDefinition) -> SetDefinition:
        if form["seen"] != mark(field_at(definition, place).model_dump()):
            raise OtherwiseChangedError
        return remove_field(definition, place)

    def question(*, changed: bool = False) -> Response:
        view = _own_set(request, set_id)
        field = field_at(view.definition, place)
        address = _address(set_id, place)
        return ask(
            request,
            changed=changed,
            question=translate(language, "source.remove_title", name=field.label.get(language)),
            consequence=_field_consequence(request, view, place),
            yes=translate(language, "field_form.remove"),
            action=address.replace("/field?", "/field/remove?"),
            kept={"seen": mark(field.model_dump())},
            return_to=address,
        )

    view = _own_set(request, set_id)
    try:
        place = _place(request, "at")
        field = field_at(view.definition, place)
        if form["sure"] != "yes":
            return question()
        try:
            _update_fields(request, set_id, change)
        except OtherwiseChangedError:
            return question(changed=True)
    except PlaceGoneError:
        return _gone(request, set_id)
    except DefinitionError as error:
        path = path_of(view.definition, place)
        problem = _field_problem(request, error, path)
        if len(place) > 2 and len(fields_in(view.definition, place[:-1])) == 1:
            problem = Problem(422, translate(language, "field_problem.last_part"))
        return _field_page(request, view, place[:-1], field, problem=problem)
    return see_other(_noted(_address(set_id, place[:-1]), "field_removed"))

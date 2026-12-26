"""The editor of a metadata set: its fields at the left, the form of one of them at the right, and
above them the name of the set.

Every address and every form works without a script and shows the whole page. Asked by htmx the
answer is only what has to be new: both panes, the list, or the parts of a field. So whatever
somebody has typed in the other pane stays.
"""

import secrets
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, get_args
from urllib.parse import quote, urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language, UserView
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
    add_group,
    copy_field,
    field_at,
    fields_in,
    groups_in,
    move_field,
    move_group,
    path_in,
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
from harvester.metadata.errors import (
    BuiltinError,
    DefinitionError,
    MetadataFileError,
    MetadataInputError,
    SetChangedError,
)
from harvester.metadata.errors import (
    Problem as Mistake,
)
from harvester.metadata.service import SetView, VocabularyView, has_only_bars, read_entries
from harvester.metadata.vocabulary import Entry, Vocabulary, parse_vocabulary
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete, whole_number
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.metadata_words import (
    OtherwiseChangedError,
    ask,
    file_problem,
    mark,
    metadata_of,
    sentences,
    some_names,
)
from harvester.ui.routes_sets import card_of, name_of, name_problem, note_in, own_set
from harvester.ui.routes_vocabularies import copy_name, pasted
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.set_lists import NEW_LIST, ListPlace, list_values
from harvester.ui.set_reports import Reports, left_out
from harvester.ui.source_page import sources_for_set
from harvester.ui.templating import render

router = APIRouter()

TYPES: Final[tuple[FieldType, ...]] = (
    *("text", "long_text", "vocabulary", "boolean", "date", "datetime", "time"),
    *("number", "integer", "url", "object"),
)
assert set(TYPES) == set(get_args(FieldType.__value__))  # noqa: S101 - in the order of use
PAGE_SOURCES: Final[tuple[str, ...]] = get_args(PageSource.__value__)
_ATTEMPTS: Final = 5  # when others save at the same time
# Texts `sets.note.<key>`: at the head of the page, beside the name of the set, and in the form.
_NOTES: Final = frozenset(
    {
        *("own", "own_again", "copied", "created", "imported", "taken"),
        *("field_removed", "extension_removed"),
    }
)
_NAME_NOTES: Final = frozenset({"named"})
_FIELD_NOTES: Final = frozenset({"saved", "added"})
_SWITCHES: Final = {"on": True, "off": False}
_STEPS: Final = {"up": -1, "down": 1}
_LIST: Final = "live-fields"  # the part with the list alone
_ROWS: Final = frozenset({_LIST, "live-parts"})  # and that with the parts of a field
_TABS: Final = frozenset({"list", "parts"})  # of the field, that an address can open
_NEW_GROUP: Final = "+new"  # no id begins with a plus


def _update(
    request: Request,
    set_id: int,
    change: Callable[[SetView], tuple[SetDefinition, str, str]],
    brings: Sequence[Vocabulary] = (),
) -> SetView:
    """Save what ``change`` makes of the set as it is now, so that nothing gets lost that somebody
    else has just saved. ``brings``: new lists for it. Returns the set before the change."""
    service = metadata_of(request)
    for left in reversed(range(_ATTEMPTS)):
        view = service.get_set(set_id)
        if view.builtin_key:
            raise BuiltinError
        try:
            service.save(set_id, *change(view), expected_edits=view.edits, brings=brings)
        except SetChangedError:
            if not left:
                raise
        else:
            return view
    raise AssertionError


def update_fields(
    request: Request,
    set_id: int,
    change: Callable[[SetDefinition], SetDefinition],
    brings: Sequence[Vocabulary] = (),
) -> SetView:
    return _update(
        request,
        set_id,
        lambda view: (change(view.definition), view.name, view.description),
        brings,
    )


# Where the editor is


def address_at(set_id: int, place: Place = (BASE,), open_: str = "") -> str:
    """The page with this field open, or with the fields of this place in sight. ``open_``: the
    extension whose fields the list shows, too."""
    query = {}
    if len(place) > 1:
        query["at"] = "/".join(place)
        if open_ and open_ != place[0]:
            query["open"] = open_
    elif place != (BASE,):
        query["open"] = place[0]
    return f"/metadata/sets/{set_id}{'?' if query else ''}{urlencode(query)}"


def _anchor(place: str) -> str:
    return f"field-{place.replace('/', '-')}"


def _noted(address: str, note: str) -> str:
    return f"{address}{'&' if '?' in address else '?'}note={note}"


@dataclass(frozen=True)
class Spot:
    """What the editor shows."""

    place: Place | None  # the field at the right; None: the set has none
    chosen: bool  # by the reader; else a narrow page shows the list alone
    open: str  # the extension whose fields the list shows, or empty

    def address(self, set_id: int) -> str:
        shown = self.place if self.chosen and self.place else (self.open or BASE,)
        return address_at(set_id, shown, self.open)


def spot_at(definition: SetDefinition, at: str = "", open_: str = "") -> Spot:
    """``at``: the place of a field, `PlaceGoneError` if there is none; empty: the first one."""
    place = tuple(at.split("/")) if at else None
    if place is not None:
        if len(place) < 2:
            raise PlaceGoneError
        field_at(definition, place)
        if place[0] != BASE:
            open_ = place[0]
    if all(one.key != open_ for one in definition.extensions):
        open_ = ""
    if place is not None:
        return Spot(place, True, open_)
    first = (BASE, definition.fields[0].key) if definition.fields else None
    return Spot(first, False, open_)


def _spot_of(definition: SetDefinition, form: Form) -> Spot:
    """Where the page was that has sent the form, as far as that is still there."""
    try:
        spot = spot_at(definition, form["at"], form["open"])
    except PlaceGoneError:
        return spot_at(definition, open_=form["open"])
    return Spot(spot.place, form["chosen"] == "yes", spot.open)


# The list


@dataclass(frozen=True)
class FieldRow:
    field: FieldDef
    at: str  # its place, for forms and addresses
    first: bool  # of its group
    last: bool
    seen: str = ""  # the mark of what is lost with it
    remove_text: str = ""  # what that means; empty: it cannot be removed


@dataclass(frozen=True)
class FieldGroup:
    id: str  # for the page
    title: str  # empty: the fields without a group
    rows: Sequence[FieldRow]
    group: Group | None = None
    first: bool = True  # of the groups there
    last: bool = True
    typed: Form | None = None  # names that are not saved, since somebody else has changed them

    @property
    def seen(self) -> str:
        """The mark of its names."""
        return mark(self.group.label.model_dump()) if self.group else ""

    @property
    def is_off(self) -> bool:
        return bool(self.rows) and not any(one.field.active for one in self.rows)


def field_groups(
    definition: SetDefinition,
    parent: Place,
    language: Language,
    users: Mapping[str, Sequence[str]] | None = None,
) -> list[FieldGroup]:
    """The fields as they are shown, those without a group at the end. A sub-field needs none.
    ``users``: the sources that fill a field, by its key; without them no field can be removed."""
    fields = fields_in(definition, parent)
    path = "/".join(parent)
    shown = groups_in(definition, parent) if len(parent) == 1 else []
    found = []
    for number, group in enumerate([*shown, None]):
        id_ = group.id if group else ""
        rows = [one for one in fields if len(parent) > 1 or one.group == id_]
        if rows or group:
            found.append(
                FieldGroup(
                    f"group-{_anchor(f'{path}/{id_}')}",
                    group.label.get(language) if group else "",
                    [
                        FieldRow(
                            one,
                            f"{path}/{one.key}",
                            place == 0,
                            place == len(rows) - 1,
                            seen_whole(one),
                            _consequence(language, (users or {}).get(one.key, []))
                            if users is not None
                            and (*parent, one.key) != (BASE, definition.type_field)
                            else "",
                        )
                        for place, one in enumerate(rows)
                    ],
                    group,
                    number == 0,
                    number == len(shown) - 1,
                )
            )
    return found


@dataclass(frozen=True)
class NewField:
    """What the row for a new field says after a mistake."""

    parent: str  # the place that the field is to be in
    form: Form
    problem: Problem


def list_choices(request: Request) -> list[tuple[str, str]]:
    """The keys of the lists for a field, with their names and sizes."""
    language = language_of(request)
    return [
        (NEW_LIST, translate(language, "field_form.new_list")),
        *(
            (
                one.vocabulary.key,
                f"{one.vocabulary.name.get(language)} ({len(one.vocabulary.entries)})",
            )
            for one in metadata_of(request).list_vocabularies()
        ),
    ]


def _shared_values(request: Request, view: SetView, spot: Spot) -> dict[str, Any]:
    """What every part of the editor needs."""
    return {
        "set_id": view.id,
        "editable": view.builtin_key is None,
        "spot": spot,
        "at": "/".join(spot.place or ()),
        "anchor": _anchor,
        "address_of": lambda at: address_at(view.id, tuple(at.split("/")), spot.open),
        "types_in": lambda parent: _types_in(tuple(parent.split("/"))),
        "vocabularies": list_choices(request),
        "origins": ORIGINS,
        "adding": None,
        "touched": "",
        "message": None,
        "said": "",
        "groups_changed": False,
        "marks": None,
    }


def _types_in(parent: Place) -> list[FieldType]:
    return [one for one in TYPES if one != "object" or len(parent) <= MAX_LEVELS]


def _list_values(request: Request, view: SetView, spot: Spot) -> dict[str, Any]:
    """What `_set_fields.html` needs."""
    definition, language = view.definition, language_of(request)
    opened = next((one for one in definition.extensions if one.key == spot.open), None)
    chooser = next((one for one in definition.fields if one.key == definition.type_field), None)
    users = _users_of_fields(request, view)
    return {
        "groups": field_groups(definition, (BASE,), language, users),
        "current": "/".join((spot.place or ())[:2]),  # a part belongs to the row of its field
        "extensions": definition.extensions,
        "opener": lambda key: address_at(
            view.id,
            spot.place if spot.chosen and spot.place and spot.place[0] in (BASE, key) else (key,),
            key,
        ),
        "closer": address_at(
            view.id,
            spot.place if spot.chosen and spot.place and spot.place[0] == BASE else (BASE,),
        ),
        "open_groups": field_groups(definition, (spot.open,), language, users) if opened else [],
        "open_seen": mark(opened.model_dump()) if opened else "",
        "open_remove_text": _extension_consequence(request, view, opened) if opened else "",
        "chooser": chooser.label.get(language) if chooser else "",
    }


def _users_of_fields(request: Request, view: SetView) -> dict[str, list[str]] | None:
    """Who fills which field; None for a template, where nobody can remove one."""
    return None if view.builtin_key else metadata_of(request).field_users(view.id)


def _parts_values(request: Request, view: SetView, place: Place) -> dict[str, Any]:
    """What `_set_parts.html` needs: the single details of a field that has some."""
    return {
        "parent": "/".join(place),
        "parts": field_groups(
            view.definition, place, language_of(request), None if view.builtin_key else {}
        ),
    }


# The page


def editor_page(
    request: Request,
    user: UserView,
    set_id: int,
    spot: Spot | None = None,
    *,
    form: Form | None = None,
    problem: Problem | None = None,
    changed: Sequence["Fact"] = (),
    adding: NewField | None = None,
    note: str | None = None,
    said: str = "",
    tab: str = "",
    values_of_list: Mapping[str, Any] | None = None,
) -> Response:
    """The page, or for htmx both panes. ``form``: what was entered for the field and could not be
    saved because of the ``problem``, and ``changed`` what somebody else has saved in between.
    ``values_of_list``: what a list says after its own form. ``said``: what has happened to the
    fields, and ``tab``: the part of the field that is to be open."""
    view = metadata_of(request).get_set(set_id)
    spot = spot or spot_at(view.definition)
    values = _shared_values(request, view, spot) | _list_values(request, view, spot)
    values |= _pane_values(request, view, spot, form, changed) | dict(values_of_list or {})
    if not tab and values_of_list and "list" in values_of_list:
        tab = "list"
    values |= {
        "adding": adding,
        "said": said,
        "tab": tab or _tab_in(request),
        "field_note": note,
        "wrong": problem,
        "return_to": spot.address(view.id),
    }
    if for_live_part(request):  # with the status of the problem it would not show the answer
        return render(request, "_set_editor.html", **values)
    of_list = values.get("list_problem") or values.get("list_add_problem")
    answer = problem or (adding.problem if adding else None) or of_list
    page_note = note_in(request, _NOTES) if answer is None else None
    return render(
        request,
        "set.html",
        problem=answer,
        page_note=page_note,
        template=_template_in(request, "of") if page_note == "own_again" else None,
        left_out=_left_out(request, view) if page_note == "taken" else "",
        **_head_values(request, user, view),
        **values,
    )


def _tab_in(request: Request) -> str:
    query = request.query_params
    if "list_text" in query or "list_page" in query:
        return "list"
    return tab if (tab := query.get("part", "")) in _TABS else ""


def _left_out(request: Request, view: SetView) -> str:
    reports: Reports = request.app.state.set_reports
    return left_out(language_of(request), reports.of(view.id))


def _template_in(request: Request, name: str) -> int | None:
    """The id of a template in the address."""
    wanted = whole_number(request.query_params.get(name, ""))
    sets = metadata_of(request).list_sets()
    return next((one.id for one in sets if one.builtin_key and one.id == wanted), None)


@router.get("/metadata/sets/{set_id}")
def one_set(request: Request, user: CurrentUser, set_id: RowId) -> Response:
    """``at``: the place of the field that is open; ``open``: an extension."""
    view, query = metadata_of(request).get_set(set_id), Form(request.query_params)
    try:
        spot = spot_at(view.definition, query["at"], query["open"])
    except PlaceGoneError:
        return _gone(request, user, set_id, query["open"])
    if for_live_part(request) and request.headers.get("hx-target") == _LIST:
        # The form at the right stays, also when it is only the first one.
        spot = Spot(spot.place, spot.chosen and query["chosen"] != "no", spot.open)
        values = _shared_values(request, view, spot) | _list_values(request, view, spot)
        return render(request, "_set_fields.html", **values)
    return editor_page(request, user, set_id, spot, note=note_in(request, _FIELD_NOTES))


def _gone(request: Request, user: UserView, set_id: int, open_: str = "") -> Response:
    """The set as it is now, for a field that somebody has just removed."""
    text = translate(language_of(request), "sets.place_gone")
    spot = spot_at(metadata_of(request).get_set(set_id).definition, open_=open_)
    return editor_page(request, user, set_id, spot, problem=Problem(409, text))


@router.get("/metadata/sets/{set_id}/field")
def old_field_page(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    """Where a field was before it stood beside the list. ``in``: where a new one belonged."""
    metadata_of(request).get_set(set_id)
    query = Form(request.query_params)
    return see_other(address_at(set_id, tuple((query["at"] or query["in"] or BASE).split("/"))))


@router.get("/metadata/sets/{set_id}/settings")
def old_settings_page(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    """Where the name was before it stood above the list."""
    metadata_of(request).get_set(set_id)
    return see_other(address_at(set_id))


@router.post("/metadata/sets/{set_id}/fields")
def change_fields(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """The buttons of the rows. ``shown`` is the place whose fields they are in."""
    parent = tuple(form["shown"].split("/"))
    names = (*_SWITCHES, *_STEPS, "copy", "take")
    name = next((one for one in names if form[one]), None)
    if name is None:
        return editor_page(request, user, set_id, problem=incomplete(request))
    place = tuple(form[name].split("/"))
    problem, said, touched = None, "", form[name]
    before: SetView | None = None

    def change(definition: SetDefinition) -> SetDefinition:
        nonlocal touched
        if name in _SWITCHES:
            return switch_field(definition, place, _SWITCHES[name])
        if name == "copy":
            label = copy_name(field_at(definition, place).label)
            definition, key = copy_field(definition, place, label)
            touched = "/".join((*place[:-1], key))
            return definition
        if name == "take":  # dropped somewhere else, before another one or at the end of a group
            *beside, before = form["before"].split("/")
            if before and tuple(beside) != place[:-1]:
                raise PlaceGoneError
            return place_field(definition, place, form["group"], before)
        return move_field(definition, place, _STEPS[name])

    try:
        if len(place) < 2:
            raise PlaceGoneError
        before = update_fields(request, set_id, change)
    except PlaceGoneError:
        problem = Problem(409, translate(language_of(request), "sets.place_gone"))
    except DefinitionError as error:
        problem = Problem(422, sentences(language_of(request), error.problems))
    if problem is None and name == "copy":
        said = translate(language_of(request), "sets.field_copied")
    view = metadata_of(request).get_set(set_id)
    spot = _spot_of(view.definition, form)
    if not form["at"]:  # a page from before, which says only what it shows
        spot = spot_at(view.definition, open_="" if parent[0] == BASE else parent[0])
    if not for_live_part(request):
        if problem is not None:
            return editor_page(request, user, set_id, spot, problem=problem)
        address = spot.address(set_id)
        if len(parent) > 1:
            address = f"{address_at(set_id, parent, spot.open)}&part=parts"
        return see_other(f"{address}#{quote(_anchor(touched))}")
    text = None if problem is None else problem.text
    return _rows(
        request,
        view,
        spot,
        parent,
        touched,
        message=text,
        said=said,
        regrouped=name == "take",
        **_marks_after(form, before, view, spot),
    )


def _marks_after(form: Form, before: SetView | None, now: SetView, spot: Spot) -> dict[str, Any]:
    if before is None or spot.place is None:
        return {}
    return renewed_marks(form, before.definition, now.definition, spot.place)


def _rows(
    request: Request,
    view: SetView,
    spot: Spot,
    parent: Place,
    touched: str = "",
    *,
    message: str | None = None,
    said: str = "",
    regrouped: bool = False,
    **more: Any,
) -> Response:
    """The list alone, or the parts of a field alone, for the button of a row in it."""
    values = _shared_values(request, view, spot)
    values |= {"touched": touched, "message": message, "said": said}
    if len(parent) == 1:
        values |= _list_values(request, view, spot) | more
        if regrouped and spot.place and len(spot.place) == 2:  # the form at the right has it, too
            group = field_at(view.definition, spot.place).group
            values["choices"] = _groups_for(view.definition, spot.place[:1], language_of(request))
            values["form"] = Form(group=group, group_was=group)
            values["groups_changed"] = True
        return render(request, "_set_fields.html", **values)
    try:
        values |= _parts_values(request, view, parent) | more
    except PlaceGoneError:
        values |= {"parent": "", "parts": []}
    return render(request, "_set_parts.html", **values)


# Groups


@router.post("/metadata/sets/{set_id}/groups")
def change_groups(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """``shown`` is the place whose groups these are. The button says what happens: a new group, or
    another name, place or end of one."""
    language = language_of(request)
    parent = tuple(form["shown"].split("/"))

    def named(words: Mapping[str, str]) -> Label:
        """Checked here, so that the message can say what is wrong."""
        label = validated(Label, words)
        if not label:
            raise DefinitionError([Mistake("label", "missing")])
        return label

    def change(definition: SetDefinition) -> SetDefinition:
        if form["add"]:
            title = named({language: form["new_group"]})
            return add_group(definition, title)[0]
        if id_ := form["rename"]:
            old = next((one.label for one in definition.groups if one.id == id_), None)
            if old is not None and form["seen"] != mark(old.model_dump()):
                raise OtherwiseChangedError
            label = {one: form[f"group_{one}"] for one in ("de", "en")}
            return rename_group(definition, id_, named(label))
        if id_ := form["remove"]:
            return remove_group(definition, id_)
        for name, step in _STEPS.items():
            if form[name]:
                return move_group(definition, parent, form[name], step)
        raise PlaceGoneError

    problem = None
    is_renamed = False  # by somebody else
    try:
        update_fields(request, set_id, change)
    except PlaceGoneError:
        problem = Problem(409, translate(language, "sets.place_gone"))
    except OtherwiseChangedError:
        is_renamed = True
    except DefinitionError as error:
        keys = {"missing": "group_missing", "too_many": "group_too_many"}
        key = keys.get(error.problems[0].code, "de_too_long")
        problem = Problem(422, translate(language, f"field_problem.{key}"))
    view = metadata_of(request).get_set(set_id)
    spot = _spot_of(view.definition, form)
    typed: dict[str, Any] = {}
    if is_renamed:
        names = {one.id: one.label.get(language) for one in view.definition.groups}
        name = names.get(form["rename"], "")
        problem = Problem(409, translate(language, "groups.changed", name=name))
        listed = _list_values(request, view, spot)
        typed = {
            part: [
                replace(one, typed=form) if one.group and one.group.id == form["rename"] else one
                for one in listed[part]
            ]
            for part in ("groups", "open_groups")
        }
    if not for_live_part(request):
        if problem is not None:
            return editor_page(request, user, set_id, spot, problem=problem, values_of_list=typed)
        return see_other(f"{spot.address(set_id)}#fields-title")
    text = None if problem is None else problem.text
    return _rows(request, view, spot, (BASE,), message=text, regrouped=True, **typed)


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
def drop_extension(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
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
        view = own_set(request, set_id)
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
            return_to=address_at(set_id, (key,)),
        )

    try:
        if form["sure"] != "yes":
            return question()
        try:
            update_fields(request, set_id, change)
        except OtherwiseChangedError:
            return question(changed=True)
    except PlaceGoneError:
        return _gone(request, user, set_id)
    return see_other(f"{_noted(address_at(set_id), 'extension_removed')}#extensions")


# Its name


def _head_values(
    request: Request,
    user: UserView,
    view: SetView,
    form: Form | None = None,
    problem: Problem | None = None,
) -> dict[str, Any]:
    """What `_set_head.html` needs."""
    is_own = view.builtin_key is None
    return {
        "view": view,
        "card": card_of(request, user, view),
        "other_sets": [
            (one.id, name_of(language_of(request), one), one.builtin_key is not None)
            for one in sorted(
                metadata_of(request).list_sets(), key=lambda one: one.builtin_key is not None
            )
            if one.id != view.id
        ],
        "waiting": sources_for_set(request, user, view.id) if is_own else [],
        "name_form": form or Form(name=view.name, description=view.description),
        "name_problem": problem,
        "renamed": False,
        "is_fresh_copy": request.query_params.get("note") in ("copied", "taken"),
        "name_note": note_in(request, _NAME_NOTES) if problem is None else None,
        "name_seen": mark(view.name, view.description),
    }


@router.post("/metadata/sets/{set_id}/settings")
def change_settings(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """Its name and description."""

    def change(view: SetView) -> tuple[SetDefinition, str, str]:
        if form["seen"] != mark(view.name, view.description):
            raise OtherwiseChangedError
        return view.definition, form["name"], form["description"]

    def again(problem: Problem | None) -> Response:
        view = own_set(request, set_id)
        values = _head_values(request, user, view, form if problem else None, problem)
        if for_live_part(request):
            values["name_note"] = None if problem else "named"
            values["renamed"] = problem is None
            return render(request, "_set_head.html", **values)
        spot = _spot_of(view.definition, form)
        values |= _shared_values(request, view, spot) | _list_values(request, view, spot)
        values |= _pane_values(request, view, spot)
        values |= {"field_note": None, "wrong": None, "page_note": None, "left_out": ""}
        values["tab"] = ""
        values["return_to"] = spot.address(set_id)
        return render(request, "set.html", problem=problem, **values)

    try:
        _update(request, set_id, change)
    except OtherwiseChangedError:
        name = own_set(request, set_id).name
        return again(Problem(409, translate(language_of(request), "sets.name_changed", name=name)))
    except MetadataInputError as error:
        return again(name_problem(request, error))
    if for_live_part(request):
        return again(None)
    spot = _spot_of(metadata_of(request).get_set(set_id).definition, form)
    return see_other(_noted(spot.address(set_id), "named"))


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
        Fact("examples", "; ".join(field.examples)),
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
        "examples": "\n".join(field.examples),
        "group": field.group,
        "group_was": field.group,
        "key": field.key,
        "pattern": field.pattern or "",
        "max_length": str(field.max_length or ""),
        "quote": "on" if field.quote else "",
    }
    several: list[tuple[str, str]] = [("origin", one) for one in field.origins]
    several += [("page_source", one) for one in field.page_sources]
    return Form.of([*values.items(), *several])


def _field_of(
    form: Form,
    old: FieldDef | None,
    definition: SetDefinition,
    parent: Place,
    language: Language,
    new_list: str = "",
) -> tuple[FieldDef, SetDefinition]:
    """The field that the form describes, and the definition with the group it may have brought.
    What a kind of value does not have is left out, whatever its hidden inputs say. ``new_list``:
    the key of the list that comes with it."""
    type_ = form["type"]
    label = {"de": form["label_de"], "en": form["label_en"]}
    data: dict[str, Any] = {} if old is None else old.model_dump()
    data |= {
        "label": label,
        "type": type_,
        "multiple": form["multiple"] == "on",
        "required": form["required"] == "on",
        "vocabulary": (new_list or form["vocabulary"] or None) if type_ == "vocabulary" else None,
        # Browsers send every line break as CR and LF.
        "instruction": {
            one: form[f"instruction_{one}"].replace("\r\n", "\n") for one in ("de", "en")
        },
        "examples": list(
            dict.fromkeys(one.strip() for one in form["examples"].splitlines() if one.strip())
        ),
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
        # The list at the left moves the field, too: only another choice here counts.
        if old is None or "group_was" not in form or form["group"] != form["group_was"]:
            data["group"] = "" if form["group"] == _NEW_GROUP else form["group"]
        if form["group"] == _NEW_GROUP:
            name = form["new_group"].strip()
            if not name:
                raise DefinitionError([Mistake("new_group", "missing")])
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
    "label": "",  # none at all: the one in the language of the reader
    "label.de": "label_de",
    "label.en": "label_en",
    "instruction.de": "instruction_de",
    "instruction.en": "instruction_en",
    "origins": "origin",
    "de": "new_group",
    "en": "new_group",
    "examples": "examples",
    **{one: one for one in ("key", "type", "vocabulary", "pattern", "max_length", "group")},
    "new_group": "new_group",
}


def _field_problem(request: Request, error: DefinitionError, path: str) -> Problem:
    """At its input, if the first mistake is one of the field at ``path``."""
    language = language_of(request)
    first = error.problems[0]
    part = first.path.removeprefix(path).lstrip(".")
    if part.startswith("examples."):
        part = "examples"
    if first.path.startswith(path) and part in _INPUTS:
        key = f"field_problem.{part.replace('.', '_')}_{first.code}"
        if key not in CATALOGUES[language]:
            key = f"definition_problem.{first.code}"
        return Problem(422, translate(language, key), _INPUTS[part] or f"label_{language}")
    if first.path == "type_field":
        return Problem(422, translate(language, "field_problem.chooser"))
    if first.code == "too_many":
        return Problem(422, translate(language, "field_problem.fields_too_many"))
    return Problem(422, sentences(language, error.problems))


def seen_field(field: FieldDef) -> str:
    """The mark of what the form changes. The list below it changes the parts, and the page of the
    set switches the field on and off and puts it into a group."""
    return mark(field.model_dump(exclude={"fields", "active", "group"}))


def seen_whole(field: FieldDef) -> str:
    """The mark of what is lost with the field, wherever it stands and also while it is off."""
    return mark(field.model_dump(exclude={"active", "group"}))


def renewed_marks(
    form: Form, before: SetDefinition, now: SetDefinition, place: Place
) -> dict[str, Any]:
    """What `_field_marks.html` needs after somebody has changed the parts or the list of the open
    field at ``place``: the marks of the field, so that the own change does not count as one of
    somebody else. If there was such a one before, the old marks stay and say so."""
    row = place[:2]
    try:
        if form["whole"] != seen_whole(field_at(before, row)):
            return {}
        field, whole = field_at(now, place), seen_whole(field_at(now, row))
    except PlaceGoneError:
        return {}
    return {
        "marks": {
            "whole": whole,
            "row": f"{_anchor('/'.join(row))}-seen",
            "field": seen_whole(field),
            "parts": mark(field.model_dump()["fields"]),
        }
    }


def _groups_for(definition: SetDefinition, parent: Place, language: Language) -> list[Group]:
    """Those of the fields beside it, and those that no field has."""
    here = {one.group for one in fields_in(definition, parent)}
    used = {one.group for _, one in definition.walk()}
    groups = [one for one in definition.groups if one.id in here or one.id not in used]
    return sorted(groups, key=lambda one: one.id not in here)


def _pane_values(
    request: Request,
    view: SetView,
    spot: Spot,
    form: Form | None = None,
    changed: Sequence[Fact] = (),
) -> dict[str, Any]:
    """What `_field_pane.html` needs: the form of the field at ``spot``."""
    values: dict[str, Any] = {"field": None}
    if spot.place is None:
        return values
    language, definition, place = language_of(request), view.definition, spot.place
    field, parent = field_at(definition, place), place[:-1]
    vocabularies = metadata_of(request).list_vocabularies()
    known = [one for one in vocabularies if one.vocabulary.key == field.vocabulary]
    parents = [place[:end] for end in range(2, len(place))]
    action = f"/metadata/sets/{view.id}/field?{urlencode({'at': '/'.join(place)})}"
    if field.type == "object":
        values |= _parts_values(request, view, place)
    if field.type == "vocabulary":
        query = Form(request.query_params)
        at = ListPlace(query["list_text"], whole_number(query["list_page"]) or 1)
        values |= list_values(request, view, place, field, language, at)
    return values | {
        "field": field,
        "facts": _facts(field, definition, vocabularies, language),
        "known_list": known[0] if known else None,
        "form": form or _field_form(field),
        "is_unsaved": form is not None,
        "seen": seen_field(field),
        "seen_parts": mark(field.model_dump()["fields"]),
        "seen_whole": seen_whole(field),
        "whole": seen_whole(field_at(definition, place[:2])),
        "users": _field_users(request, view, place),
        "remove_text": _field_consequence(request, view, place),
        "changed": changed,
        "types": _types_in(parent),
        "page_sources": PAGE_SOURCES,
        "choices": _groups_for(definition, parent, language) if len(parent) == 1 else [],
        "is_part": len(parent) > 1,
        "parents": [
            (address_at(view.id, one, spot.open), field_at(definition, one).label.get(language))
            for one in parents
        ],
        "to_list": address_at(view.id, (spot.open or BASE,)),
        "chooses": place == (BASE, definition.type_field),
        "action": action,
        "remove_action": action.replace("/field?", "/field/remove?"),
    }


def _place(request: Request, name: str) -> Place:
    place = tuple(request.query_params.get(name, "").split("/"))
    if name == "at" and len(place) < 2:
        raise PlaceGoneError
    return place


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
def save_field(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """``at``: the place of a field; ``in``: where a new one belongs, of which a name and a type
    are enough. It is open afterwards."""
    language = language_of(request)
    is_new = "in" in request.query_params
    new_list: Vocabulary | None = None
    tab = "basis" if is_new else ""
    path = ""  # of the field; also while its mistakes are found before it is in the definition
    key = ""

    def change(definition: SetDefinition) -> SetDefinition:
        nonlocal path, key, tab
        path = ""
        old = None if is_new else field_at(definition, place)
        if old is not None:
            # With another type the parts get lost, so they count, too.
            loses_parts = old.type == "object" != form["type"]
            parts = mark(old.model_dump()["fields"]) if loses_parts else form["seen_parts"]
            if (form["seen"], form["seen_parts"]) != (seen_field(old), parts):
                raise OtherwiseChangedError
        list_key = new_list.key if new_list else ""
        field, definition = _field_of(form, old, definition, parent, language, list_key)
        key = field.key
        if field.type == "object" and (old is None or old.type != "object"):
            tab = "parts"  # what is still to be said about it
        if old is None:
            path = f"{path_in(definition, parent)}.{len(fields_in(definition, parent))}"
            return add_field(definition, parent, field)
        path = path_of(definition, place)
        return replace_field(definition, place, field)

    def again(problem: Problem, changed: Sequence[Fact] = ()) -> Response:
        definition = own_set(request, set_id).definition
        if is_new:
            typed = form
            if form["group"] and all(
                one.id != form["group"] for one in groups_in(definition, parent)
            ):  # its line is gone: what is typed goes into the one without a group
                typed = Form(form, group="")
                if all(one.id != form["group"] for one in definition.groups):
                    problem = Problem(409, translate(language, "sets.place_gone"))
            spot, adding = _spot_of(definition, form), NewField("/".join(parent), typed, problem)
            return editor_page(request, user, set_id, spot, adding=adding)
        spot = spot_at(definition, "/".join(place), form["open"])
        return editor_page(request, user, set_id, spot, form=form, problem=problem, changed=changed)

    try:
        place = _place(request, "in" if is_new else "at")
        parent = place if is_new else place[:-1]
        try:
            new_list = _new_list(form)
            has_bars = new_list is not None and has_only_bars(*pasted(form["new_values"]))
        except (DefinitionError, MetadataFileError) as error:
            return again(file_problem(request, error, "new_values"))
        try:
            update_fields(request, set_id, change, [new_list] if new_list else [])
        except OtherwiseChangedError:
            changed = _differences(request, set_id, place, form)
            return again(Problem(409, translate(language, "field_form.changed")), changed)
        except DefinitionError as error:
            return again(_field_problem(request, error, path))
        saved, note = (*parent, key), "added" if is_new else "saved"
        if new_list:
            tab = "list"
        if not for_live_part(request):
            address = address_at(set_id, saved, form["open"])
            more = f"&part={tab}" if tab in _TABS else ""
            more += "&bars=only" if has_bars else ""
            return see_other(_noted(f"{address}{more}", note))
        now = metadata_of(request).get_set(set_id).definition
        spot = spot_at(now, "/".join(saved), form["open"])
    except PlaceGoneError:
        return _gone(request, user, set_id, form["open"])
    bars = {"list_bars": has_bars}
    return editor_page(request, user, set_id, spot, note=note, tab=tab, values_of_list=bars)


def _new_list(form: Form) -> Vocabulary | None:
    """The list that the field brings along, with the name of the field."""
    if (form["type"], form["vocabulary"]) != ("vocabulary", NEW_LIST):
        return None
    name = Label.model_construct(de=form["label_de"].strip(), en=form["label_en"].strip())
    if not name:
        return None  # which is said at the field
    text = form["new_values"]
    entries = read_entries(*pasted(text)) if text.strip() else []
    return new_list_for(name, entries)


def new_list_for(name: Label, entries: Sequence[Entry], *, closed: bool = True) -> Vocabulary:
    """Its real key comes when it is saved, and this one means no other list until then."""
    key = f"new:{secrets.token_hex(16)}"
    vocabulary = Vocabulary.model_construct(
        key=key, name=name, closed=closed, entries=tuple(entries)
    )
    return parse_vocabulary(vocabulary)


def _field_users(request: Request, view: SetView, place: Place) -> str:
    """The names of the sources that fill the field, in words. Only a whole field can be filled."""
    names = _users(request, view, [place[-1]]) if len(place) == 2 and not view.builtin_key else []
    return _filled_by(language_of(request), names)


def _filled_by(language: Language, names: Sequence[str]) -> str:
    if not names:
        return ""
    return translate(language, "field_form.users", names=some_names(language, names))


def _field_consequence(request: Request, view: SetView, place: Place) -> str:
    names = _users(request, view, [place[-1]]) if len(place) == 2 and not view.builtin_key else []
    return _consequence(language_of(request), names)


def _consequence(language: Language, names: Sequence[str]) -> str:
    """What is lost with a field that the sources with these ``names`` fill."""
    text = translate(language, "field_form.remove_text")
    return f"{text} {_filled_by(language, names)}".rstrip()


@router.post("/metadata/sets/{set_id}/field/remove")
def drop_field(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    language = language_of(request)

    def change(definition: SetDefinition) -> SetDefinition:
        if form["seen"] != seen_whole(field_at(definition, place)):
            raise OtherwiseChangedError
        return remove_field(definition, place)

    def question(*, changed: bool = False) -> Response:
        view = own_set(request, set_id)
        field = field_at(view.definition, place)
        address = address_at(set_id, place)
        return ask(
            request,
            changed=changed,
            question=translate(language, "source.remove_title", name=field.label.get(language)),
            consequence=_field_consequence(request, view, place),
            yes=translate(language, "field_form.remove"),
            action=address.replace("?", "/field/remove?"),
            kept={"seen": seen_whole(field)},
            return_to=address,
        )

    before: SetView | None = None

    def in_place(text: str = "", *, said: str = "") -> Response:
        """The answer to a button of the open page: the rows it is in, or both panes."""
        now = metadata_of(request).get_set(set_id)
        if request.headers.get("hx-target") in _ROWS:
            spot = _spot_of(now.definition, form)
            marks = _marks_after(form, before, now, spot)
            return _rows(request, now, spot, place[:-1], message=text or None, said=said, **marks)
        if text:
            spot = _spot_of(now.definition, Form(at="/".join(place), open=form["open"]))
            return editor_page(request, user, set_id, spot, problem=Problem(409, text))
        if len(place) == 2:
            spot = spot_at(now.definition, open_=place[0] if place[0] != BASE else form["open"])
            return editor_page(request, user, set_id, spot, said=said)
        spot = spot_at(now.definition, "/".join(place[:-1]), form["open"])
        return editor_page(request, user, set_id, spot, said=said, tab="parts")

    view, is_live = own_set(request, set_id), for_live_part(request)
    try:
        place = _place(request, "at")
        try:
            field_at(view.definition, place)
        except PlaceGoneError:
            if is_live:
                return in_place(translate(language, "sets.place_gone"))
            raise
        if form["sure"] != "yes":
            return question()
        try:
            before = update_fields(request, set_id, change)
        except OtherwiseChangedError:
            if is_live:
                return in_place(translate(language, "sets.changed_remove"))
            return question(changed=True)
    except PlaceGoneError:
        return _gone(request, user, set_id)
    except DefinitionError as error:
        path = path_of(view.definition, place)
        problem = _field_problem(request, error, path)
        if len(place) > 2 and len(fields_in(view.definition, place[:-1])) == 1:
            problem = Problem(422, translate(language, "field_problem.last_part"))
        if is_live:
            return in_place(problem.text)
        spot = spot_at(view.definition, "/".join(place))
        return editor_page(request, user, set_id, spot, problem=problem)
    if is_live:
        return in_place(said=translate(language, "sets.note.field_removed"))
    part = "&part=parts" if len(place) > 2 else ""
    return see_other(_noted(f"{address_at(set_id, place[:-1])}{part}", "field_removed"))

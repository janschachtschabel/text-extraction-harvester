"""The editor of a metadata set: its fields at the left, the form of one of them at the right, and
above them the name of the set.

Every address and every form works without a script and shows the whole page. Asked by htmx the
answer is only what has to be new: both panes, the list, or the parts of a field. So whatever
somebody has typed in the other pane stays.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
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
    MetadataInputError,
    SetChangedError,
)
from harvester.metadata.errors import (
    Problem as Mistake,
)
from harvester.metadata.service import SetView, VocabularyView
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete, whole_number
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.metadata_words import (
    OtherwiseChangedError,
    ask,
    mark,
    metadata_of,
    sentences,
    some_names,
)
from harvester.ui.routes_sets import card_of, name_problem, note_in, own_set
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import sources_of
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
    {"own", "own_again", "copied", "created", "imported", "field_removed", "extension_removed"}
)
_NAME_NOTES: Final = frozenset({"named"})
_FIELD_NOTES: Final = frozenset({"saved", "added"})
_SWITCHES: Final = {"on": True, "off": False}
_STEPS: Final = {"up": -1, "down": 1}
_MOST_WAITING: Final = 3  # sources on their way that are offered the set
_LIST: Final = "live-fields"  # the part with the list alone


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


# Where the editor is


def _address(set_id: int, place: Place = (BASE,), open_: str = "") -> str:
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
        return _address(set_id, shown, self.open)


def _spot(definition: SetDefinition, at: str = "", open_: str = "") -> Spot:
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
        spot = _spot(definition, form["at"], form["open"])
    except PlaceGoneError:
        return _spot(definition, open_=form["open"])
    return Spot(spot.place, form["chosen"] == "yes", spot.open)


# The list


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


@dataclass(frozen=True)
class NewField:
    """What the row for a new field says after a mistake."""

    parent: str  # the place that the field is to be in
    form: Form
    problem: Problem


def _shared_values(request: Request, view: SetView, spot: Spot) -> dict[str, Any]:
    """What every part of the editor needs."""
    language = language_of(request)
    vocabularies = metadata_of(request).list_vocabularies()
    return {
        "set_id": view.id,
        "editable": view.builtin_key is None,
        "spot": spot,
        "at": "/".join(spot.place or ()),
        "anchor": _anchor,
        "address_of": lambda at: _address(view.id, tuple(at.split("/")), spot.open),
        "types_in": lambda parent: _types_in(tuple(parent.split("/"))),
        "vocabularies": [
            (
                one.vocabulary.key,
                f"{one.vocabulary.name.get(language)} ({len(one.vocabulary.entries)})",
            )
            for one in vocabularies
        ],
        "origins": ORIGINS,
        "adding": None,
        "touched": "",
        "message": None,
    }


def _types_in(parent: Place) -> list[FieldType]:
    return [one for one in TYPES if one != "object" or len(parent) <= MAX_LEVELS]


def _list_values(request: Request, view: SetView, spot: Spot) -> dict[str, Any]:
    """What `_set_fields.html` needs."""
    definition, language = view.definition, language_of(request)
    opened = next((one for one in definition.extensions if one.key == spot.open), None)
    chooser = next((one for one in definition.fields if one.key == definition.type_field), None)
    return {
        "groups": field_groups(definition, (BASE,), language),
        "current": "/".join((spot.place or ())[:2]),  # a part belongs to the row of its field
        "extensions": definition.extensions,
        "opener": lambda key: _address(
            view.id,
            spot.place if spot.chosen and spot.place and spot.place[0] in (BASE, key) else (key,),
            key,
        ),
        "closer": _address(
            view.id,
            spot.place if spot.chosen and spot.place and spot.place[0] == BASE else (BASE,),
        ),
        "open_groups": field_groups(definition, (spot.open,), language) if opened else [],
        "open_seen": mark(opened.model_dump()) if opened else "",
        "open_remove_text": _extension_consequence(request, view, opened) if opened else "",
        "chooser": chooser.label.get(language) if chooser else "",
    }


def _parts_values(request: Request, view: SetView, place: Place) -> dict[str, Any]:
    """What `_set_parts.html` needs: the single details of a field that has some."""
    return {
        "parent": "/".join(place),
        "parts": field_groups(view.definition, place, language_of(request)),
    }


# The page


def _editor(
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
) -> Response:
    """The page, or for htmx both panes. ``form``: what was entered for the field and could not be
    saved because of the ``problem``, and ``changed`` what somebody else has saved in between."""
    view = metadata_of(request).get_set(set_id)
    spot = spot or _spot(view.definition)
    values = _shared_values(request, view, spot) | _list_values(request, view, spot)
    values |= _pane_values(request, view, spot, form, changed)
    values |= {
        "adding": adding,
        "field_note": note,
        "wrong": problem,
        "return_to": spot.address(view.id),
    }
    if for_live_part(request):  # with the status of the problem it would not show the answer
        return render(request, "_set_editor.html", **values)
    answer = problem or (adding.problem if adding else None)
    page_note = note_in(request, _NOTES) if answer is None else None
    return render(
        request,
        "set.html",
        problem=answer,
        page_note=page_note,
        template=_template_in(request, "of") if page_note == "own_again" else None,
        **_head_values(request, user, view),
        **values,
    )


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
        spot = _spot(view.definition, query["at"], query["open"])
    except PlaceGoneError:
        return _gone(request, user, set_id, query["open"])
    if for_live_part(request) and request.headers.get("hx-target") == _LIST:
        # The form at the right stays, also when it is only the first one.
        spot = Spot(spot.place, spot.chosen and query["chosen"] != "no", spot.open)
        values = _shared_values(request, view, spot) | _list_values(request, view, spot)
        return render(request, "_set_fields.html", **values)
    return _editor(request, user, set_id, spot, note=note_in(request, _FIELD_NOTES))


def _gone(request: Request, user: UserView, set_id: int, open_: str = "") -> Response:
    """The set as it is now, for a field that somebody has just removed."""
    text = translate(language_of(request), "sets.place_gone")
    spot = _spot(metadata_of(request).get_set(set_id).definition, open_=open_)
    return _editor(request, user, set_id, spot, problem=Problem(409, text))


@router.get("/metadata/sets/{set_id}/field")
def old_field_page(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    """Where a field was before it stood beside the list. ``in``: where a new one belonged."""
    metadata_of(request).get_set(set_id)
    query = Form(request.query_params)
    return see_other(_address(set_id, tuple((query["at"] or query["in"] or BASE).split("/"))))


@router.get("/metadata/sets/{set_id}/settings")
def old_settings_page(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    """Where the name was before it stood above the list."""
    metadata_of(request).get_set(set_id)
    return see_other(_address(set_id))


@router.post("/metadata/sets/{set_id}/fields")
def change_fields(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """The buttons of the rows. ``shown`` is the place whose fields they are in."""
    parent = tuple(form["shown"].split("/"))
    name = next((one for one in (*_SWITCHES, *_STEPS) if form[one]), None)
    if name is None:
        return _editor(request, user, set_id, problem=incomplete(request))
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
    view = metadata_of(request).get_set(set_id)
    spot = _spot_of(view.definition, form)
    if not form["at"]:  # a page from before, which says only what it shows
        spot = _spot(view.definition, open_="" if parent[0] == BASE else parent[0])
    if not for_live_part(request):
        if problem is not None:
            return _editor(request, user, set_id, spot, problem=problem)
        address = _address(set_id, parent, spot.open) if len(parent) > 1 else spot.address(set_id)
        return see_other(f"{address}#{quote(_anchor(form[name]))}")
    values = _shared_values(request, view, spot) | {
        "touched": form[name],
        "message": None if problem is None else problem.text,
    }
    if len(parent) == 1:
        return render(request, "_set_fields.html", **values | _list_values(request, view, spot))
    try:
        values |= _parts_values(request, view, parent)
    except PlaceGoneError:
        values |= {"parent": "", "parts": []}
    return render(request, "_set_parts.html", **values)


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
        return _gone(request, user, set_id)
    return see_other(f"{_noted(_address(set_id), 'extension_removed')}#extensions")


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
        "waiting": _waiting(request, user, view) if is_own else [],
        "name_form": form or Form(name=view.name, description=view.description),
        "name_problem": problem,
        "name_note": note_in(request, _NAME_NOTES) if problem is None else None,
        "name_seen": mark(view.name, view.description),
    }


def _waiting(request: Request, user: UserView, view: SetView) -> list[tuple[int, str]]:
    """The sources that are being set up and can take the set at once, the last ones first."""
    found = [
        one
        for one in sources_of(request).list_sources()
        if one.last_run is None
        and one.selected
        and one.source.removing_at is None
        and one.source.metadata_set_id != view.id
        and (user.role == "admin" or not one.source.contract)
    ]
    found.sort(key=lambda one: one.active_at, reverse=True)
    return [(one.source.id, one.source.name) for one in found[:_MOST_WAITING]]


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
            return render(request, "_set_head.html", **values)
        spot = _spot_of(view.definition, form)
        values |= _shared_values(request, view, spot) | _list_values(request, view, spot)
        values |= _pane_values(request, view, spot)
        values |= {"field_note": None, "wrong": None, "page_note": None}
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
    "label": "",  # none at all: the one in the language of the reader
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
        return Problem(422, translate(language, key), _INPUTS[part] or f"label_{language}")
    if first.path == "type_field":
        return Problem(422, translate(language, "field_problem.chooser"))
    if first.code == "too_many":
        return Problem(422, translate(language, "field_problem.fields_too_many"))
    return Problem(422, sentences(language, error.problems))


def _seen(field: FieldDef) -> str:
    """The mark of what the form changes. The list below it changes the parts, and the page of the
    set switches the field on and off."""
    return mark(field.model_dump(exclude={"fields", "active"}))


def _seen_whole(field: FieldDef) -> str:
    """The mark of what is lost with the field. It is there also while it is switched off."""
    return mark(field.model_dump(exclude={"active"}))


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
    return values | {
        "field": field,
        "facts": _facts(field, definition, vocabularies, language),
        "known_list": known[0] if known else None,
        "form": form or _field_form(field),
        "is_unsaved": form is not None,
        "seen": _seen(field),
        "seen_parts": mark(field.model_dump()["fields"]),
        "seen_whole": _seen_whole(field),
        "users": _field_users(request, view, place),
        "remove_text": _field_consequence(request, view, place),
        "changed": changed,
        "types": _types_in(parent),
        "page_sources": PAGE_SOURCES,
        "choices": _groups_for(definition, parent, language) if len(parent) == 1 else [],
        "is_part": len(parent) > 1,
        "parents": [
            (_address(view.id, one, spot.open), field_at(definition, one).label.get(language))
            for one in parents
        ],
        "to_list": _address(view.id, (spot.open or BASE,)),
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
        definition = own_set(request, set_id).definition
        if is_new:
            spot, adding = _spot_of(definition, form), NewField("/".join(parent), form, problem)
            return _editor(request, user, set_id, spot, adding=adding)
        spot = _spot(definition, "/".join(place), form["open"])
        return _editor(request, user, set_id, spot, form=form, problem=problem, changed=changed)

    try:
        place = _place(request, "in" if is_new else "at")
        parent = place if is_new else place[:-1]
        try:
            _update_fields(request, set_id, change)
        except OtherwiseChangedError:
            changed = _differences(request, set_id, place, form)
            return again(Problem(409, translate(language, "field_form.changed")), changed)
        except DefinitionError as error:
            return again(_field_problem(request, error, path))
        saved, note = (*parent, key), "added" if is_new else "saved"
        if not for_live_part(request):
            return see_other(_noted(_address(set_id, saved, form["open"]), note))
        now = metadata_of(request).get_set(set_id).definition
        spot = _spot(now, "/".join(saved), form["open"])
    except PlaceGoneError:
        return _gone(request, user, set_id, form["open"])
    return _editor(request, user, set_id, spot, note=note)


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
def drop_field(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    language = language_of(request)

    def change(definition: SetDefinition) -> SetDefinition:
        if form["seen"] != _seen_whole(field_at(definition, place)):
            raise OtherwiseChangedError
        return remove_field(definition, place)

    def question(*, changed: bool = False) -> Response:
        view = own_set(request, set_id)
        field = field_at(view.definition, place)
        address = _address(set_id, place)
        return ask(
            request,
            changed=changed,
            question=translate(language, "source.remove_title", name=field.label.get(language)),
            consequence=_field_consequence(request, view, place),
            yes=translate(language, "field_form.remove"),
            action=address.replace("?", "/field/remove?"),
            kept={"seen": _seen_whole(field)},
            return_to=address,
        )

    view = own_set(request, set_id)
    try:
        place = _place(request, "at")
        field_at(view.definition, place)
        if form["sure"] != "yes":
            return question()
        try:
            _update_fields(request, set_id, change)
        except OtherwiseChangedError:
            return question(changed=True)
    except PlaceGoneError:
        return _gone(request, user, set_id)
    except DefinitionError as error:
        path = path_of(view.definition, place)
        problem = _field_problem(request, error, path)
        if len(place) > 2 and len(fields_in(view.definition, place[:-1])) == 1:
            problem = Problem(422, translate(language, "field_problem.last_part"))
        spot = _spot(view.definition, "/".join(place))
        return _editor(request, user, set_id, spot, problem=problem)
    return see_other(_noted(_address(set_id, place[:-1]), "field_removed"))

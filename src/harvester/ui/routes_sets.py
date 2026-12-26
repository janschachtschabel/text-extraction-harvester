"""The metadata sets: the table of all of them, new ones, copies, and their end."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language, UserView
from harvester.metadata.definition import SetDefinition
from harvester.metadata.editing import PlaceGoneError, field_at
from harvester.metadata.errors import (
    BuiltinError,
    InUseError,
    MetadataInputError,
)
from harvester.metadata.service import SetView, offered
from harvester.sources.errors import AdminNeededError
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete
from harvester.ui.i18n import LANGUAGES, translate
from harvester.ui.lists import other_rows, pager_of, place_of, sheet_of
from harvester.ui.metadata_words import (
    ask,
    json_file,
    metadata_of,
    set_name,
    some_names,
)
from harvester.ui.proposal_cards import caller_of
from harvester.ui.session import AdminUser, CurrentUser, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

_MOST_USERS: Final = 3  # sources in a row of the table
_NOTES: Final = frozenset({"removed", "default", "hidden", "shown"})  # texts `sets.note.<key>`
_HIDDEN: Final = {"yes": True, "no": False}
_NAME_FIELDS: Final = {"description_too_long": "description"}  # the others belong to the name


def note_in(request: Request, notes: Collection[str]) -> str | None:
    note = request.query_params.get("note")
    return note if note in notes else None


def name_of(language: Language, view: SetView) -> str:
    return set_name(language, view.name) if view.builtin_key else view.name


def _description(language: Language, view: SetView) -> str:
    if view.builtin_key:
        return translate(language, f"set_template.{view.builtin_key}.text")
    return view.description


def own_set(request: Request, set_id: int) -> SetView:
    view = metadata_of(request).get_set(set_id)
    if view.builtin_key:
        raise BuiltinError
    return view


def name_problem(request: Request, error: MetadataInputError) -> Problem:
    text = translate(language_of(request), f"metadata_input.{error.problem}")
    return Problem(422, text, _NAME_FIELDS.get(error.problem, "name"))


# The list


@dataclass(frozen=True)
class SetCard:
    """A set in the words of the table, and of the head of its page."""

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
    remove_text: str  # what is lost with it; empty: nobody can delete it, or a source uses it
    is_locked: bool  # only admins could delete it


def card_of(request: Request, user: UserView, view: SetView) -> SetCard:
    language = language_of(request)
    is_locked = view.is_default and user.role != "admin"
    can_go = not (view.builtin_key or view.used_by or is_locked)
    fields = view.definition.fields
    return SetCard(
        view.id,
        name_of(language, view),
        _description(language, view),
        view.builtin_key is not None,
        sum(one.active for one in fields),
        sum(not one.active for one in fields),
        len(view.definition.extensions),
        some_names(language, view.used_by, _MOST_USERS),
        view.is_default,
        view.hidden,
        _removal(request, view) if can_go else "",
        is_locked,
    )


@router.get("/metadata")
def sets(request: Request, user: CurrentUser) -> Response:
    return _sets_page(request, user)


def _sets_page(request: Request, user: UserView, problem: Problem | None = None) -> Response:
    place = place_of(request, request.query_params)
    if elsewhere := other_rows(request, place, _sets_path(place.page)):
        return elsewhere
    found = metadata_of(request).list_sets()
    own = [one for one in found if one.builtin_key is None]
    sheet = sheet_of(own + [one for one in found if one.builtin_key], place)
    return render(
        request,
        "sets.html",
        sets=[card_of(request, user, one) for one in sheet.items],
        pager=pager_of(sheet, place.rows, _sets_path, card="sets"),
        note=note_in(request, _NOTES) if problem is None else None,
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
def hide_template(request: Request, admin: AdminUser, set_id: RowId, form: SentForm) -> Response:
    """Offer a template no more, or again."""
    hidden = _HIDDEN.get(form["hidden"])
    if hidden is None:
        return _sets_page(request, admin, incomplete(request))
    try:
        metadata_of(request).hide(set_id, hidden)
    except MetadataInputError as error:
        text = translate(language_of(request), f"metadata_input.{error.problem}")
        return _sets_page(request, admin, Problem(409, text))
    return see_other(f"/metadata?note={'hidden' if hidden else 'shown'}#set-{set_id}")


def new_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    language = language_of(request)
    templates = [one for one in offered(metadata_of(request).list_sets()) if one.builtin_key]
    return render(
        request,
        "set_new.html",
        form=form,
        problem=problem,
        templates=[
            (one.id, name_of(language, one), _description(language, one)) for one in templates
        ],
        has_ai=caller_of(request).state().ready,
        return_to="/metadata/new",
    )


@router.get("/metadata/new")
def new_set(request: Request, _user: CurrentUser) -> Response:
    return new_page(request, Form())


@router.post("/metadata/new")
def create_set(request: Request, user: CurrentUser, form: SentForm) -> Response:
    try:
        set_id = metadata_of(request).create(
            SetDefinition(), form["name"], form["description"], user.id
        )
    except MetadataInputError as error:
        return new_page(request, form, name_problem(request, error))
    return see_other(f"/metadata/sets/{set_id}?note=created")


def _copy(request: Request, user: UserView, set_id: int) -> int:
    """At once, under a name that can be changed later."""
    service, language = metadata_of(request), language_of(request)
    view, text = service.get_set(set_id), None
    if view.builtin_key is not None:
        text = translate(language, f"set_template.{view.builtin_key}.text")
    first = name_of(language, view)[:170]
    name = translate(language, "sets.copy_name", name=first)
    number = 2
    while True:
        try:
            return service.copy(set_id, name, user.id, text)
        except MetadataInputError as error:
            if error.problem != "name_taken":
                raise
            name = translate(language, "sets.copy_name_again", name=first, number=number)
            number += 1


@router.post("/metadata/sets/{set_id}/copy")
def copy_set(request: Request, user: CurrentUser, set_id: RowId) -> Response:
    return see_other(f"/metadata/sets/{_copy(request, user, set_id)}?note=copied")


def _copy_there_is(request: Request, user: UserView, template: SetView) -> SetView | None:
    """The user's last changed copy of a template. Only its name tells what it was made from: one
    that has got another name is a set of its own."""
    patterns = []
    for language in LANGUAGES:
        name = name_of(language, template)
        patterns.append(re.escape(translate(language, "sets.copy_name", name=name)))
        again = translate(language, "sets.copy_name_again", name=name, number="#")
        patterns.append(re.escape(again).replace(re.escape("#"), "[0-9]+"))
    copies = [
        one
        for one in metadata_of(request).list_sets()
        if one.builtin_key is None
        and one.created_by == user.id
        and re.fullmatch("|".join(patterns), one.name)
    ]
    return max(copies, key=lambda one: one.updated_at, default=None)


@router.post("/metadata/sets/{set_id}/edit")
def edit_set(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """A template cannot be changed, so the user gets a copy of it, but no second one. ``at`` and
    ``open``: what the page shows, which the copy shows then, too."""
    view = metadata_of(request).get_set(set_id)
    if view.builtin_key is None:
        return see_other(f"/metadata/sets/{set_id}")
    if known := _copy_there_is(request, user, view):
        query = {"note": "own_again", "of": str(set_id)}
    else:
        known = metadata_of(request).get_set(_copy(request, user, set_id))
        query = {"note": "own"}
    if any(one.key == form["open"] for one in known.definition.extensions):
        query["open"] = form["open"]
    place = tuple(form["at"].split("/"))
    try:
        if len(place) > 1 and field_at(known.definition, place):
            query["at"] = form["at"]
    except PlaceGoneError:
        pass  # the copy has lost it
    return see_other(f"/metadata/sets/{known.id}?{urlencode(query)}")


@router.get("/metadata/sets/{set_id}/file")
def set_file(request: Request, _user: CurrentUser, set_id: RowId) -> Response:
    service = metadata_of(request)
    name = name_of(language_of(request), service.get_set(set_id))
    return json_file(service.export_file(set_id), name)


# Its end


def _removal(request: Request, view: SetView) -> str:
    """What is lost with the set, and what new sources get if they have got this one so far."""
    language = language_of(request)
    text = translate(language, "sets.remove_text")
    if view.is_default:
        name = name_of(language, metadata_of(request).get_set(None))
        then = translate(language, "sets.remove_default", name=name)
        text = f"{text} {then}"
    return text


def _in_use(request: Request, view: SetView, back: str, status: int) -> Response:
    """The sources that have to choose another set first."""
    return render(
        request,
        "set_in_use.html",
        status_code=status,
        name=view.name,
        sources=metadata_of(request).users_of(view.id),
        return_to=back,
    )


@router.post("/metadata/sets/{set_id}/remove")
def remove_set(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    view, language = own_set(request, set_id), language_of(request)
    if view.is_default and user.role != "admin":
        raise AdminNeededError
    from_list = form["from"] == "list"
    back = "/metadata" if from_list else f"/metadata/sets/{set_id}"
    said_yes = form["sure"] == "yes"
    if view.used_by:
        return _in_use(request, view, back, 409 if said_yes else 200)
    became_default = view.is_default and not form["default"]  # since the question was asked
    if not said_yes or became_default:
        return ask(
            request,
            changed=said_yes,
            question=translate(language, "source.remove_title", name=view.name),
            consequence=_removal(request, view),
            kept={"default": "yes" if view.is_default else "", "from": "list" if from_list else ""},
            yes=translate(language, "source.remove_yes"),
            action=f"/metadata/sets/{set_id}/remove",
            return_to=back,
        )
    try:
        metadata_of(request).remove(set_id, user.id)
    except InUseError:  # in this moment
        return _in_use(request, view, back, 409)
    return see_other("/metadata?note=removed")

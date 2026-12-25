"""The list of values below its field: its entries are changed right there, beside what is typed for
the field and not saved yet."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Final
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language, UserView
from harvester.metadata.definition import FieldDef, Label, SetDefinition, validated
from harvester.metadata.editing import Place, PlaceGoneError, field_at, replace_field
from harvester.metadata.errors import DefinitionError, InUseError, MetadataFileError
from harvester.metadata.service import SetView, VocabularyView, loses_levels, read_entries
from harvester.metadata.vocabulary import MAX_ENTRIES, Entry
from harvester.ui.forms import Form, Problem, RowId, SentForm, SentUpload, whole_number
from harvester.ui.i18n import translate, translate_count
from harvester.ui.metadata_words import OtherwiseChangedError, file_problem, in_use, metadata_of
from harvester.ui.routes_set_editor import (
    address_at,
    editor_page,
    list_choices,
    new_list_for,
    seen_field,
    seen_whole,
    spot_at,
    update_fields,
)
from harvester.ui.routes_sets import own_set
from harvester.ui.routes_vocabularies import (
    copy_name,
    file_in,
    find_entry,
    not_yet_in,
    nothing_or_both,
    update_entries,
)
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.set_lists import (
    INPUTS,
    OTHER,
    ListPlace,
    Typed,
    entry_form,
    list_values,
    seen_row,
    undo_text,
)
from harvester.ui.templating import render

router = APIRouter()

_STEPS: Final = {"up": -1, "down": 1}
_COLUMNS: Final = ("old", "seen", *INPUTS)


def _place(request: Request) -> Place:
    place = tuple(request.query_params.get("at", "").split("/"))
    if len(place) < 2:
        raise PlaceGoneError
    return place


def _list_at(request: Request, view: SetView, place: Place) -> tuple[FieldDef, VocabularyView]:
    """`PlaceGoneError` if the field has no list any more."""
    field = field_at(view.definition, place)
    for one in metadata_of(request).list_vocabularies():
        if one.vocabulary.key == field.vocabulary:
            return field, one
    raise PlaceGoneError


def _answer(
    request: Request,
    user: UserView,
    set_id: int,
    place: Place,
    at: ListPlace,
    *,
    typed: Mapping[str, Typed] | None = None,
    is_copied: bool = False,
    **more: Any,
) -> Response:
    """The list as it is now: alone for htmx, else the whole page. ``more``: values of
    `list_values` that are not the usual ones."""
    view, language = metadata_of(request).get_set(set_id), language_of(request)
    field, _ = _list_at(request, view, place)
    values = list_values(request, view, place, field, language, at, typed) | more
    if not for_live_part(request):
        spot = spot_at(view.definition, "/".join(place))
        return editor_page(request, user, set_id, spot, values_of_list=values)
    values |= {
        "message": None,
        "set_id": set_id,
        "at": "/".join(place),
        "editable": view.builtin_key is None,
    }
    if is_copied:  # the form of the field has to know it, too
        values |= {
            "copied": True,
            "vocabularies": list_choices(request),
            "form": Form(vocabulary=field.vocabulary or ""),
            "wrong": None,
            "seen": seen_field(field),
            "seen_whole": seen_whole(field),
        }
    return render(request, "_set_list.html", **values)


def _gone(request: Request, user: UserView, set_id: int) -> Response:
    text = translate(language_of(request), "sets.place_gone")
    if for_live_part(request):
        return render(request, "_set_list.html", list=None, message=text)
    return editor_page(request, user, set_id, problem=Problem(409, text))


@router.get("/metadata/sets/{set_id}/list")
def shown_list(request: Request, user: CurrentUser, set_id: RowId) -> Response:
    """Another page of it, or what fits to a word."""
    query = Form(request.query_params)
    at = ListPlace(query["text"].strip()[:200], whole_number(query["page"]) or 1)
    try:
        place = _place(request)
        if not for_live_part(request):
            address = address_at(set_id, place)
            more = urlencode({"list_text": at.text, "list_page": at.page})
            return see_other(f"{address}&{more}#list")
        return _answer(request, user, set_id, place, at)
    except PlaceGoneError:
        return _gone(request, user, set_id)


def _rows_in(form: Form) -> list[dict[str, str]]:
    columns = [form.all(name) for name in _COLUMNS]
    if len({len(one) for one in columns}) != 1:
        return []  # no form of ours
    return [dict(zip(_COLUMNS, row, strict=True)) for row in zip(*columns, strict=True)]


def _entry_of(row: Typed, language: Language) -> Entry:
    """The same word in both languages is there once, so it goes along with the first one."""
    label = {language: row["label"].strip(), OTHER[language]: row["other"].strip()}
    return validated(
        Entry,
        {
            "value": row["value"].strip() or label["de"] or label["en"],
            "label": label,
            "synonyms": list(
                dict.fromkeys(one.strip() for one in row["synonyms"].splitlines() if one.strip())
            ),
        },
    )


def _entry_problem(language: Language, error: DefinitionError) -> str:
    first = error.problems[0]
    if first.code == "too_many":
        return translate(language, "metadata_file.too_many", most=MAX_ENTRIES)
    key = {"twice": "twice", "too_long": "too_long"}.get(first.code, "label_missing")
    return translate(language, f"entry_form.{key}")


@router.post("/metadata/sets/{set_id}/list")
def save_list(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """Every button saves the words that are typed, and then does what it says."""
    language = language_of(request)
    rows = _rows_in(form)
    at = ListPlace(form["text"].strip()[:200], whole_number(form["go"] or form["page"]) or 1)
    if form["text"] != form["text_was"]:
        at = replace(at, page=1)
    undo = None

    def change(entries: Sequence[Entry]) -> Sequence[Entry]:
        nonlocal undo
        found = list(entries)
        for row in rows:
            if seen_row(row) == row["seen"]:
                continue
            try:
                number = find_entry(entries, row["old"])
            except OtherwiseChangedError:
                continue  # somebody has deleted it
            if row["seen"] != seen_row(entry_form(entries[number], language)):
                raise OtherwiseChangedError
            found[number] = _entry_of(row, language)
        if form["remove"]:
            number = find_entry(entries, form["remove"])
            undo = undo_text(number, found.pop(number))
        if form["undo"]:
            number, entry = _undone(form["undo_entry"])
            found.insert(number, entry)
        for name, step in _STEPS.items():
            if form[name]:
                number = find_entry(entries, form[name])
                if 0 <= number + step < len(found):
                    found.insert(number + step, found.pop(number))
        return found

    def again(text: str) -> Response:
        typed = {row["old"]: row for row in rows}
        problem = Problem(422, text)
        return _answer(request, user, set_id, place, at, typed=typed, list_problem=problem)

    try:
        place = _place(request)
        _, known = _list_at(request, own_set(request, set_id), place)
        try:
            update_entries(request, known.id, change)
        except OtherwiseChangedError:
            return again(translate(language, "entry_form.changed"))
        except DefinitionError as error:
            return again(_entry_problem(language, error))
        except InUseError as error:
            return again(in_use(request, error, "entry_form.in_use").text)
        if not for_live_part(request) and undo is None:
            more = urlencode({"list_text": at.text, "list_page": at.page})
            return see_other(f"{address_at(set_id, place)}&{more}#list")
        said = translate(language, "sets.note.saved")
        if undo is not None:
            said = translate(language, "lists.note.entry_removed")
        return _answer(request, user, set_id, place, at, list_note=said, list_undo=undo)
    except PlaceGoneError:
        return _gone(request, user, set_id)


def _undone(text: str) -> tuple[int, Entry]:
    try:
        data = json.loads(text)
        number, entry = data["number"], data["entry"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise OtherwiseChangedError from None
    if type(number) is not int or number < 0:
        raise OtherwiseChangedError
    return number, validated(Entry, entry)


@router.post("/metadata/sets/{set_id}/list/upload")
def add_entries(request: Request, user: CurrentUser, set_id: RowId, upload: SentUpload) -> Response:
    """More entries, one in each line, or as a file or JSON of SkoHub."""
    form, language = upload.form, language_of(request)
    counts = {"added": 0, "known": 0}

    def change(old: Sequence[Entry]) -> Sequence[Entry]:
        if form["replace"] == "on":
            counts.update(added=len(entries), known=0)
            return entries
        added = not_yet_in(old, entries)
        counts.update(added=len(added), known=len(entries) - len(added))
        return (*old, *added)

    def again(problem: Problem) -> Response:
        first = ListPlace()
        return _answer(
            request, user, set_id, place, first, list_add_problem=problem, list_form=form
        )

    try:
        place = _place(request)
        _, known = _list_at(request, own_set(request, set_id), place)
        if problem := nothing_or_both(request, upload):
            return again(problem)
        try:
            file = file_in(upload)
            entries = read_entries(*file)
            if not entries:
                return again(Problem(422, translate(language, "metadata_file.no_entries"), "text"))
            update_entries(request, known.id, change)
        except InUseError as error:
            return again(in_use(request, error, "entry_form.in_use"))
        except (DefinitionError, MetadataFileError) as error:
            return again(file_problem(request, error, "text"))
        said = _counted(language, counts)
        levels = loses_levels(*file)
        # The new ones are at the end.
        last = ListPlace(page=1 if form["replace"] == "on" else MAX_ENTRIES)
        return _answer(request, user, set_id, place, last, list_note=said, list_levels=levels)
    except PlaceGoneError:
        return _gone(request, user, set_id)


def _counted(language: Language, counts: Mapping[str, int]) -> str:
    said = translate_count(language, "lists.added", counts["added"])
    if counts["known"]:
        said = f"{said} {translate_count(language, 'lists.known', counts['known'])}"
    return said


@router.post("/metadata/sets/{set_id}/list/copy")
def own_copy(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """A list of the package, or one that others use, as an own one for this field."""
    language = language_of(request)
    try:
        place = _place(request)
        _, known = _list_at(request, own_set(request, set_id), place)
        old = known.vocabulary
        name = validated(Label, copy_name(old.name))
        new = new_list_for(request, name, old.entries, closed=old.closed)

        def change(definition: SetDefinition) -> SetDefinition:
            field = field_at(definition, place)
            if field.vocabulary != old.key:
                raise PlaceGoneError
            changed = field.model_copy(update={"vocabulary": new.key})
            return replace_field(definition, place, changed)

        update_fields(request, set_id, change, [new])
        if not for_live_part(request):
            return see_other(f"{address_at(set_id, place)}#list")
        said = translate(language, "field_list.copied")
        at = ListPlace(form["text"].strip()[:200], whole_number(form["page"]) or 1)
        return _answer(request, user, set_id, place, at, list_note=said, is_copied=True)
    except PlaceGoneError:
        return _gone(request, user, set_id)

"""The list of values below its field: its entries are changed right there, beside what is typed for
the field and not saved yet."""

import json
from collections.abc import Sequence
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
from harvester.metadata.service import (
    SetView,
    VocabularyView,
    has_ids,
    has_only_bars,
    loses_levels,
    read_entries,
)
from harvester.metadata.vocabulary import MAX_ENTRIES, Entry, is_uri
from harvester.ui.forms import Form, Problem, RowId, SentForm, SentUpload, whole_number
from harvester.ui.i18n import translate
from harvester.ui.metadata_words import OtherwiseChangedError, file_problem, in_use, metadata_of
from harvester.ui.routes_set_editor import (
    address_at,
    editor_page,
    list_choices,
    new_list_for,
    renewed_marks,
    seen_field,
    seen_whole,
    spot_at,
    update_fields,
)
from harvester.ui.routes_sets import own_set
from harvester.ui.routes_vocabularies import (
    Counts,
    copy_name,
    counted,
    file_in,
    joined,
    nothing_or_both,
    replaced,
    update_list,
)
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.set_lists import (
    INPUTS,
    NOT_YET,
    OTHER,
    ListPlace,
    Typed,
    entry_form,
    is_typed,
    list_values,
    seen_row,
    shared_with,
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
    typed: Sequence[Typed] = (),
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


def _gone(request: Request, user: UserView, set_id: int, typed: str = "") -> Response:
    """``typed``: what has no place any more."""
    language = language_of(request)
    text = translate(language, "sets.place_gone")
    if words := " ".join(typed.split())[:500]:
        text = f"{text} {translate(language, 'field_list.not_saved', names=words)}"
    if for_live_part(request):
        return render(request, "_set_list.html", list=None, message=text, marks=None)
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
    columns = {name: form.all(name) for name in _COLUMNS}
    if not columns["uri"]:  # a page from before there were URIs, which are still in the values
        columns["uri"] = [""] * len(columns["old"])
    if len({len(one) for one in columns.values()}) != 1:
        return []  # no form of ours
    rows = [dict(zip(columns, row, strict=True)) for row in zip(*columns.values(), strict=True)]
    for row in rows:
        if is_uri(row["value"].strip()) and not row["uri"].strip():
            row |= {"value": "", "uri": row["value"]}
    return rows


def _entry_of(row: Typed, language: Language, old: Entry | None = None) -> Entry:
    """The same word in both languages is there once, so it goes along with the first one."""
    other = OTHER[language]
    label = {language: row["label"].strip(), other: row["other"].strip()}
    if old is not None and not label[other] and not old.label.model_dump()[language]:
        # The only word is that of the other language, and the reader has seen it as the name.
        label = {language: "", other: label[language]}
    value, uri = row["value"].strip(), row["uri"].strip()
    return validated(
        Entry,
        {
            "value": value or (uri if is_uri(uri) else label["de"] or label["en"]),
            "uri": uri,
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
    is_uri_wrong = first.code == "invalid" and first.path.endswith("uri")
    usual = "uri_invalid" if is_uri_wrong else "label_missing"
    key = {"twice": "twice", "too_long": "too_long"}.get(first.code, usual)
    return translate(language, f"entry_form.{key}")


class _ConflictError(Exception):
    """Somebody else has changed what the form is about; ``key`` is the text that says so."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _trimmed(row: Typed) -> dict[str, str]:
    """As it would be stored: a space at the end is no other word."""
    lines = "\n".join(one.strip() for one in row["synonyms"].splitlines() if one.strip())
    return {**{name: one.strip() for name, one in row.items()}, "synonyms": lines}


def _changed_rows(
    entries: Sequence[Entry], rows: Sequence[Typed], form: Form, language: Language
) -> dict[int, Typed]:
    """The rows that somebody has typed in, by the numbers of their entries. `_ConflictError` if
    one of these is another one by now, or the one that is to go."""
    numbers = {one.value: number for number, one in enumerate(entries)}
    found = {}
    conflicts = set()
    for row in rows:
        number, is_removed = numbers.get(row["old"]), row["old"] == form["remove"]
        if row["seen"] == NOT_YET or not (is_removed or is_typed(row)):
            continue
        if number is None:
            if not is_removed:
                conflicts.add("field_list.gone")
            continue
        now = seen_row(entry_form(entries[number], language))
        if row["seen"] != now and (is_removed or seen_row(_trimmed(row)) != now):
            conflicts.add("field_list.changed_remove" if is_removed else "entry_form.changed")
        elif not is_removed:
            found[number] = row
    if conflicts:
        raise _ConflictError(min(conflicts))  # one that is changed before one that is gone
    return found


def _with_changes(
    entries: Sequence[Entry], rows: Sequence[Typed], form: Form, language: Language
) -> tuple[list[Entry], str | None]:
    """What the form makes of the entries, and what brings back the one that it removes."""
    found, undo = list(entries), None
    for number, row in _changed_rows(entries, rows, form, language).items():
        found[number] = _entry_of(row, language, entries[number])
    numbers = {one.value: number for number, one in enumerate(entries)}
    if form["remove"] in numbers:
        number = numbers[form["remove"]]
        undo = undo_text(number, found.pop(number))
    if form["undo"]:
        number, entry = _undone(form["undo_entry"])
        found.insert(number, entry)
    for name, step in _STEPS.items():
        if form[name]:
            if form[name] not in numbers:
                raise _ConflictError("sets.place_gone")
            number = numbers[form[name]]
            if 0 <= number + step < len(found):
                found.insert(number + step, found.pop(number))
    new = [
        row for row in rows if row["seen"] == NOT_YET and any(row[one].strip() for one in INPUTS)
    ]
    return [*found, *(_entry_of(row, language) for row in new)], undo


@router.post("/metadata/sets/{set_id}/list")
def save_list(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """Every button saves the words that are typed, and then does what it says."""
    language = language_of(request)
    rows = [row for row in _rows_in(form) if row["seen"] != NOT_YET or row["old"] != form["drop"]]
    before = ListPlace(form["text_was"].strip()[:200], whole_number(form["page"]) or 1)
    at = ListPlace(form["text"].strip()[:200], whole_number(form["go"] or form["page"]) or 1)
    if form["text"] != form["text_was"]:
        at = replace(at, page=1)
    elif not form["go"] and any(row["seen"] == NOT_YET for row in rows):
        at = replace(at, page=MAX_ENTRIES)  # they are at the end now
    undo = None
    is_value_changed = False
    was_edits = form["edits"]

    def change(view: VocabularyView) -> tuple[Label, Sequence[Entry], bool]:
        nonlocal undo, was_edits, is_value_changed
        vocabulary = view.vocabulary
        found, undo = _with_changes(vocabulary.entries, rows, form, language)
        gone = {one.value for one in vocabulary.entries} - {one.value for one in found}
        is_value_changed = bool(gone - {form["remove"]})
        # Another try may meet another state than the first one.
        was_edits = "" if form["edits"] == str(view.edits) else form["edits"]
        return vocabulary.name, found, vocabulary.closed

    def again(problem: Problem, typed: Sequence[Typed]) -> Response:
        """Where the reader was, with everything that is typed and not saved."""
        return _answer(request, user, set_id, place, before, typed=typed, list_problem=problem)

    try:
        place = _place(request)
        _, known = _list_at(request, own_set(request, set_id), place)
        typed = [row for row in rows if is_typed(row)]
        if form["list"] != str(known.id):
            lost = [*typed, *_undone_row(form, language)]
            text = _other_list(language, known, lost)
            return again(Problem(409, text), [{**row, "seen": NOT_YET} for row in lost])
        try:
            update_list(request, known.id, change)
        except _ConflictError as error:
            return again(Problem(409, translate(language, error.key)), typed)
        except DefinitionError as error:
            return again(Problem(422, _entry_problem(language, error)), typed)
        except InUseError as error:
            return again(in_use(request, error, "entry_form.in_use"), typed)
        if not for_live_part(request) and undo is None:
            more = urlencode({"list_text": at.text, "list_page": at.page})
            return see_other(f"{address_at(set_id, place)}&{more}#list")
        key = "lists.note.entry_removed" if form["remove"] else "sets.note.saved"
        note = translate(language, key)
        if is_value_changed:
            note = f"{note} {translate(language, 'lists.values_changed')}"
        news: dict[str, Any] = {"list_note": note, "list_undo": undo}
        if was_edits:  # what others have saved in between nobody has decided to replace
            news["list_edits"] = was_edits
        return _answer(request, user, set_id, place, at, **news)
    except PlaceGoneError:
        return _gone(request, user, set_id, _words([row for row in rows if is_typed(row)]))


def _words(rows: Sequence[Typed]) -> str:
    return ", ".join(row["label"].strip() or row["value"].strip() for row in rows)


def _other_list(language: Language, now: VocabularyView, lost: Sequence[Typed]) -> str:
    """The field has got another list since the page was made."""
    text = translate(language, "field_list.other")
    if not lost:
        return text
    if now.builtin:  # which has no rows to type in
        more = translate(language, "field_list.not_saved", names=_words(lost))
    else:
        more = translate(language, "field_list.other_typed")
    return f"{text} {more}"


def _undone_row(form: Form, language: Language) -> list[Typed]:
    """The entry that somebody wants to bring back, as a row."""
    if not form["undo"]:
        return []
    entry = _undone(form["undo_entry"])[1]
    return [{"old": entry.value, "seen": NOT_YET, **entry_form(entry, language)}]


def _undone(text: str) -> tuple[int, Entry]:
    try:
        data = json.loads(text)
        number, entry = data["number"], validated(Entry, data["entry"])
    except (ValueError, KeyError, TypeError, RecursionError, DefinitionError):
        raise PlaceGoneError from None
    if type(number) is not int or number < 0:
        raise PlaceGoneError
    return number, entry


@router.post("/metadata/sets/{set_id}/list/upload")
def add_entries(request: Request, user: CurrentUser, set_id: RowId, upload: SentUpload) -> Response:
    """More entries, one in each line, or as a file or JSON of SkoHub."""
    form, language = upload.form, language_of(request)
    counts: Counts = {}

    def change(view: VocabularyView) -> tuple[Label, Sequence[Entry], bool]:
        vocabulary = view.vocabulary
        old, name, closed = vocabulary.entries, vocabulary.name, vocabulary.closed
        if form["replace"] == "on":
            if form["edits"] != str(view.edits):
                raise _ConflictError("field_list.replace_changed")
            found, new = replaced(old, entries, has_ids=ids)
        else:
            found, new = joined(old, entries, has_ids=ids)
        counts.update(new)
        return name, found, closed

    def conflict(key: str) -> Response:
        text = translate(language, key)
        if upload.name:  # no page can keep a file
            again_text = translate(language, "field_list.file_again")
            text = f"{text} {again_text}"
        return again(Problem(409, text, "text"))

    def again(problem: Problem) -> Response:
        first = ListPlace()
        return _answer(
            request, user, set_id, place, first, list_add_problem=problem, list_form=form
        )

    try:
        place = _place(request)
        _, known = _list_at(request, own_set(request, set_id), place)
        if form["list"] != str(known.id):
            return conflict("field_list.other_add")
        if problem := nothing_or_both(request, upload):
            return again(problem)
        try:
            file = file_in(upload)
            entries, ids = read_entries(*file), has_ids(*file)
            if not entries:
                return again(Problem(422, translate(language, "metadata_file.no_entries"), "text"))
            update_list(request, known.id, change)
        except _ConflictError as error:
            return conflict(error.key)
        except InUseError as error:
            return again(in_use(request, error, "entry_form.in_use"))
        except (DefinitionError, MetadataFileError) as error:
            return again(file_problem(request, error, "text"))
        said = counted(language, counts)
        news: dict[str, Any] = {
            "list_levels": loses_levels(*file),
            "list_bars": has_only_bars(*file),
        }
        # The new ones are at the end.
        last = ListPlace(page=1 if form["replace"] == "on" else MAX_ENTRIES)
        return _answer(request, user, set_id, place, last, list_note=said, **news)
    except PlaceGoneError:
        return _gone(request, user, set_id, form["text"])


@router.post("/metadata/sets/{set_id}/list/copy")
def own_copy(request: Request, user: CurrentUser, set_id: RowId, form: SentForm) -> Response:
    """A list of the package, or one that others use, as an own one for this field."""
    language = language_of(request)
    at = ListPlace(form["text"].strip()[:200], whole_number(form["page"]) or 1)
    renewed: dict[str, Any] = {}

    def shown(key: str, *, is_problem: bool = False) -> Response:
        """The list that the field has now."""
        text = translate(language, key)
        news: dict[str, Any] = {"list_note": text}
        if is_problem:
            news = {"list_problem": Problem(409, text)}
        field = field_at(metadata_of(request).get_set(set_id).definition, place)
        # The form of the field learns of its new list, unless it is older than that anyway.
        before = field.model_copy(update={"vocabulary": old_key})
        knows = old_key is not None and form["seen"] == seen_field(before)
        news |= renewed
        return _answer(request, user, set_id, place, at, is_copied=knows, **news)

    try:
        place = _place(request)
        view = own_set(request, set_id)
        _, known = _list_at(request, view, place)
        lists = {
            str(one.id): one.vocabulary.key for one in metadata_of(request).list_vocabularies()
        }
        old_key = lists.get(form["list"])
        others = shared_with(view, place, known, language)
        if not known.builtin and not any(others.values()):  # as after a second press
            if not for_live_part(request):
                return see_other(f"{address_at(set_id, place)}&part=list#list")
            return shown("field_list.own")
        if form["list"] != str(known.id):
            return shown("field_list.other", is_problem=True)
        old = known.vocabulary
        new = new_list_for(validated(Label, copy_name(old.name)), old.entries, closed=old.closed)

        def change(definition: SetDefinition) -> SetDefinition:
            field = field_at(definition, place)
            if field.vocabulary != old.key:
                raise OtherwiseChangedError
            changed = field.model_copy(update={"vocabulary": new.key})
            return replace_field(definition, place, changed)

        try:
            before = update_fields(request, set_id, change, [new]).definition
            now = metadata_of(request).get_set(set_id).definition
            renewed = renewed_marks(form, before, now, place)
        except OtherwiseChangedError:  # by another press just now, or by somebody else
            return shown("field_list.other", is_problem=True)
        if not for_live_part(request):
            return see_other(f"{address_at(set_id, place)}&part=list#list")
        return shown("field_list.copied")
    except PlaceGoneError:
        return _gone(request, user, set_id)

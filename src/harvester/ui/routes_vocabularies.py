"""The lists of values ("Auswahllisten") that the fields of a metadata set choose from."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.metadata.definition import Label
from harvester.metadata.errors import (
    BuiltinError,
    DefinitionError,
    InUseError,
    MetadataFileError,
    VocabularyChangedError,
)
from harvester.metadata.errors import Problem as MistakeAt
from harvester.metadata.service import (
    VocabularyView,
    loses_levels,
    names_itself,
    read_entries,
)
from harvester.metadata.vocabulary import MAX_ENTRIES, Entry, fold, is_uri
from harvester.ui.forms import (
    Form,
    Problem,
    RowId,
    SentForm,
    SentUpload,
    Upload,
    incomplete,
    whole_number,
)
from harvester.ui.i18n import translate, translate_count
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
    some_names,
)
from harvester.ui.session import CurrentUser, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

_ATTEMPTS: Final = 5  # when others save at the same time
_LIST_NOTES: Final = frozenset({"removed"})  # texts `lists.note.<key>`
_NOTES: Final = frozenset({"copied", "created", "saved", "entry_removed"})


def _note(request: Request, known: frozenset[str]) -> str | None:
    note = request.query_params.get("note")
    return note if note in known else None


@dataclass(frozen=True)
class ListRow:
    id: int
    name: str
    entries: int
    builtin: bool
    used_by: str


def _row(language: Language, view: VocabularyView) -> ListRow:
    vocabulary = view.vocabulary
    return ListRow(
        view.id,
        vocabulary.name.get(language),
        len(vocabulary.entries),
        view.builtin,
        some_names(language, view.used_by),
    )


def _lists_path(text: str, page: int) -> str:
    values: dict[str, str | int] = {"text": text} if text else {}
    if page > 1:
        values["page"] = page
    return f"/metadata/lists?{urlencode(values)}" if values else "/metadata/lists"


@router.get("/metadata/lists")
def lists(request: Request, _user: CurrentUser) -> Response:
    """The own ones are few. Those of the package are many, so they have a search and pages."""
    text = request.query_params.get("text", "").strip()[:200]
    place = place_of(request, request.query_params)
    if elsewhere := other_rows(request, place, _lists_path(text, place.page)):
        return elsewhere
    language = language_of(request)
    rows = [_row(language, one) for one in metadata_of(request).list_vocabularies()]
    rows.sort(key=lambda one: one.name.casefold())
    builtin = [one for one in rows if one.builtin and fold(text) in fold(one.name)]
    sheet = sheet_of(builtin, place)
    return render(
        request,
        "lists.html",
        own=[one for one in rows if not one.builtin],
        builtin=sheet,
        text=text,
        pager=pager_of(sheet, place.rows, lambda page: _lists_path(text, page), card="builtin"),
        note=_note(request, _LIST_NOTES),
    )


# A new one


def pasted(text: str) -> tuple[str, bytes]:
    """Lines or JSON as a file with a name that says which. A comma separates nothing in lines,
    since many names have one."""
    if text.lstrip()[:1] in ("{", "["):
        name = "pasted.json"
    else:
        name = "pasted.csv" if "\t" in text or ";" in text else "pasted.txt"
    return name, text.strip().encode("utf-8", "replace")


def file_in(upload: Upload) -> tuple[str, bytes]:
    return (upload.name, upload.content) if upload.name else pasted(upload.form["text"])


def joined(old: Sequence[Entry], new: Sequence[Entry]) -> tuple[list[Entry], dict[str, int]]:
    """The old entries, and behind them the new ones with a value that is not there yet, each
    once. A new one that only says the URI of an old one gives it that: how else would somebody
    who has the words get to the URIs? With the numbers of those that were ``added``, ``mapped``
    to a URI, and ``known``."""
    found = list(old)
    places = {fold(one.value): at for at, one in enumerate(old)}
    without: dict[str, set[int]] = {}
    for at, one in enumerate(old):
        for word in {fold(one.value), fold(one.label.de), fold(one.label.en)} - {""}:
            if not one.address:
                without.setdefault(word, set()).add(at)
    counts = dict.fromkeys(("added", "known", "mapped"), 0)
    for one in new:
        here = places.get(fold(one.value))
        if here is None and one.address == one.value:
            same = set.union(
                *(without.get(fold(word), set()) for word in (one.label.de, one.label.en))
            )
            here = same.pop() if len(same) == 1 else None
        if here is None:
            places[fold(one.value)] = len(found)
            found.append(one)
            counts["added"] += 1
        elif one.address and not found[here].address:
            found[here] = found[here].model_copy(update={"uri": one.address})
            counts["mapped"] += 1
        else:
            counts["known"] += 1
    return found, counts


def nothing_or_both(request: Request, upload: Upload) -> Problem | None:
    text = upload.form["text"].strip()
    if bool(text) == bool(upload.name):
        key = "text_and_file" if text else "list_empty"
        return Problem(422, translate(language_of(request), f"metadata_file.{key}"), "text")
    return None


def _new_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    return render(
        request, "list_new.html", form=form, problem=problem, return_to="/metadata/lists/new"
    )


@router.get("/metadata/lists/new")
def new_list(request: Request, _user: CurrentUser) -> Response:
    return _new_page(request, Form(closed="yes"))


@router.post("/metadata/lists/upload")
def create_list(request: Request, _user: CurrentUser, upload: SentUpload) -> Response:
    """A name is needed only for pasted entries: a file has one, and one of ours the settings."""
    form, service, language = upload.form, metadata_of(request), language_of(request)
    typed = form["name"].strip()
    name = Label.model_construct(de=typed) if language == "de" else Label.model_construct(en=typed)
    if problem := nothing_or_both(request, upload):
        return _new_page(request, form, problem)
    file = file_in(upload)
    try:
        if not name and not upload.name and not names_itself(*file):
            text = translate(language, "metadata_input.name_missing")
            return _new_page(request, form, Problem(422, text, "name"))
        if name:
            closed = form["closed"] != "no"
            list_id = service.create_vocabulary(name, read_entries(*file), closed=closed)
        else:
            list_id = service.import_vocabulary(*file)
        levels = loses_levels(*file)
    except DefinitionError as error:
        if error.problems[0].path.startswith("name"):
            text = translate(language, "metadata_input.name_invalid")
            return _new_page(request, form, Problem(422, text, "name"))
        return _new_page(
            request, form, file_problem(request, error, "file" if upload.name else "text")
        )
    except MetadataFileError as error:
        return _new_page(
            request, form, file_problem(request, error, "file" if upload.name else "text")
        )
    return see_other(f"/metadata/lists/{list_id}?note=created{'&levels=lost' if levels else ''}")


def copy_name(old: Label) -> Label:
    return Label(
        de=old.de and translate("de", "sets.copy_name", name=old.de[:250]),
        en=old.en and translate("en", "sets.copy_name", name=old.en[:250]),
    )


@router.post("/metadata/lists/{list_id}/copy")
def copy_list(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    service = metadata_of(request)
    name = copy_name(service.get_vocabulary(list_id).vocabulary.name)
    new = service.copy_vocabulary(list_id, name)
    return see_other(f"/metadata/lists/{new}?note=copied")


@router.get("/metadata/lists/{list_id}/file")
def list_file(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    service = metadata_of(request)
    name = service.get_vocabulary(list_id).vocabulary.name.get(language_of(request))
    return json_file(service.export_vocabulary(list_id), name)


# One list


def _address(list_id: int, text: str = "", page: int = 1, **more: str) -> str:
    values = {"text": text, "page": str(page) if page > 1 else ""} | more
    query = urlencode({name: value for name, value in values.items() if value})
    return f"/metadata/lists/{list_id}{'?' if query else ''}{query}"


@router.get("/metadata/lists/{list_id}")
def one_list(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    view, language = metadata_of(request).get_vocabulary(list_id), language_of(request)
    text = request.query_params.get("text", "").strip()[:200]
    wanted = fold(text)
    found = [
        one
        for one in view.vocabulary.entries
        if any(
            wanted in fold(word)
            for word in (one.label.de, one.label.en, one.value, one.uri, *one.synonyms)
        )
    ]
    place = place_of(request, request.query_params)
    if elsewhere := other_rows(request, place, _address(list_id, text, place.page)):
        return elsewhere
    sheet = sheet_of(found, place)

    def entry_address(entry: Entry) -> str:
        values = {"value": entry.value, "text": text, "page": sheet.page}
        return f"/metadata/lists/{list_id}/entry?{urlencode(values)}"

    news = {
        name: whole_number(request.query_params.get(name, "")) or 0
        for name in ("added", "mapped", "known")
    }
    return render(
        request,
        "list.html",
        view=view,
        row=_row(language, view),
        entries=sheet.items,
        found=sheet.total,
        text=text,
        pager=pager_of(
            sheet, place.rows, lambda page: _address(list_id, text, page), card="entries"
        ),
        entry_address=entry_address,
        has_uris=any(one.address for one in view.vocabulary.entries),
        has_codes=any(one.address != one.value for one in view.vocabulary.entries),
        note=_note(request, _NOTES),
        news=news if "added" in request.query_params else None,
        lost_levels=request.query_params.get("levels") == "lost",
        return_to=_address(list_id, text, sheet.page),
    )


def _own_list(request: Request, list_id: int) -> VocabularyView:
    view = metadata_of(request).get_vocabulary(list_id)
    if view.builtin:
        raise BuiltinError
    return view


def update_list(
    request: Request,
    list_id: int,
    change: Callable[[VocabularyView], tuple[Label, Sequence[Entry], bool]],
) -> None:
    """Save what ``change`` makes of the list as it is now, so that nothing gets lost that
    somebody else has just saved."""
    for left in reversed(range(_ATTEMPTS)):
        view = _own_list(request, list_id)
        name, entries, closed = change(view)
        try:
            metadata_of(request).save_vocabulary(
                list_id, name, entries, closed=closed, expected_edits=view.edits
            )
        except VocabularyChangedError:
            if not left:
                raise
        else:
            return


def update_entries(
    request: Request, list_id: int, change: Callable[[Sequence[Entry]], Sequence[Entry]]
) -> None:
    def of(view: VocabularyView) -> tuple[Label, Sequence[Entry], bool]:
        vocabulary = view.vocabulary
        return vocabulary.name, change(vocabulary.entries), vocabulary.closed

    update_list(request, list_id, of)


# Its name


def _seen(view: VocabularyView) -> str:
    return mark(view.vocabulary.name.model_dump(), view.vocabulary.closed)


def _settings_page(
    request: Request, view: VocabularyView, form: Form | None, problem: Problem | None = None
) -> Response:
    name = view.vocabulary.name
    closed = "yes" if view.vocabulary.closed else "no"
    return render(
        request,
        "list_settings.html",
        row=_row(language_of(request), view),
        form=form or Form(name_de=name.de, name_en=name.en, closed=closed),
        problem=problem,
        seen=_seen(view),
        return_to=f"/metadata/lists/{view.id}/settings",
    )


@router.get("/metadata/lists/{list_id}/settings")
def list_settings(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    return _settings_page(request, _own_list(request, list_id), None)


@router.post("/metadata/lists/{list_id}/settings")
def change_settings(
    request: Request, _user: CurrentUser, list_id: RowId, form: SentForm
) -> Response:
    language = language_of(request)

    def change(view: VocabularyView) -> tuple[Label, Sequence[Entry], bool]:
        if form["seen"] != _seen(view):
            raise OtherwiseChangedError
        name = Label.model_construct(de=form["name_de"].strip(), en=form["name_en"].strip())
        return name, view.vocabulary.entries, form["closed"] != "no"

    try:
        update_list(request, list_id, change)
    except OtherwiseChangedError:
        view = _own_list(request, list_id)
        rule = "closed" if view.vocabulary.closed else "open"
        text = translate(
            language,
            "lists.changed",
            name=view.vocabulary.name.get(language),
            rule=translate(language, f"list_form.{rule}"),
        )
        return _settings_page(request, view, form, Problem(409, text))
    except DefinitionError:
        filled = form["name_de"].strip() or form["name_en"].strip()
        key = "name_invalid" if filled else "name_missing"
        problem = Problem(422, translate(language, f"metadata_input.{key}"), "name_de")
        return _settings_page(request, _own_list(request, list_id), form, problem)
    return see_other(f"/metadata/lists/{list_id}?note=saved")


@router.post("/metadata/lists/{list_id}/remove")
def remove_list(request: Request, _user: CurrentUser, list_id: RowId, form: SentForm) -> Response:
    view, language = _own_list(request, list_id), language_of(request)
    if form["sure"] != "yes":
        name = view.vocabulary.name.get(language)
        return render(
            request,
            "confirm.html",
            question=translate(language, "source.remove_title", name=name),
            consequence=translate(language, "lists.remove_text"),
            yes=translate(language, "source.remove_yes"),
            action=f"/metadata/lists/{list_id}/remove",
            return_to=f"/metadata/lists/{list_id}/settings",
        )
    try:
        metadata_of(request).remove_vocabulary(list_id)
    except InUseError as error:
        return _settings_page(request, view, None, in_use(request, error, "lists.in_use"))
    return see_other("/metadata/lists?note=removed")


# Its entries


def find_entry(entries: Sequence[Entry], value: str) -> int:
    """`OtherwiseChangedError` if somebody has removed it."""
    for number, entry in enumerate(entries):
        if entry.value == value:
            return number
    raise OtherwiseChangedError


def _entry_page(
    request: Request,
    view: VocabularyView,
    entry: Entry | None,
    form: Form,
    problem: Problem | None = None,
    changed: Entry | None = None,
) -> Response:
    """``changed``: the entry as somebody else has saved it in between."""
    values = {"value": entry.value} if entry else {}
    place = {"text": form["text"], "page": form["page"]}
    page = whole_number(form["page"]) or 1
    base = f"/metadata/lists/{view.id}/entry"
    return render(
        request,
        "entry.html",
        row=_row(language_of(request), view),
        entry=entry,
        form=form,
        problem=problem,
        changed=changed,
        seen=mark(entry.model_dump()) if entry else "",
        is_uri_the_value=entry is not None and entry.address == entry.value,
        action=f"{base}?{urlencode(values)}" if entry else base,
        remove_action=f"{base}/remove?{urlencode(values | place)}",
        back=_address(view.id, form["text"], page),
        return_to=f"{base}?{urlencode(values | place)}",
    )


def _entry_form(entry: Entry) -> dict[str, str]:
    return {
        "label_de": entry.label.de,
        "label_en": entry.label.en,
        "value": entry.value,
        "uri": entry.uri,
        "synonyms": "\n".join(entry.synonyms),
    }


@router.get("/metadata/lists/{list_id}/entry")
def entry_page(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    """Without a ``value`` the form is that of a new one."""
    view, query = _own_list(request, list_id), request.query_params
    place = {"text": query.get("text", ""), "page": query.get("page", "")}
    if "value" not in query:
        return _entry_page(request, view, None, Form(place))
    try:
        entry = view.vocabulary.entries[find_entry(view.vocabulary.entries, query["value"])]
    except OtherwiseChangedError:
        return see_other(_address(list_id, place["text"]))
    return _entry_page(request, view, entry, Form(place | _entry_form(entry)))


def _entry_problem(request: Request, error: DefinitionError, form: Form) -> Problem:
    """The list was in order before, so all mistakes are those of this entry."""
    language, first = language_of(request), error.problems[0]
    if first.path == "entries" or first.code == "too_many":
        text = translate(language, "metadata_file.too_many", most=MAX_ENTRIES)
        return Problem(422, text)
    has_label = bool(form["label_de"].strip() or form["label_en"].strip())
    if has_label and first.code in ("invalid", "too_long") and first.path.endswith(".uri"):
        # The one input for both is called as what it changes.
        name = "uri" if form["uri"].strip() else "value"
        key = "uri_invalid" if first.code == "invalid" else "too_long"
        return Problem(422, translate(language, f"entry_form.{key}"), name)
    if first.code == "missing" or not has_label:
        return Problem(422, translate(language, "entry_form.label_missing"), "label_de")
    if first.code == "twice":
        field = "value" if form["value"].strip() else "label_de"
        return Problem(422, translate(language, "entry_form.twice"), field)
    return Problem(422, sentences(language, error.problems))


@router.post("/metadata/lists/{list_id}/entry")
def save_entry(request: Request, _user: CurrentUser, list_id: RowId, form: SentForm) -> Response:
    language = language_of(request)
    old_value = request.query_params.get("value")
    label = {"de": form["label_de"].strip(), "en": form["label_en"].strip()}
    word = label[language] or label["de"] or label["en"]
    value, uri = form["value"].strip(), form["uri"].strip()
    entry = Entry.model_construct(
        value=value or uri or label["de"] or label["en"],
        uri=uri,
        label=Label.model_construct(de=label["de"], en=label["en"]),
        synonyms=tuple(
            dict.fromkeys(one.strip() for one in form["synonyms"].splitlines() if one.strip())
        ),
    )

    def change(entries: Sequence[Entry]) -> Sequence[Entry]:
        if old_value is None:
            return (*entries, entry)
        number = find_entry(entries, old_value)
        if form["seen"] != mark(entries[number].model_dump()):
            raise OtherwiseChangedError
        old = entries[number]
        if value and not uri and old.address == old.value and not is_uri(value):
            raise DefinitionError([MistakeAt(f"entries.{number}.uri", "invalid")])
        return (*entries[:number], entry, *entries[number + 1 :])

    try:
        update_entries(request, list_id, change)
    except (OtherwiseChangedError, DefinitionError, InUseError) as error:
        view = _own_list(request, list_id)
        entries = view.vocabulary.entries
        old = next((one for one in entries if one.value == old_value), None)
        if isinstance(error, DefinitionError):
            return _entry_page(request, view, old, form, _entry_problem(request, error, form))
        if isinstance(error, InUseError):
            problem = in_use(request, error, "entry_form.in_use")
            return _entry_page(request, view, old, form, problem)
        # Without the old one the form becomes that of a new one.
        text = translate(language, "entry_form.changed" if old else "entry_form.gone")
        return _entry_page(request, view, old, form, Problem(409, text), old)
    if old_value is None:  # it stands at the end, perhaps on another page
        return see_other(_address(list_id, word, note="saved"))
    page = whole_number(form["page"]) or 1
    return see_other(_address(list_id, form["text"], page, note="saved"))


@router.post("/metadata/lists/{list_id}/entry/remove")
def remove_entry(request: Request, _user: CurrentUser, list_id: RowId, form: SentForm) -> Response:
    language, query = language_of(request), request.query_params
    value, text = query.get("value", ""), query.get("text", "")
    page = whole_number(query.get("page", "")) or 1
    done = see_other(_address(list_id, text, page, note="entry_removed"))

    def change(entries: Sequence[Entry]) -> Sequence[Entry]:
        number = find_entry(entries, value)
        if form["sure"] != "yes" or form["seen"] != mark(entries[number].model_dump()):
            raise OtherwiseChangedError
        return (*entries[:number], *entries[number + 1 :])

    view = _own_list(request, list_id)
    try:
        update_entries(request, list_id, change)
    except OtherwiseChangedError:
        entries = _own_list(request, list_id).vocabulary.entries
        entry = next((one for one in entries if one.value == value), None)
        if entry is None:
            return done
        address = f"/metadata/lists/{list_id}/entry"
        return ask(
            request,
            changed=form["sure"] == "yes",
            question=translate(language, "source.remove_title", name=entry.label.get(language)),
            consequence=translate(language, "entry_form.remove_text"),
            yes=translate(language, "entry_form.remove"),
            action=f"{address}/remove?{query}",
            kept={"seen": mark(entry.model_dump())},
            return_to=f"{address}?{query}",
        )
    except InUseError as error:
        entry = view.vocabulary.entries[find_entry(view.vocabulary.entries, value)]
        form = Form({"text": text, "page": str(page)} | _entry_form(entry))
        return _entry_page(request, view, entry, form, in_use(request, error, "entry_form.in_use"))
    return done


def _more_page(
    request: Request, view: VocabularyView, form: Form, problem: Problem | None = None
) -> Response:
    return render(
        request,
        "list_more.html",
        row=_row(language_of(request), view),
        form=form,
        problem=problem,
        seen=str(view.edits),
        entries=len(view.vocabulary.entries),
        return_to=f"/metadata/lists/{view.id}/upload",
    )


@router.get("/metadata/lists/{list_id}/upload")
def more_entries(request: Request, _user: CurrentUser, list_id: RowId) -> Response:
    return _more_page(request, _own_list(request, list_id), Form(how="add"))


@router.post("/metadata/lists/{list_id}/upload")
def upload_entries(
    request: Request, _user: CurrentUser, list_id: RowId, upload: SentUpload
) -> Response:
    """Add the entries of a list, or put them in the place of the old ones, if these are still
    those that the user has seen."""
    view, form = _own_list(request, list_id), upload.form
    if form["how"] not in ("add", "replace"):
        return _more_page(request, view, Form(form, how="add"), incomplete(request))
    if problem := nothing_or_both(request, upload):
        return _more_page(request, view, form, problem)
    counts = {"added": 0, "known": 0, "mapped": 0}

    try:
        file = file_in(upload)
        entries = read_entries(*file)
        levels = loses_levels(*file)
        if not entries:
            text = translate(language_of(request), "metadata_file.no_entries")
            return _more_page(
                request, view, form, Problem(422, text, "file" if upload.name else "text")
            )

        def change(view: VocabularyView) -> tuple[Label, Sequence[Entry], bool]:
            old = view.vocabulary.entries
            name, closed = view.vocabulary.name, view.vocabulary.closed
            if form["how"] == "replace":
                if form["seen"] != str(view.edits):
                    raise OtherwiseChangedError
                counts["added"] = len(entries)
                return name, entries, closed
            found, new = joined(old, entries)
            counts.update(new)
            return name, found, closed

        update_list(request, list_id, change)
    except OtherwiseChangedError:
        view = _own_list(request, list_id)
        count = len(view.vocabulary.entries)
        text = translate_count(language_of(request), "lists.entries_changed", count)
        return _more_page(request, view, form, Problem(409, text))
    except InUseError as error:
        return _more_page(request, view, form, in_use(request, error, "entry_form.in_use"))
    except (DefinitionError, MetadataFileError) as error:
        field = "file" if upload.name else "text"
        return _more_page(request, view, form, file_problem(request, error, field))
    query = urlencode(counts | ({"levels": "lost"} if levels else {}))
    return see_other(f"/metadata/lists/{list_id}?{query}")

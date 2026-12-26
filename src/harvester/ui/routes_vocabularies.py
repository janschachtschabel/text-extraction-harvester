"""The lists of values ("Auswahllisten") that the fields of a metadata set choose from."""

from collections.abc import Callable, Mapping, Sequence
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
from harvester.metadata.service import (
    VocabularyView,
    has_ids,
    has_only_bars,
    has_uri_lines,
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
    same_uri,
    sentences,
    some_names,
    value_and_uri,
)
from harvester.ui.session import CurrentUser, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

_ATTEMPTS: Final = 5  # when others save at the same time
_LIST_NOTES: Final = frozenset({"removed"})  # texts `lists.note.<key>`
_NOTES: Final = frozenset({"copied", "created", "saved", "saved_value", "entry_removed"})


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
    since many names have one, nor does anything else where a line is ``word | URI``."""
    if text.lstrip()[:1] in ("{", "["):
        name = "pasted.json"
    else:
        is_table = ("\t" in text or ";" in text) and not has_uri_lines(text)
        name = "pasted.csv" if is_table else "pasted.txt"
    return name, text.strip().encode("utf-8", "replace")


def file_in(upload: Upload) -> tuple[str, bytes]:
    return (upload.name, upload.content) if upload.name else pasted(upload.form["text"])


def _lost_in(file: tuple[str, bytes]) -> dict[str, str]:
    """What the page of a list is to say about the file that it comes from."""
    levels = {"levels": "lost"} if loses_levels(*file) else {}
    return levels | ({"bars": "only"} if has_only_bars(*file) else {})


type Counts = dict[str, int]
_COUNTED: Final = ("added", "mapped", "corrected", "known", "kept", "values")


def _words_of(entry: Entry) -> set[str]:
    words = {entry.label.de, entry.label.en} | ({entry.value} if not is_uri(entry.value) else set())
    return {fold(one) for one in words} - {""}


class _Joining:
    """A list that gets more entries, and what is known of it."""

    def __init__(self, old: Sequence[Entry]) -> None:
        self.entries = list(old)
        self.counts: Counts = dict.fromkeys(_COUNTED, 0)
        self._values: dict[str, int] = {}
        self._addresses: dict[str, set[int]] = {}
        self._words: dict[str, set[int]] = {}
        for at, one in enumerate(old):
            self._learn(at, one)

    def _learn(self, at: int, entry: Entry) -> None:
        self._values[fold(entry.value)] = at
        if entry.address:
            self._addresses.setdefault(fold(entry.address), set()).add(at)
        for word in _words_of(entry):
            self._words.setdefault(word, set()).add(at)

    def place_of(self, new: Entry, *, is_named: bool, is_alone: bool) -> int | None:
        """The entry that means the same. ``is_named``: the new one has a value of its own, so
        another value is another entry; ``is_alone``: no other new one has its name with another
        address."""
        here = self._values.get(fold(new.value))
        if here is not None:
            return here
        same = self._addresses.get(fold(new.address), set()) if new.address else set()
        if is_named:
            return next((one for one in same if is_uri(self.entries[one].value)), None)
        called = set[int]().union(*(self._words.get(one, set()) for one in _words_of(new)))
        if same & called:
            return min(same & called)
        if len(called) == 1 and (is_alone or not new.address):
            return min(called)
        return min(same, default=None)

    def add(self, new: Entry) -> None:
        self._learn(len(self.entries), new)
        self.entries.append(new)
        self.counts["added"] += 1

    def meet(self, at: int, new: Entry) -> None:
        """Give the entry the address of the new one, if that has another one."""
        old = self.entries[at]
        if not new.address or fold(new.address) == fold(old.address):
            self.counts["known"] += 1
            return
        self.counts["corrected" if old.address else "mapped"] += 1
        if old.address:
            self._addresses[fold(old.address)].discard(at)
        if old.address and old.address == old.value:
            del self._values[fold(old.value)]
            self.counts["values"] += 1
            self.entries[at] = old.model_copy(update={"value": new.address})
        else:
            self.entries[at] = old.model_copy(update={"uri": new.address})
        self._learn(at, self.entries[at])


def joined(
    old: Sequence[Entry], new: Sequence[Entry], *, has_ids: bool = False
) -> tuple[list[Entry], Counts]:
    """The old entries with their values, and behind them the new ones that are not there yet, each
    once. A new one that is known by its value, its address or, if nobody has given it a value, by
    its name brings its address along: how else would somebody who has the words get to the URIs?
    ``has_ids`` as the function of that name. With the numbers of those that were ``added``,
    ``mapped`` to a URI, ``corrected`` to another one, and ``known``; ``values``: of those whose
    value was the old URI."""
    joining = _Joining(old)
    addresses: dict[str, set[str]] = {}
    for one in new:
        for word in _words_of(one) if one.address else ():
            addresses.setdefault(word, set()).add(fold(one.address))
    for one in new:
        is_word = fold(one.value) in {fold(one.label.de), fold(one.label.en)}
        at = joining.place_of(
            one,
            is_named=not (has_ids or is_word or one.address == one.value),
            is_alone=all(len(addresses.get(word, ())) < 2 for word in _words_of(one)),
        )
        if at is None:
            joining.add(one)
        else:
            joining.meet(at, one)
    return joining.entries, joining.counts


def replaced(
    old: Sequence[Entry], new: Sequence[Entry], *, has_ids: bool = False
) -> tuple[list[Entry], Counts]:
    """The new entries in the place of the old ones. ``has_ids``: one whose URI was the value
    until now keeps it, or the records that have it would name something that is gone."""
    counts = dict.fromkeys(_COUNTED, 0) | {"added": len(new)}
    if not has_ids:
        return list(new), counts
    waiting = {fold(one.value): one.value for one in old if one.address == one.value}
    found = []
    for one in new:
        value = waiting.pop(fold(one.address), None)
        if value is not None and value != one.value:
            counts["kept"] += 1
            one = one.model_copy(update={"value": value, "uri": ""})
        found.append(one)
    return found, counts


def counted(language: Language, counts: Mapping[str, int]) -> str:
    """What `joined` or `replaced` has done, in words."""
    names = [one for one in _COUNTED if counts.get(one)]
    if not names or names == ["known"]:
        names.insert(0, "added")  # none, which is an answer, too
    return " ".join(
        translate(language, "lists.values_changed")
        if one == "values"
        else translate_count(language, f"lists.{one}", counts.get(one, 0))
        for one in names
    )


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
        lost = _lost_in(file)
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
    return see_other(f"/metadata/lists/{list_id}?{urlencode({'note': 'created'} | lost)}")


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

    counts = {name: whole_number(request.query_params.get(name, "")) or 0 for name in _COUNTED}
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
        news=counted(language, counts) if "added" in request.query_params else "",
        same_uri="" if view.builtin else same_uri(language, view.vocabulary.entries),
        lost_levels=request.query_params.get("levels") == "lost",
        has_only_bars=request.query_params.get("bars") == "only",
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
        action=f"{base}?{urlencode(values)}" if entry else base,
        remove_action=f"{base}/remove?{urlencode(values | place)}",
        back=_address(view.id, form["text"], page),
        return_to=f"{base}?{urlencode(values | place)}",
    )


def _entry_form(entry: Entry) -> dict[str, str]:
    return {
        "label_de": entry.label.de,
        "label_en": entry.label.en,
        **value_and_uri(entry),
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
        key = "uri_invalid" if first.code == "invalid" else "too_long"
        return Problem(422, translate(language, f"entry_form.{key}"), "uri")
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
        value=value or (uri if is_uri(uri) else label["de"] or label["en"]),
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
    note = "saved" if entry.value == old_value else "saved_value"
    return see_other(_address(list_id, form["text"], page, note=note))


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
    counts: Counts = {}

    try:
        file = file_in(upload)
        entries = read_entries(*file)
        lost, ids = _lost_in(file), has_ids(*file)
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
                found, new = replaced(old, entries, has_ids=ids)
            else:
                found, new = joined(old, entries, has_ids=ids)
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
    query = urlencode({"added": 0} | {name: one for name, one in counts.items() if one} | lost)
    return see_other(f"/metadata/lists/{list_id}?{query}")

"""What was read of a source: the list, a page with its text, and the files to download."""

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final, Literal, get_args
from urllib.parse import quote, urlencode

from fastapi import APIRouter
from starlette.datastructures import QueryParams
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from harvester.accounts.service import Language
from harvester.exports.service import ExportFormat, ExportNotFoundError, ExportService, ExportView
from harvester.exports.writers import OWN_FIELDS, ExportOptions
from harvester.feeds.service import FeedService, read_since
from harvester.metadata.definition import ORIGINS, FieldDef, SetDefinition
from harvester.metadata.engine import Value, ValueOrigin, role_of
from harvester.metadata.errors import MetadataValueError
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.vocabulary import Matcher, Vocabulary
from harvester.previews.paths import is_path
from harvester.records.service import (
    RecordFilter,
    RecordNotFoundError,
    RecordRow,
    RecordState,
    RecordStatus,
    RecordView,
)
from harvester.sources.service import SourceView
from harvester.ui.forms import (
    Form,
    Problem,
    RowId,
    SecondId,
    SentForm,
    incomplete,
    whole_number,
)
from harvester.ui.history import history_of
from harvester.ui.i18n import translate
from harvester.ui.lists import Place, other_rows, pager_of, place_of
from harvester.ui.llm_words import line_values
from harvester.ui.metadata_words import metadata_of
from harvester.ui.record_metadata import evidence_in, record_ai, shown_metadata, value_texts
from harvester.ui.routes_previews import preview_values, previews_of
from harvester.ui.session import (
    STOP_POLLING,
    CurrentUser,
    base_url,
    for_live_part,
    language_of,
    see_other,
    settings_of,
)
from harvester.ui.source_page import (
    head_values,
    list_news_in,
    metadata_news,
    records_of,
    source_page,
    sources_of,
    updates_of,
)
from harvester.ui.templating import address_of, day_text, render
from harvester.ui.value_inputs import problem_text, raw_of
from harvester.updates.service import UpdateNotFoundError, UpdateView

router = APIRouter()

_MAX_TEXT: Final = 200
_MOST_SHOWN: Final = 200_000  # letters of a text on its page; the files have all of it
_MOST_COLUMNS: Final = 4
_USUAL_COLUMNS: Final = 5  # at most: the width decides (`ui.css`)
_FIRST_LISTS: Final = 2  # fields with a list, before the keywords
# What the list says already, or what says nothing about the content.
_NO_COLUMN: Final = frozenset(
    {"title", "url", "image", "image_origin", "language", "site_name", "published", "modified"}
    | {"license_version", "custom_license"}
)
_MOST_LIST: Final = 2000  # letters of the address of a list
_MAX_CELL: Final = 120  # letters of a value in the list
_COLUMNS_COOKIE: Final = "result_columns"  # what a user has chosen for a source, in this browser
_COOKIE_SECONDS: Final = 365 * 86400
_JUST_NOW: Final = timedelta(minutes=2)
_SEPARATORS: Final = (";", ",")
FORMATS: Final[tuple[ExportFormat, ...]] = ("csv", "json", "jsonl", "zip", "text")
_QUICK: Final[tuple[ExportFormat, ...]] = ("zip", "text", "csv", "json")  # with one click
_AT_ONCE: Final = 10.0  # seconds: so long a click on "download" waits for its file
# So many of them at once: each holds one of the few threads that make all pages.
_waiting: Final = threading.Semaphore(4)
_NOTES: Final = frozenset({"kept", "once"})  # texts `results.<note>`
STATUSES: Final[tuple[RecordStatus, ...]] = get_args(RecordStatus.__value__)
STATES: Final[tuple[RecordState, ...]] = get_args(RecordState.__value__)
VALUE_ORIGINS: Final[tuple[ValueOrigin, ...]] = (*ORIGINS, "manual")
LLM_STATES: Final[tuple[Literal["waiting", "failed"], ...]] = ("waiting", "failed")
# What came of asking the model again without a call; texts `record_ai.<note>`.
_ASK_NOTES: Final = frozenset({"answered", "full", "no_profile", "llm_off"})


def exports_of(request: Request) -> ExportService:
    service: ExportService = request.app.state.exports
    return service


def feeds_of(request: Request) -> FeedService:
    service: FeedService = request.app.state.feeds
    return service


def runner_of(request: Request) -> MetadataRunner:
    runner: MetadataRunner = request.app.state.metadata_runner
    return runner


@dataclass(frozen=True)
class FieldGroup:
    """Fields of the set of a source: its own ones, or those of an extension."""

    title: str
    fields: Sequence[FieldDef]


def _field_groups(request: Request, source: SourceView) -> list[FieldGroup]:
    """None where nobody wants metadata, so nothing about them is shown."""
    if not source.with_metadata:
        return []
    definition = metadata_of(request).get_set(source.metadata_set_id).definition
    language = language_of(request)
    groups = [FieldGroup("", definition.fields_for(None))]
    for one in definition.extensions:
        if source.extension in (None, one.key):
            active = [field for field in one.fields if field.active]
            groups.append(FieldGroup(one.label.get(language), active))
    return groups


@dataclass(frozen=True)
class Query:
    """The filters, the columns and the page number in an address."""

    source_id: int
    filter: RecordFilter
    place: Place
    columns: Sequence[str] = ()  # the keys of fields
    field: str = ""  # with ``value``, as they were entered: `RecordFilter.field_value`
    value: str = ""
    update: UpdateView | None = None  # of which only the figures are wanted: `RecordFilter.run_id`
    since: str = ""  # a day
    # Fields that the reader has not chosen, but that say the most, as many as there is room for.
    usual: Sequence[str] = ()

    @property
    def is_filtered(self) -> bool:
        return self.filters_set > 0

    @property
    def filters_set(self) -> int:
        some = self.filter
        values = (
            *(some.text, some.status, some.state, some.missing, some.origin, some.field_value),
            *(some.llm, some.changed_since, some.run_id),
        )
        return sum(value is not None for value in values)

    def path(self, part: str = "", *, page: int = 1) -> str:
        values: dict[str, Any] = {
            **{"text": self.filter.text, "status": self.filter.status, "state": self.filter.state},
            **{"missing": self.filter.missing, "origin": self.filter.origin},
            "ai": self.filter.llm,
            **{"field": self.value and self.field, "value": self.value},
            **{"since": self.since, "update": self.update and self.update.id},
            "column": self.columns,
            "page": page if page > 1 else None,
        }
        query = urlencode({name: value for name, value in values.items() if value}, doseq=True)
        base = f"/sources/{self.source_id}/results{part}"
        return f"{base}?{query}" if query else base

    def record_path(self, record_id: int) -> str:
        """The page of a record, which knows this list for the way to the next one and back."""
        return record_path(self.source_id, record_id, list=self.path().partition("?")[2])


def record_path(source_id: int, record_id: int, part: str = "", **values: str | None) -> str:
    path = f"/sources/{source_id}/results/{record_id}{part}"
    query = urlencode({name: value for name, value in values.items() if value})
    return f"{path}?{query}" if query else path


def _query(
    request: Request,
    source_id: int,
    fields: Mapping[str, FieldDef],
    values: QueryParams | None = None,
) -> Query:
    """``values``: those of another address than this one."""
    values = request.query_params if values is None else values
    columns = values.getlist("column") or request.cookies.get(_COLUMNS_COOKIE, "").split("|")
    field, value = values.get("field", ""), values.get("value", "").strip()[:_MAX_TEXT]
    wanted = None
    if value and field in fields and fields[field].vocabulary:
        vocabulary = _vocabulary_of(request, fields[field])
        entry = Matcher(vocabulary).match(value)
        wanted = (field, entry.value if entry else value)
    missing = values.get("missing", "")
    since = _day_begins(request, values.get("since", ""))
    update = _update_in(request, source_id, values.get("update", ""))
    chosen = [one for one in dict.fromkeys(columns) if one in fields][:_MOST_COLUMNS]
    return Query(
        source_id,
        RecordFilter(
            text=values.get("text", "").strip()[:_MAX_TEXT] or None,
            status=next((one for one in STATUSES if one == values.get("status")), None),
            state=next((one for one in STATES if one == values.get("state")), None),
            missing=missing if missing in fields else None,
            origin=next((one for one in VALUE_ORIGINS if one == values.get("origin")), None),
            field_value=wanted,
            llm=next((one for one in LLM_STATES if one == values.get("ai")), None),
            changed_since=since,
            run_id=update.run_id if update else None,
        ),
        place_of(request, values),
        chosen,
        field if field in fields and fields[field].vocabulary else "",
        value if wanted else "",
        update,
        values["since"] if since else "",
        () if chosen else _usual_columns(fields.values()),
    )


def _usual_columns(fields: Iterable[FieldDef]) -> list[str]:
    """What a reader wants to see of a page beside its title: what it is about, what it must have,
    and where it belongs. A set of one's own has no such hints, so there it is its first fields."""
    ranks: dict[str, int] = {}
    listed = 0
    for one in fields:
        first = one.page_sources[0] if one.page_sources else ""
        if one.type in ("object", "url") or first in _NO_COLUMN or not one.active:
            continue
        rank = 5
        if first == "description":
            rank = 0
        elif one.required:
            rank = 1
        elif one.vocabulary and one.multiple:
            rank, listed = (2 if listed < _FIRST_LISTS else 4), listed + 1
        elif first == "keywords":
            rank = 3
        ranks[one.key] = rank
    return sorted(ranks, key=lambda key: ranks[key])[:_USUAL_COLUMNS]


def _day_begins(request: Request, text: str) -> datetime | None:
    """The moment at which the day begins in the time zone of the settings."""
    try:
        day = date.fromisoformat(text)
        return datetime.combine(day, time(), settings_of(request).zone).astimezone(UTC)
    except (ValueError, OverflowError):  # no day, or at the end of all of them
        return None


def _update_in(request: Request, source_id: int, text: str) -> UpdateView | None:
    """An update of this source that has read pages."""
    if (number := whole_number(text)) is None:
        return None
    try:
        view = updates_of(request).get(number)
    except UpdateNotFoundError:
        return None
    return view if view.source_id == source_id and view.run_id is not None else None


def _vocabulary_of(request: Request, field: FieldDef) -> Vocabulary:
    (vocabulary,) = metadata_of(request).vocabularies_for(SetDefinition(fields=(field,))).values()
    return vocabulary


@dataclass(frozen=True)
class Cell:
    text: str
    origin: ValueOrigin | None  # None: there is no value


@dataclass(frozen=True)
class RowPicture:
    """What stands beside a page in the list."""

    own: str | None = None  # a screenshot of ours
    link: str | None = None  # an image elsewhere, which the browser of the reader does not load


type _Known = Mapping[int, Mapping[str, Value]]


def _pictures(
    request: Request, rows: Sequence[RecordRow], fields: Iterable[FieldDef], known: _Known
) -> dict[int, RowPicture]:
    """The picture of each record that has one: the value of the field for it, or else the
    screenshot, if the set has no such field."""
    key = next((one.key for one in fields if role_of(one) == "image"), None)
    if key is None:
        own = previews_of(request).pictures([one.id for one in rows])
        return {record_id: RowPicture(own=path) for record_id, path in own.items()}
    found = {}
    for one in rows:
        value = known[one.id][key].value if key in known.get(one.id, {}) else None
        text = str((value[0] if value else None) if isinstance(value, list) else value)
        if is_path(text):
            found[one.id] = RowPicture(own=text)
        elif link := address_of(text).link:
            found[one.id] = RowPicture(link=link)
    return found


def _cells(
    request: Request, rows: Sequence[RecordRow], columns: Sequence[FieldDef], known: _Known
) -> dict[int, list[Cell]]:
    """The chosen columns of each record."""
    if not columns:
        return {}
    language = language_of(request)
    lists = metadata_of(request).vocabularies_for(SetDefinition(fields=tuple(columns)))
    matchers = {key: Matcher(one) for key, one in lists.items()}

    def cell(record_id: int, field: FieldDef) -> Cell:
        value = known.get(record_id, {}).get(field.key)
        if value is None:
            return Cell("", None)
        text = ", ".join(value_texts(language, field, value.value, matchers))
        return Cell(text if len(text) <= _MAX_CELL else f"{text[:_MAX_CELL]}…", value.origin)

    return {one.id: [cell(one.id, field) for field in columns] for one in rows}


def _record_values(
    request: Request, query: Query, fields: Mapping[str, FieldDef]
) -> dict[str, Any]:
    rows = query.place.rows
    records = records_of(request).records(query.source_id, query.filter, query.place.page, rows)
    card = sources_of(request).card(query.source_id)
    columns = [fields[key] for key in query.columns or query.usual]
    known = records_of(request).values([one.id for one in records.items])
    unknown = ""  # a word that a closed list does not have, so no page can have it
    if query.value and not records.total:
        vocabulary = _vocabulary_of(request, fields[query.field])
        if vocabulary.closed and Matcher(vocabulary).match(query.value) is None:
            unknown = query.value
    return {
        "records": records,
        "counts": records_of(request).counts(query.source_id),
        "query": query,
        "pager": pager_of(records, rows, lambda page: query.path(page=page), card="records"),
        "reading": card.last_run is not None and card.last_run.state == "active",
        "llm_working": line_values(request, card.source)["llm_working"],
        "columns": columns,
        "cells": _cells(request, records.items, columns, known),
        "pictures": _pictures(request, records.items, fields.values(), known),
        "unknown": unknown,
    }


def _file_values(request: Request, source_id: int) -> dict[str, Any]:
    service = exports_of(request)
    files: list[ExportView] = service.list_exports(source_id)
    pending = any(one.state in ("waiting", "running") for one in files)
    return {
        "files": files,
        "pending": pending,
        "computing": pending and records_of(request).counts(source_id).due > 0,
        "source_id": source_id,
        "last_file": day_text(request, last) if (last := service.last_ready(source_id)) else None,
        "since": {one.id: _since_text(request, one.options.since) for one in files},
    }


def _since_text(request: Request, since: str | None) -> str | None:
    return day_text(request, datetime.fromisoformat(since)) if since else None


def _results_page(
    request: Request, source_id: int, problem: Problem | None = None, *, first: bool = False
) -> Response:
    """``first``: only what `source_results.html` shows, as soon as there is something."""
    values = head_values(request, source_id, "results")
    groups = _field_groups(request, values["source"])
    fields = {one.key: one for group in groups for one in group.fields}
    query = _query(request, source_id, fields)
    if problem is None and (
        elsewhere := other_rows(request, query.place, query.path(page=query.place.page))
    ):
        return elsewhere
    values |= _record_values(request, query, fields) | _file_values(request, source_id)
    values |= preview_values(request, values["source"]) | line_values(request, values["source"])
    values |= {
        "formats": FORMATS,
        "statuses": STATUSES,
        "states": STATES,
        "origins": VALUE_ORIGINS,
        "llm_states": LLM_STATES,
        "groups": groups,
        "vocabulary_groups": [
            FieldGroup(group.title, some)
            for group in groups
            if (some := [one for one in group.fields if one.vocabulary])
        ],
        "values": _choices(request, fields[query.field]) if query.field else [],
        "news": metadata_news(request, source_id),
        "note": note if (note := request.query_params.get("note")) in _NOTES else None,
        "list_news": list_news_in(request),
        "return_to": values["query"].path(page=values["records"].page),
        "files_open": _files_open(request, values, problem),
    }
    if first:
        if values["reading"] and not values["counts"].total:
            return Response(status_code=204)  # htmx leaves everything as it is
        return render(request, "source_results.html", status_code=STOP_POLLING, **values)
    response = source_page(request, "source_results.html", values, problem)
    if "column" in request.query_params:
        response.set_cookie(
            _COLUMNS_COOKIE,
            "|".join(query.columns),
            max_age=_COOKIE_SECONDS,
            path=f"/sources/{source_id}/results",
            httponly=True,
            samesite="lax",
        )
    return response


def _files_open(request: Request, values: Mapping[str, Any], problem: Problem | None) -> bool:
    """Whether the files are what the reader has come for."""
    if problem is not None or values["pending"]:
        return True
    if values["source"].is_order:  # its files have a card with buttons
        return False
    since = request.app.state.now() - _JUST_NOW
    return any(one.finished_at is not None and one.finished_at > since for one in values["files"])


def _choices(request: Request, field: FieldDef) -> list[str]:
    language = language_of(request)
    entries = _vocabulary_of(request, field).entries
    return [one.label.get(language) or one.value for one in entries]


@router.get("/sources/{source_id}/results")
def results(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    return _results_page(request, source_id)


@router.get("/sources/{source_id}/results/first")
def results_first(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part while nothing is read yet: with the first page it becomes the whole content."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/results")
    return _results_page(request, source_id, first=True)


@router.get("/sources/{source_id}/results/live")
def results_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    groups = _field_groups(request, sources_of(request).get(source_id))
    fields = {one.key: one for group in groups for one in group.fields}
    query = _query(request, source_id, fields)
    if not for_live_part(request):
        return see_other(query.path(page=query.place.page))
    return render(request, "_records.html", **_record_values(request, query, fields))


@router.get("/sources/{source_id}/results/words")
def result_words(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The words of a list, to choose one while typing. Only `ui.js` and htmx ask for them."""
    groups = _field_groups(request, sources_of(request).get(source_id))
    key = request.query_params.get("field", "")
    field = next((one for group in groups for one in group.fields if one.key == key), None)
    words = _choices(request, field) if field is not None and field.vocabulary else []
    return render(request, "_result_words.html", values=words)


# One page


def _record(request: Request, source_id: int, record_id: int) -> RecordView:
    record = records_of(request).get(record_id)
    if record.source_id != source_id:
        raise RecordNotFoundError
    return record


def _gone_text(request: Request, record: RecordView) -> str:
    """That the page is gone, and since when; empty: it is not."""
    if record.gone_at is None:
        return ""
    day = day_text(request, record.gone_at.astimezone(settings_of(request).zone))
    # Those that were gone before version 0.3 have no reason.
    return translate(language_of(request), f"record_gone.{record.gone_by or 'answer'}", day=day)


@dataclass(frozen=True)
class InList:
    """The list that a reader goes through, page by page."""

    text: str  # the query of its address
    back: str
    number: int | None  # None: this one does not fit into it any more
    total: int
    previous: str  # the addresses of those around it; empty: there is none
    next: str


def _in_list(request: Request, record: RecordView, source: SourceView) -> InList:
    text = request.query_params.get("list", "")[:_MOST_LIST]
    fields = {one.key: one for group in _field_groups(request, source) for one in group.fields}
    query = _query(request, source.id, fields, QueryParams(text))
    found = records_of(request).neighbours(source.id, query.filter, record.id)

    def path(record_id: int | None) -> str:
        return "" if record_id is None else record_path(source.id, record_id, list=text)

    return InList(
        text,
        query.path(page=found.before // query.place.rows + 1) + "#records",
        found.before + 1 if found.is_in else None,
        found.total,
        path(found.previous),
        path(found.next),
    )


def _record_page(
    request: Request,
    record: RecordView,
    edit: str | None,
    raw: Any = None,
    problem: Problem | None = None,
) -> Response:
    source, shown = sources_of(request).get(record.source_id), record.content[:_MOST_SHOWN]
    evidence, in_list = evidence_in(shown, record), _in_list(request, record, source)
    note = request.query_params.get("note")
    values: dict[str, Any] = {
        "record": record,
        "gone": _gone_text(request, record),
        "source": source,
        "shown": shown_metadata(request, record, edit, raw, evidence.places),
        "ai": record_ai(request, record, source),
        "ask_note": note if note in _ASK_NOTES else None,
        "edit": edit,
        "in_list": in_list,
        "way": lambda part="", **more: record_path(
            source.id, record.id, part, **more, list=in_list.text
        ),
    }
    place = place_of(request, request.query_params)
    if for_live_part(request):
        return render(request, "_record_metadata.html", **values)
    values |= {
        "content": evidence.parts,
        "cut": len(record.content) > _MOST_SHOWN,
        "history": history_of(request, record, place, in_list.text),
        "history_open": "page" in request.query_params,
    }
    return render(request, "record.html", problem=problem, **values)


@router.get("/sources/{source_id}/results/{record_id}")
def result(request: Request, _user: CurrentUser, source_id: RowId, record_id: SecondId) -> Response:
    record, place = _record(request, source_id, record_id), place_of(request, request.query_params)
    kept = request.query_params.get("list", "")[:_MOST_LIST]
    path = record_path(source_id, record_id, page=str(place.page), list=kept)
    if elsewhere := other_rows(request, place, path):
        return elsewhere
    return _record_page(request, record, request.query_params.get("edit"))


def _back_to_field(request: Request, source_id: int, record_id: int, key: str) -> Response:
    kept = request.query_params.get("list", "")[:_MOST_LIST]
    return see_other(f"{record_path(source_id, record_id, list=kept)}#field-{quote(key)}")


@router.post("/sources/{source_id}/results/{record_id}/correct")
def correct(
    request: Request, user: CurrentUser, source_id: RowId, record_id: SecondId, form: SentForm
) -> Response:
    """Set a value by hand. An empty one means that the field stays empty."""
    record, key = _record(request, source_id, record_id), form["key"]
    field = next((one.field for one in record.metadata.fields if one.field.key == key), None)
    if field is None:
        return _record_page(request, record, None, problem=incomplete(request))
    raw = raw_of(field, form, "value")
    try:
        records_of(request).set_manual(record_id, key, raw, user.id)
    except MetadataValueError as error:
        text = problem_text(language_of(request), field, error.problem, error.left)
        return _record_page(request, record, key, raw, Problem(422, text, "value"))
    runner_of(request).wake()
    return _back_to_field(request, source_id, record_id, key)


@router.post("/sources/{source_id}/results/{record_id}/reset")
def reset(
    request: Request, _user: CurrentUser, source_id: RowId, record_id: SecondId, form: SentForm
) -> Response:
    """Take a correction back."""
    _record(request, source_id, record_id)
    records_of(request).clear_manual(record_id, form["key"])
    runner_of(request).wake()
    return _back_to_field(request, source_id, record_id, form["key"])


# The files


@router.get("/sources/{source_id}/files")
def files(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part with the files of a source."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/results#files")
    sources_of(request).get(source_id)
    return render(request, "_files.html", **_file_values(request, source_id))


def options_of(
    request: Request, form: Form, format: ExportFormat, *, for_people: bool = False
) -> ExportOptions:
    """What `_file_options.html` asks for. ``for_people``: a table without technical names has
    only what a person reads, and boxes of its own for more."""
    language = language_of(request)
    usual = "," if language == "en" else ";"  # what Excel in this language takes
    separator = form["separator"] if form["separator"] in _SEPARATORS else usual
    is_table = for_people and format == "csv" and form["headings"] != "keys"
    table = "table_" if is_table else ""
    return ExportOptions(
        content=format == "text" or form[f"{table}content"] == "on",  # that is nothing without
        separator="," if separator == "," and format == "csv" else ";",
        only="all" if form["only"] == "all" else "selected",
        gone=form["gone"] == "on",
        vocabulary="values" if form["vocabulary"] == "values" else "labels",
        language=language,
        origins=form[f"{table}origins"] == "on",
        evidence=form["evidence"] == "on",
        uris=format != "csv" or form["uris"] == "on",  # the other files always have them
        headings="keys" if form["headings"] == "keys" else "names",
        origin_word=translate(language, "files.origin_word"),
        evidence_word=translate(language, "files.evidence_word"),
        base_url=base_url(request),
        words=_table_words(language) if is_table else {},
    )


def _table_words(language: Language) -> dict[str, str]:
    """`ExportOptions.words`: as the pages call them."""
    texts = {f"column.{one}": f"file_column.{one}" for one in OWN_FIELDS}
    texts |= {"import": "file_column.import"}
    texts |= {f"status.{one}": f"record_status.{one}" for one in STATUSES}
    texts |= {"status.gone": "page_state.gone", "status.deselected": "page_state.unselected"}
    texts |= {f"state.{one}": f"record_state.{one}" for one in STATES}
    texts |= {f"origin.{one}": f"origin_badge.{one}" for one in VALUE_ORIGINS}
    return {name: translate(language, key) for name, key in texts.items()}


def _since(request: Request, source_id: int, form: Form) -> str | Problem | None:
    """The moment from which on changes are wanted, if the form asks for these alone."""
    language, moment = language_of(request), None
    if form["changes"] == "last":
        moment = exports_of(request).last_ready(source_id)
        if moment is None:  # it was deleted since the page was opened
            return Problem(422, translate(language, "files.no_last"))
    elif form["changes"] == "day":
        moment = read_since(form["since"], settings_of(request).zone)
        if moment is None:
            return Problem(422, translate(language, "files.no_day"))
    return moment.isoformat() if moment else None


@router.post("/sources/{source_id}/files")
def order_file(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    format_ = next((one for one in FORMATS if one == form["format"]), None)
    if format_ is None:
        return _results_page(request, source_id, incomplete(request))
    since = _since(request, source_id, form)
    if isinstance(since, Problem):
        return _results_page(request, source_id, since)
    options = options_of(request, form, format_, for_people=True)
    options = replace(options, since=since, plain=form["plain"] == "on")
    exports_of(request).begin(source_id, format_, options, user.id)
    return see_other(f"/sources/{source_id}/results#files")


@router.post("/sources/{source_id}/download")
def download_now(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """One click for a file with the usual content. If it takes longer than a moment, the page of
    the results says when it is ready."""
    source = sources_of(request).get(source_id)
    format_ = next((one for one in _QUICK if one == form["format"]), None)
    if format_ is None:
        return _results_page(request, source_id, incomplete(request))
    usual = Form(only="selected", content="on", origins="on")
    if not source.with_metadata:
        usual["table_content"] = "on"  # else the table would say next to nothing
    options = options_of(request, usual, format_, for_people=True)
    options = replace(options, plain=form["plain"] == "on")
    service = exports_of(request)
    export_id = service.begin(source_id, format_, options, user.id)
    if _waiting.acquire(blocking=False):
        try:
            if service.wait_for(export_id, _AT_ONCE):
                return see_other(f"/exports/{export_id}/file")
        finally:
            _waiting.release()
    return see_other(f"/sources/{source_id}/results#files")


@router.get("/sources/{source_id}/download")
def download_state(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part of an order: how much of it a file has now."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/results")
    run = head_values(request, source_id, "results")["run"]
    status = 200 if run else STOP_POLLING
    return render(request, "_download_state.html", status_code=status, run=run)


@router.get("/exports/{export_id}/file")
def download(request: Request, _user: CurrentUser, export_id: RowId) -> Response:
    path, name = exports_of(request).file(export_id)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/exports/{export_id}/remove")
def remove_file(request: Request, _user: CurrentUser, export_id: RowId) -> Response:
    service = exports_of(request)
    source_id = next((one.source_id for one in service.list_exports() if one.id == export_id), None)
    if source_id is None:
        raise ExportNotFoundError
    service.remove(export_id)
    return see_other(f"/sources/{source_id}/results#files")

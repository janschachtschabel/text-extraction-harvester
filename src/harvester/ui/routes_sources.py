"""The sources: their list, the way to a new one, the start of the reading, runs and settings."""

import dataclasses
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, replace
from http import HTTPStatus
from pathlib import PurePath
from typing import Any, Final, cast, get_args
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.jobs.kinds import JobKind
from harvester.previews.paths import PreviewMode
from harvester.proposals.kinds import MAX_WISH
from harvester.selection.service import CAP
from harvester.sources.errors import (
    AdminNeededError,
    FileError,
    InputProblem,
    NothingToReadError,
    SourceBusyError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.extent import Extent, draft_for, terms_in
from harvester.sources.files import Table, found_pages, read_pasted, read_table
from harvester.sources.search import (
    MAX_DOMAINS,
    MAX_TERMS,
    MOST_NEW,
    Period,
    SearchOrder,
    Take,
)
from harvester.sources.service import (
    MAX_AT_ONCE,
    MAX_DEPTH,
    MAX_OVERVIEW_URLS,
    MAX_PAGES,
    MAX_PER_MINUTE,
    Added,
    FoundPage,
    Purpose,
    SourceCard,
    SourceDraft,
    SourceView,
)
from harvester.sources.tree import host_name
from harvester.ui.change_cards import chats_of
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
from harvester.ui.i18n import translate
from harvester.ui.job_rows import job_table, jobs_service, worker_choice, worker_names
from harvester.ui.lists import Place, other_rows, pager_of, place_of, sheet_of
from harvester.ui.llm_words import job_values, offer_of
from harvester.ui.proposal_cards import caller_of
from harvester.ui.removals import begin_removal
from harvester.ui.routes_jobs import way_back
from harvester.ui.routes_selection import pages_page
from harvester.ui.routes_workers import wake_dispatcher
from harvester.ui.security import is_local_path
from harvester.ui.sent_forms import SentForms
from harvester.ui.session import AdminUser, CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_list import GROUPS, ListedSource, listed_sources
from harvester.ui.source_page import (
    NAMED_ROWS,
    OPEN_DISCOVERY,
    TABS,
    Tab,
    able_workers,
    discoveries_of,
    estimate,
    head_values,
    links_to_stop,
    may_change,
    source_page,
    sources_of,
    stage_of,
)
from harvester.ui.templating import render
from harvester.ui.update_words import (
    schedule_form,
    schedule_of,
    schedule_problem,
    schedule_values,
    set_schedule,
    update_values,
)
from harvester.ui.uploads import OrderWish, Uploads, WaitingList
from harvester.updates.schedule import ScheduleInputError
from harvester.workers.client import Format, Mode, Scope

router = APIRouter()

_FIELDS: Final[dict[InputProblem, str]] = {
    "name_missing": "name",
    "name_invalid": "name",
    "start_url_missing": "start_url",
    "start_url_invalid": "start_url",
    "area_missing": "start_url",
    "overview_urls_invalid": "overview_urls",
    "max_pages_range": "max_pages",
    "depth_range": "depth",
    "mode_invalid": "mode",
    "format_invalid": "format",
    "languages_invalid": "languages",
    "contract_note_missing": "contract_note",
    "pages_per_minute_range": "pages_per_minute",
    "pages_at_once_range": "pages_at_once",
    "llm_cap_invalid": "llm_cap",
    "terms_missing": "terms",
    "terms_invalid": "terms",
    "search_language_invalid": "search_language",
    "search_choice_invalid": "period",
    "allowed_invalid": "allowed",
    "blocked_invalid": "blocked",
    "most_new_range": "most_new",
    "workers_missing": "workers",
}
_LIMITS: Final = {
    "most_pages": MAX_PAGES,
    "most_depth": MAX_DEPTH,
    "most_overview": MAX_OVERVIEW_URLS,
    "most_per_minute": MAX_PER_MINUTE,
    "most_at_once": MAX_AT_ONCE,
    "most_terms": MAX_TERMS,
    "most_new": MOST_NEW,
    "most_domains": MAX_DOMAINS,
}
# What somebody wants: these of a website, or the addresses are known already.
_GOALS: Final = (*get_args(Extent.__value__), "list")
_LANGUAGES: Final = ("de", "en", "es", "fr", "it", "nl", "pl", "tr", "uk")  # of the hits
_CHOICES: Final[dict[str, tuple[str, ...]]] = {
    "mode": ("auto", "fast", "browser"),
    "format": get_args(Format.__value__),
    "scope": get_args(Scope.__value__),
    "preview": get_args(PreviewMode.__value__),
}
assert set(_CHOICES["mode"]) == set(get_args(Mode.__value__))  # noqa: S101 - in our order
_MAX_TEXT: Final = 200  # of a search
_JOBS_SHOWN: Final = 5  # on the tab of a source; the others have a page of their own
_KNOWN: Final = ("goal", "start_url", "topic", "need", "purpose")  # of a new source, from a link
_SAME_SHOWN: Final = 3  # sources for the same website
_FULL: Final = 507  # the status when the disk is
_LIST_NOTES: Final = frozenset({"removed", "removing", "upload_gone"})  # texts `sources.note.<key>`


def uploads_of(request: Request) -> Uploads:
    uploads: Uploads = request.app.state.uploads
    return uploads


def _input_problem(request: Request, error: SourceInputError, *, terms: str = "terms") -> Problem:
    """``terms``: how the field with the words is called."""
    text = translate(language_of(request), f"source_input.{error.problem}", **_LIMITS)
    field = _FIELDS[error.problem]
    return Problem(422, text, terms if field == "terms" else field)


def _busy(request: Request) -> Problem:
    return Problem(409, translate(language_of(request), "problem.source_in_use"))


def _refuse_change(source: SourceView, user: UserView) -> None:
    """Early, before somebody fills in a form or sends a file. What counts is that the service
    refuses the change itself."""
    if not may_change(source, user):
        raise AdminNeededError


# The list


@dataclass(frozen=True)
class ListQuery:
    """The filters and the place in the address of the list of sources, or of orders."""

    purpose: Purpose
    text: str
    state: str
    place: Place

    @classmethod
    def of(cls, request: Request, purpose: Purpose) -> "ListQuery":
        values = request.query_params
        state = values.get("state", "")
        return cls(
            purpose,
            values.get("text", "").strip()[:_MAX_TEXT],
            state if state in GROUPS else "",
            place_of(request, values),
        )

    @property
    def base(self) -> str:
        return "/orders" if self.purpose == "once" else "/sources"

    def path(self, page: int, part: str = "") -> str:
        values = {"text": self.text, "state": self.state, "page": page if page > 1 else None}
        query = urlencode({name: value for name, value in values.items() if value})
        base = f"{self.base}{part}"
        return f"{base}?{query}" if query else base

    def matches(self, one: ListedSource) -> bool:
        wanted, source = self.text.casefold(), one.card.source
        return (not self.state or one.is_in(self.state)) and (
            wanted in source.name.casefold()
            or wanted in (source.start_url or "").casefold()
            or (source.search is not None and wanted in "\n".join(source.search.terms).casefold())
        )


def _listed(request: Request, query: ListQuery) -> dict[str, Any]:
    """Those that need somebody first, then the ones where something has happened last."""
    listed = [one for one in listed_sources(request) if one.card.source.purpose == query.purpose]
    found = [one for one in listed if query.matches(one)]
    found.sort(key=lambda one: one.card.active_at, reverse=True)
    found.sort(key=lambda one: not one.needs_somebody)
    sheet = sheet_of(found, query.place)
    return {
        "any_source": bool(listed),
        "sources": sheet.items,
        "found": sheet.total,
        "pager": pager_of(sheet, query.place.rows, query.path, card="sources"),
        "live_path": query.path(sheet.page, "/live"),
        "return_to": query.path(sheet.page),
        "query": query,
        "is_orders": query.purpose == "once",
    }


def list_page(request: Request, purpose: Purpose) -> Response:
    query = ListQuery.of(request, purpose)
    if elsewhere := other_rows(request, query.place, query.path(query.place.page)):
        return elsewhere
    note = request.query_params.get("note")
    note = note if note in _LIST_NOTES else None
    values = _listed(request, query)
    return render(request, "sources.html", note=note, groups=[*GROUPS], **values)


def list_live(request: Request, purpose: Purpose) -> Response:
    query = ListQuery.of(request, purpose)
    if not for_live_part(request):
        return see_other(query.path(query.place.page))
    return render(request, "_source_rows.html", **_listed(request, query))


@router.get("/sources")
def sources(request: Request, _user: CurrentUser) -> Response:
    return list_page(request, "keep")


@router.get("/sources/live")
def sources_live(request: Request, _user: CurrentUser) -> Response:
    return list_live(request, "keep")


# A new one


class _ThereAlreadyError(Exception):
    """The website has been added before, and nobody has said yet that it is meant twice."""

    def __init__(self, address: str, sources: Sequence[SourceView]) -> None:
        super().__init__("such a source exists")
        self.address = address
        self.sources = sources


def _new_page(
    request: Request,
    form: Form,
    problem: Problem | None = None,
    *,
    search_sent: bool = False,
    same: Sequence[SourceView] = (),
    again: str = "",
) -> Response:
    goal = form["goal"] if form["goal"] in _GOALS else ""
    is_order = form["purpose"] == "once"
    return render(
        request,
        "source_new.html",
        form=Form(_search_form(SearchOrder(())) | form),
        is_order=is_order,
        goals=_GOALS[:-1] if is_order else _GOALS,  # a list has a page of its own then
        goal=goal or ("whole" if form["start_url"] else ""),
        search_sent=search_sent,
        same=same[:_SAME_SHOWN],
        again=again,
        problem=problem,
        limits=_LIMITS,
        hit_languages=_LANGUAGES,
        search_missing=able_workers(request, search=True)[1],
        judge=caller_of(request).state(),
        judge_calls=CAP.calls,
        mark=secrets.token_urlsafe(16),
    )


@router.get("/sources/new")
def new_source(request: Request, _user: CurrentUser) -> Response:
    """With what is known already, such as the domain that keeps bringing good hits."""
    known = {name: request.query_params.get(name, "") for name in _KNOWN}
    return _new_page(request, Form(known))


def _with_purpose(draft: SourceDraft, form: Form) -> SourceDraft:
    return replace(draft, purpose="once") if form["purpose"] == "once" else draft


def _create_once(
    request: Request, user: UserView, form: Form, draft: SourceDraft, wish: str | None = None
) -> Response:
    """The new source, for whose pages the search begins at once; the second one of two clicks
    goes where the first one goes. `SourceInputError`, and `_ThereAlreadyError` unless the form
    says ``again`` about this address."""
    service, sent = sources_of(request), cast(SentForms, request.app.state.sent_forms)

    def make() -> int:
        address = draft.start_url or ""
        if address and form["again"] != address and (same := service.with_address(address)):
            raise _ThereAlreadyError(address, same)
        source_id = service.create(draft, user.id, wish=wish)
        discoveries_of(request).begin(source_id, user.id)
        return source_id

    def is_there(source_id: int) -> bool:
        try:
            return service.get(source_id).removing_at is None
        except SourceNotFoundError:
            return False

    return see_other(f"/sources/{sent.once(user.id, form, make, is_there)}")


@router.post("/sources")
def add_website(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """Step 1 with a website: the search for what is wanted of it begins at once."""
    goal = form["goal"] or "whole"
    if goal not in get_args(Extent.__value__):  # the addresses have a form of their own
        return _new_page(request, form)
    if goal == "topic" and (missing := able_workers(request, search=True)[1]):
        key = "no_worker" if missing == "no_worker" else "no_search"
        text = translate(language_of(request), f"source_new.{key}")
        return _new_page(request, form, Problem(409, text))
    try:
        draft = draft_for(cast(Extent, goal), form["start_url"], form["topic"])
        draft = _with_purpose(draft, form)
        return _create_once(request, user, form, draft, form["need"].strip()[:MAX_WISH])
    except SourceInputError as error:
        return _new_page(request, form, _input_problem(request, error, terms="topic"))
    except _ThereAlreadyError as error:
        return _new_page(request, form, same=error.sources, again=error.address)


def _search_form(order: SearchOrder) -> dict[str, str]:
    return {
        "terms": "\n".join(order.terms),
        "take": order.take,
        "period": order.period,
        "search_language": order.language or "",
        "most_new": str(order.most_new),
        "allowed": "\n".join(host_name(one) for one in order.allowed),
        "blocked": "\n".join(host_name(one) for one in order.blocked),
    }


def _order_of(form: Form) -> SearchOrder:
    """What the service refuses in its turn when it makes no sense."""
    return SearchOrder(
        terms=form["terms"].splitlines(),
        language=form["search_language"] or None,
        period=cast(Period, form["period"]),
        allowed=form["allowed"].replace(",", " ").split(),
        blocked=form["blocked"].replace(",", " ").split(),
        most_new=_number(form, "most_new"),
        take=cast(Take, form["take"]),
    )


def _wish_of(form: Form) -> str:
    return form["wish"].strip()[:MAX_WISH]


@router.post("/sources/search")
def add_search(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """Step 1 with search terms: the search begins at once."""
    try:
        draft = _with_purpose(SourceDraft("search", search=_order_of(form)), form)
        return _create_once(request, user, form, draft, _wish_of(form))
    except SourceInputError as error:
        return _new_page(request, form, _input_problem(request, error), search_sent=True)


def name_of_list(request: Request, upload: Upload) -> str:
    language, now = language_of(request), request.app.state.now()
    day = translate(language, "sources.day", day=f"{now:%d}", month=f"{now:%m}", year=f"{now.year}")
    return PurePath(upload.name).stem or translate(language, "sources.list_name", day=day)


def list_problem(request: Request, upload: Upload) -> Problem | None:
    """There is a file or a text, and not both."""
    has_text = bool(upload.form["text"].strip())
    if has_text != bool(upload.name):
        return None
    key = "text_and_file" if has_text else "list_missing"
    return Problem(422, translate(language_of(request), f"source_input.{key}"), "text")


def file_problem(request: Request, upload: Upload, error: FileError) -> Problem:
    status = _FULL if error.code == "disk_full" else 422
    text = translate(language_of(request), f"file_error.{error.code}")
    return Problem(status, text, "file" if upload.name else "text")


def table_of(upload: Upload) -> Table:
    """`FileError`. Whoever calls it holds `Uploads.reading`."""
    if upload.name:
        return read_table(upload.name, upload.content)
    return read_pasted(upload.form["text"].strip())


def _take_upload(
    request: Request, user: UserView, upload: Upload, source: SourceView | None
) -> Response:
    """Step 1 with a list: read it and let it wait for the choice of its columns."""
    uploads, source_id = uploads_of(request), None if source is None else source.id
    problem = list_problem(request, upload)
    if problem is None:
        try:
            with uploads.reading:
                name = name_of_list(request, upload)
                token = uploads.keep(user.id, name, source_id, table_of(upload))
        except FileError as error:
            problem = file_problem(request, upload, error)
        else:
            return see_other(f"/sources/upload/{token}")
    if source is None:
        return _new_page(request, Form(upload.form, goal="list"), problem)
    return _replace_page(request, source, upload.form, problem)


@router.post("/sources/upload")
def upload_list(request: Request, user: CurrentUser, upload: SentUpload) -> Response:
    return _take_upload(request, user, upload, None)


def _replace_page(
    request: Request, source: SourceView, form: Form, problem: Problem | None = None
) -> Response:
    return render(request, "source_list.html", source=source, form=form, problem=problem)


@router.get("/sources/{source_id}/list")
def new_list(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    """Another list for a source that is one."""
    source = sources_of(request).get(source_id)
    _refuse_change(source, user)
    if source.kind != "list":
        return see_other(f"/sources/{source_id}")
    return _replace_page(request, source, Form())


@router.post("/sources/{source_id}/upload")
def upload_new_list(
    request: Request, user: CurrentUser, source_id: RowId, upload: SentUpload
) -> Response:
    source = sources_of(request).get(source_id)
    _refuse_change(source, user)
    if source.kind != "list":
        return see_other(f"/sources/{source_id}")
    return _take_upload(request, user, upload, source)


def _upload_gone(request: Request, user: UserView, token: str) -> Response:
    """The list does not wait any more. The second one of two clicks goes where the first one
    goes."""
    source_id = uploads_of(request).source_of(user.id, token)
    return see_other("/sources?note=upload_gone" if source_id is None else f"/sources/{source_id}")


def _columns_page(
    request: Request, waiting: WaitingList, form: Form, problem: Problem | None = None
) -> Response:
    return render(request, "source_columns.html", waiting=waiting, form=form, problem=problem)


@router.get("/sources/upload/{token}")
def choose_columns(request: Request, user: CurrentUser, token: str) -> Response:
    waiting = uploads_of(request).find(user.id, token)
    if waiting is None:
        return _upload_gone(request, user, token)
    title = "" if waiting.title_column is None else str(waiting.title_column)
    url = "" if waiting.url_column is None else str(waiting.url_column)
    form = Form(name=waiting.name, url_column=url, title_column=title, others="on")
    return _columns_page(request, waiting, form)


@router.post("/sources/upload/{token}")
def take_list(request: Request, user: CurrentUser, token: str, form: SentForm) -> Response:
    """The pages of the list become a new source, or the pages of the one it is for."""
    with uploads_of(request).reading:
        return _take_list(request, user, token, form)


def _take_list(request: Request, user: UserView, token: str, form: Form) -> Response:
    uploads, service = uploads_of(request), sources_of(request)
    waiting = uploads.find(user.id, token)
    table = None if waiting is None else uploads.table(waiting)
    if waiting is None or table is None:
        with uploads.creating:  # the first one of two clicks may be about to store its source
            return _upload_gone(request, user, token)
    url_column, title_column = whole_number(form["url_column"]), whole_number(form["title_column"])
    if url_column is None or max(url_column, title_column or 0) >= len(table.columns):
        text = translate(language_of(request), "source_input.column_missing")
        return _columns_page(request, waiting, form, Problem(422, text, "url_column"))
    others = range(len(table.columns)) if form["others"] == "on" else ()
    # The title, too, so that it can go into a field of the metadata.
    keep = [one for one in others if one != url_column]
    pages, without = found_pages(table, url_column, title_column, keep)
    if not pages:
        # With a single column there is nothing to choose.
        key, field = ("no_addresses", "url_column") if len(table.columns) > 1 else ("no_list", None)
        text = translate(language_of(request), f"source_input.{key}")
        return _columns_page(request, waiting, form, Problem(422, text, field))
    source_id = waiting.source_id
    if source_id is None:
        with uploads.creating:
            if uploads.find(user.id, token) is None:  # the second one of two clicks
                return _upload_gone(request, user, token)
            try:
                source_id = service.create(_draft_for_list(form["name"], waiting.order), user.id)
            except SourceInputError as error:
                return _columns_page(request, waiting, form, _input_problem(request, error))
            uploads.took(waiting, source_id)
            if waiting.order is not None:
                added = service.replace_list(source_id, pages, user.id)
                begin_order(request, user, source_id, waiting.order)
                return see_other(way_to_order(source_id, waiting.order, added, without))
    try:
        added = service.replace_list(source_id, pages, user.id)
    except SourceBusyError:
        if uploads.find(user.id, token) is None:
            return _upload_gone(request, user, token)
        return _columns_page(request, waiting, form, _busy(request))
    uploads.took(waiting, source_id)
    counts = _counts(added, without, is_new=waiting.source_id is None)
    return see_other(f"/sources/{source_id}?{counts}")


def _counts(added: Added, without: Sequence[int], *, is_new: bool) -> str:
    """What `list_news_in` reads from an address."""
    return urlencode(
        {
            "list": "new" if is_new else "again",
            "added": added.added,
            "known": added.known,
            "invalid": added.invalid + len(without),
            "over": added.over_limit,
            "rows": ",".join(map(str, without[:NAMED_ROWS])),
        }
    )


def _draft_for_list(name: str, order: OrderWish | None) -> SourceDraft:
    if order is None:
        return SourceDraft("list", name=name)
    return SourceDraft(
        "list",
        name=name,
        purpose="once",
        with_metadata=order.with_metadata,
        format=order.format,
        # Nobody looks at pictures who wants only the texts.
        preview="page_or_screenshot" if order.with_metadata else "none",
    )


def begin_order(request: Request, user: UserView, source_id: int, order: OrderWish) -> None:
    """Nothing is left to ask, unless metadata are wanted."""
    if order.with_metadata:
        return
    try:
        sources_of(request).start_run(source_id, user.id, only_unread=True)
    except NothingToReadError:  # no address of the list is one that can be read
        return
    wake_dispatcher(request)


def make_order(
    request: Request,
    user: UserView,
    name: str,
    pages: Sequence[FoundPage],
    order: OrderWish,
) -> tuple[int, Added]:
    """A list that is read once, and begins at once. `SourceInputError`."""
    service = sources_of(request)
    source_id = service.create(_draft_for_list(name, order), user.id)
    added = service.replace_list(source_id, pages, user.id)
    begin_order(request, user, source_id, order)
    return source_id, added


def way_to_order(source_id: int, order: OrderWish, added: Added, without: Sequence[int]) -> str:
    """Where the files will be, with a word about what was left out of the list."""
    base = f"/sources/{source_id}"
    if not added.added:
        return f"{base}?{_counts(added, without, is_new=True)}"
    path = f"{base}/{'metadata' if order.with_metadata else 'results'}"
    if added.known or added.invalid or added.over_limit or without:
        return f"{path}?{_counts(added, without, is_new=True)}"
    return path


# The search for pages


@router.post("/sources/{source_id}/discover")
def discover(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    service = discoveries_of(request)
    if sources_of(request).get(source_id).kind != "list":
        try:
            service.begin(source_id, user.id)
        except SourceBusyError:
            latest = service.latest(source_id)
            if latest is None or latest.state not in OPEN_DISCOVERY:  # else two clicks
                return pages_page(request, source_id, _busy(request))
    return see_other(f"/sources/{source_id}")


@router.post("/sources/{source_id}/terms")
def search_for(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Search the same websites for other words."""
    service = sources_of(request)
    if service.get(source_id).kind != "search":
        return see_other(f"/sources/{source_id}")
    try:
        service.search_for(source_id, terms_in(form["terms"]))
    except SourceInputError as error:
        problem = replace(_input_problem(request, error), field=None)
        return pages_page(request, source_id, problem)
    except SourceBusyError:
        return pages_page(request, source_id, _busy(request))
    return discover(request, user, source_id)


@router.post("/sources/{source_id}/discover/http")
def discover_with_http(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    """Look for the pages at http://, for a website that has nothing at https://. A chat that has
    asked for it goes on once they are found."""
    service = sources_of(request)
    source = service.get(source_id)
    address = source.start_url or ""
    if address.startswith("https://"):
        draft = replace(_draft_of(source), start_url=f"http://{address.removeprefix('https://')}")
        try:
            service.update(source_id, draft, user.id)
        except SourceBusyError:
            return pages_page(request, source_id, _busy(request))
    answer = discover(request, user, source_id)
    chat_id = whole_number(form["chat"])
    if chat_id is None or answer.status_code != HTTPStatus.SEE_OTHER:
        return answer
    chats_of(request).follow_search(chat_id, user.id, source_id)
    return see_other(form["next"] if is_local_path(form["next"]) else f"/chats/{chat_id}")


# How the pages are read


def _draft_of(source: SourceView) -> SourceDraft:
    names = [field.name for field in dataclasses.fields(SourceDraft)]
    return SourceDraft(**{name: getattr(source, name) for name in names})


def _form_of(source: SourceView) -> Form:
    return Form(
        {} if source.search is None else _search_form(source.search),
        wish=source.wish or "",
        name=source.name,
        start_url=source.start_url or "",
        overview_urls="\n".join(source.overview_urls),
        scope=source.scope,
        max_pages=str(source.max_pages),
        depth=str(source.depth),
        format=source.format,
        mode=source.mode,
        languages=", ".join(source.languages),
        pages_per_minute=str(source.pages_per_minute),
        pages_at_once=str(source.pages_at_once),
        contract="on" if source.contract else "",
        contract_note=source.contract_note or "",
        preview=source.preview,
        preview_public="on" if source.preview_public else "",
        which="unread",
    )


def _number(form: Form, name: str) -> int:
    """What is no number is out of every range, so the service refuses it in its turn."""
    number = whole_number(form[name].strip())
    return -1 if number is None else number


def _changed(draft: SourceDraft, form: Form, *names: str) -> SourceDraft | None:
    """The draft with the fields ``names`` of the form; None if a choice is none of ours."""
    if any(form[name] not in _CHOICES[name] for name in names if name in _CHOICES):
        return None
    values: dict[str, Any] = {}
    if form["preview"]:  # a form from before an update has neither field
        if form["preview"] not in _CHOICES["preview"]:
            return None
        values = {"preview": form["preview"], "preview_public": form["preview_public"] == "on"}
    for name in names:
        if name in ("max_pages", "depth", "pages_per_minute", "pages_at_once"):
            values[name] = _number(form, name)
        elif name == "overview_urls":
            values[name] = form[name].split()
        elif name == "languages":
            values[name] = tuple(form[name].replace(",", " ").split())
        else:
            values[name] = form[name]
    values["contract"] = form["contract"] == "on"  # the service refuses it for anybody but admins
    values["contract_note"] = form["contract_note"]
    return replace(draft, **values)


_READING: Final = ("format", "mode", "languages", "pages_per_minute", "pages_at_once")
_SEARCHING: Final = ("start_url", "overview_urls", "scope", "max_pages", "depth")


def _pages_of(card: SourceCard, which: str) -> int:
    return card.selected if which == "all" else card.unread


def _start_page(
    request: Request, source_id: int, form: Form | None, problem: Problem | None = None
) -> Response:
    values = head_values(request, source_id, "pages")
    card: SourceCard = values["card"]
    if form is None:
        form = _form_of(card.source)
        if card.is_new and not card.source.with_metadata:  # nobody looks at pictures then
            form["preview"] = "none"
    if not card.unread and card.selected:
        form = Form(form, which="all")
    pages = _pages_of(card, form["which"])
    per_minute = whole_number(form["pages_per_minute"].strip()) or card.source.pages_per_minute
    at_once = whole_number(form["pages_at_once"].strip()) or card.source.pages_at_once
    if values["is_new"] and not card.source.is_order:
        schedule = form if "every" in form else schedule_form(card.source)
        values |= schedule_values(request, card.source, schedule) | {"schedule": schedule}
    values |= {
        "form": form,
        "choices": _CHOICES,
        "limits": _LIMITS,
        "links": links_to_stop(request, card.source),
        "estimate": estimate(
            request,
            card,
            pages,
            per_minute=per_minute,
            at_once=at_once,
            browser=(form["mode"] or card.source.mode) == "browser",
            # Without its fields the form is that of a user, who cannot change it.
            contract=form["contract"] == "on" if form["mode"] else card.source.contract,
        ),
        "offer": offer_of(request, card.source, pages) if card.source.llm_enabled else None,
        "read_again": pages > values["fresh"],
    }
    if for_live_part(request):
        return render(request, "_estimate.html", **values)
    if not card.selected and card.source.removing_at is None:
        return see_other(f"/sources/{source_id}")
    return source_page(request, "source_start.html", values, problem)


@router.get("/sources/{source_id}/start")
def start_page(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """Step 4. The estimate alone, for the values in the address, when htmx asks for it."""
    if for_live_part(request):
        return _start_page(request, source_id, Form(request.query_params))
    form = None
    if request.query_params.get("which") == "all":  # to read again with another selector
        form = Form(_form_of(sources_of(request).get(source_id)), which="all")
    return _start_page(request, source_id, form)


@router.post("/sources/{source_id}/start")
def start_run(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    service = sources_of(request)
    if not form["preview"]:
        service.leave_out_pictures(source_id)
    source = service.get(source_id)
    if not source.contract or user.role == "admin":  # else the form has no fields
        draft = _changed(_draft_of(source), form, *_READING)
        if draft is None:
            return _start_page(request, source_id, None, incomplete(request))
        try:
            service.update(source_id, draft, user.id)
        except SourceInputError as error:
            return _start_page(request, source_id, form, _input_problem(request, error))
        except SourceBusyError:
            return _start_page(request, source_id, form, _busy(request))
        if "every" in form and not source.is_order:  # the last question about a new one
            try:
                wanted = schedule_of(form)
                if schedule_of(schedule_form(source)) != wanted:
                    set_schedule(request, user, source_id, wanted)
            except ScheduleInputError as error:
                problem = schedule_problem(language_of(request), form, error)
                return _start_page(request, source_id, form, problem)
            except SourceBusyError:
                return _start_page(request, source_id, form, _busy(request))
    try:
        service.start_run(source_id, user.id, only_unread=form["which"] != "all")
    except NothingToReadError:
        text = translate(language_of(request), "problem.nothing_to_read")
        return pages_page(request, source_id, Problem(409, text))
    except SourceBusyError:
        if stage_of(request, service.card(source_id)) in ("reading", "paused"):  # two clicks
            return see_other(f"/sources/{source_id}/runs?note=reading")
        return _start_page(request, source_id, form, _busy(request))
    wake_dispatcher(request)
    # Whoever wants the pages of an order waits for its files.
    return see_other(f"/sources/{source_id}/{'results' if source.is_order else 'runs'}")


# The other tabs


def _run_values(request: Request, source_id: int) -> dict[str, Any]:
    found = jobs_service(request).list(source_id=source_id, rows=_JOBS_SHOWN)
    path = f"/sources/{source_id}/runs"
    # The cards of the update and of the language model below say it of these.
    quiet: tuple[JobKind, ...] = ("update", "describing")
    rows = job_table(request, found.items, path, with_source=False, quiet=quiet)
    return {"found": found, "job_rows": rows}


def runs_page(request: Request, source_id: int, problem: Problem | None = None) -> Response:
    place = place_of(request, request.query_params)
    if problem is None and (
        elsewhere := other_rows(request, place, f"/sources/{source_id}/runs?page={place.page}")
    ):
        return elsewhere
    values = head_values(request, source_id, "runs") | _run_values(request, source_id)
    values |= job_values(request, values["source"])
    values |= update_values(request, values["source"], place)
    values["reading_already"] = request.query_params.get("note") == "reading"
    values["asked_already"] = request.query_params.get("note") == "asked"
    return source_page(request, "source_runs.html", values, problem)


@router.get("/sources/{source_id}/runs")
def source_runs(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    return runs_page(request, source_id)


@router.get("/sources/{source_id}/runs/live")
def source_runs_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/runs")
    source = sources_of(request).get(source_id)
    return render(request, "_source_jobs.html", source=source, **_run_values(request, source_id))


@router.get("/sources/{source_id}/head")
def source_head(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The head as a live part of its own, on the tabs that are not live as a whole."""
    asked = request.query_params.get("tab")
    tab: Tab = next((one for one in TABS if one == asked), "pages")
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}")
    return render(request, "_source_head.html", **head_values(request, source_id, tab))


def settings_page(
    request: Request,
    source_id: int,
    form: Form | None = None,
    problem: Problem | None = None,
    schedule: Form | None = None,
) -> Response:
    values = head_values(request, source_id, "settings")
    schedule = schedule or schedule_form(values["source"])
    values |= schedule_values(request, values["source"], schedule)
    values |= {
        "form": form or _form_of(values["source"]),
        "choices": _CHOICES,
        "limits": _LIMITS,
        "links": links_to_stop(request, values["source"]),
        "hit_languages": _LANGUAGES,
        **{"judge": caller_of(request).state(), "judge_calls": CAP.calls},
        "schedule": schedule,
        "workers": worker_choice(worker_names(request), source_id, values["source"].worker_ids),
        "saved": next(
            (
                one
                for one in ("1", "schedule", "workers", "keep")
                if one == request.query_params.get("saved")
            ),
            "",
        ),
    }
    return source_page(request, "source_settings.html", values, problem)


@router.get("/sources/{source_id}/settings")
def source_settings(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    return settings_page(request, source_id)


@router.post("/sources/{source_id}/settings")
def change_source(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    service = sources_of(request)
    source = service.get(source_id)
    names = ("name", *_READING, *(_SEARCHING if source.kind == "website" else ()))
    draft = _changed(_draft_of(source), form, *names)
    if draft is None:
        return settings_page(request, source_id, problem=incomplete(request))
    if source.kind == "search":
        draft = replace(draft, search=_order_of(form))
    # Without a language model the form has no field for it.
    wish = _wish_of(form) if source.kind == "search" and "wish" in form else None
    try:
        service.update(source_id, draft, user.id, wish=wish)
    except SourceInputError as error:
        return settings_page(request, source_id, form, _input_problem(request, error))
    except SourceBusyError:
        return settings_page(request, source_id, form, _busy(request))
    return see_other(f"/sources/{source_id}/settings?saved=1")


@router.post("/sources/{source_id}/workers")
def change_workers(
    request: Request, _user: AdminUser, source_id: RowId, form: SentForm
) -> Response:
    """From the settings, or from a job, to which it leads back. Only admins see the workers."""
    wanted: list[int] | None = None
    if form["which"] != "all":
        wanted = [id for one in form.all("workers") if (id := whole_number(one)) is not None]
    try:
        sources_of(request).set_workers(source_id, wanted)
    except SourceInputError as error:
        return settings_page(request, source_id, problem=_input_problem(request, error))
    except SourceBusyError:
        return settings_page(request, source_id, problem=_busy(request))
    if form["next"]:
        return see_other(way_back(form))
    return see_other(f"/sources/{source_id}/settings?saved=workers#workers")


@router.post("/sources/{source_id}/remove")
def remove_source(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    service = sources_of(request)
    source = service.get(source_id)
    _refuse_change(source, user)
    if form["sure"] != "yes":
        language = language_of(request)
        return render(
            request,
            "confirm.html",
            question=translate(language, "source.remove_title", name=source.name),
            consequence=translate(
                language, "order.remove_text" if source.is_order else "source.remove_text"
            ),
            yes=translate(language, "source.remove_yes"),
            action=f"/sources/{source_id}/remove",
            return_to=f"/sources/{source_id}/settings",
        )
    try:
        begin_removal(service, source_id, user.id)
    except SourceBusyError:
        if service.get(source_id).removing_at is None:  # else it is at work already
            text = translate(language_of(request), "problem.source_busy_remove")
            return settings_page(request, source_id, problem=Problem(409, text))
    gone = all(card.source.id != source_id for card in service.list_sources())
    base = "/orders" if source.is_order else "/sources"
    return see_other(f"{base}?note={'removed' if gone else 'removing'}")

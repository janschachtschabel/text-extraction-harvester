"""What all pages of a source have in common: the head with its state, numbers and buttons."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.jobs.views import Job
from harvester.metadata.service import MetadataService
from harvester.proposals.kinds import Selection
from harvester.proposals.service import ProposalService, ProposalView
from harvester.queue.store import RunView, WaitReason
from harvester.records.service import RecordService
from harvester.rules.news import RuleNews
from harvester.rules.service import RulesService
from harvester.sources.discovery import DiscoveryService, DiscoveryView
from harvester.sources.reading import least_minutes
from harvester.sources.service import SourceCard, SourceService, SourceView
from harvester.ui.chat_column import open_chat
from harvester.ui.forms import Problem, whole_number
from harvester.ui.i18n import CATALOGUES
from harvester.ui.job_rows import JobTable, job_table, jobs_service
from harvester.ui.proposal_tree import taken_of
from harvester.ui.routes_workers import queue_of, workers_of
from harvester.ui.session import language_of, see_other, visitor
from harvester.ui.templating import render
from harvester.ui.update_report import report_of
from harvester.updates.service import OPEN, UpdateService
from harvester.workers.service import WorkerView

# What a reader sees first of a source; texts `source_state.<key>`.
type Stage = Literal[
    "removing",
    "removal_broken",
    "reading",
    "paused",
    "searching",
    "empty",  # no pages yet
    "choose",  # nothing is ticked
    "ready",  # ticked pages wait to be read for the first time
    "read",
]
type Tab = Literal["pages", "metadata", "results", "runs", "statistics", "settings"]
TABS: Final[tuple[Tab, ...]] = (
    *("pages", "metadata", "results"),
    *("runs", "statistics", "settings"),
)
CHOOSE_PAGES: Final = "choose"  # `?note=`: the set is saved, and no page is chosen yet
_MOST_WAITING: Final = 3  # sources on their way that are offered the set
OPEN_DISCOVERY: Final = ("waiting", "running")


def sources_of(request: Request) -> SourceService:
    service: SourceService = request.app.state.sources
    return service


def discoveries_of(request: Request) -> DiscoveryService:
    service: DiscoveryService = request.app.state.discoveries
    return service


def records_of(request: Request) -> RecordService:
    service: RecordService = request.app.state.records
    return service


def updates_of(request: Request) -> UpdateService:
    service: UpdateService = request.app.state.updates
    return service


def rules_of(request: Request) -> RulesService:
    service: RulesService = request.app.state.rules
    return service


@dataclass(frozen=True)
class MetadataNews:
    """Why the metadata of the records are not what the source asks for now, and what its rules
    do not cope with."""

    stale: int  # records to compute again
    unread: int  # records to read again, since a selector is new
    rules: RuleNews
    broken: Sequence[str]  # the names of the fields whose place is empty now


def metadata_news(request: Request, source_id: int) -> MetadataNews:
    rules, broken = rules_of(request).news([source_id]).get(source_id, RuleNews()), list[str]()
    if rules.broken:
        source, language = sources_of(request).get(source_id), language_of(request)
        metadata: MetadataService = request.app.state.metadata
        fields = metadata.get_set(source.metadata_set_id).definition.fields_for(source.extension)
        lost = dict(rules.broken)
        broken = [one.label.get(language) or one.key for one in fields if one.key in lost]
    stale = records_of(request).stale_count(source_id)
    return MetadataNews(stale, sources_of(request).read_before_selectors(source_id), rules, broken)


def may_change(source: SourceView, user: UserView) -> bool:
    """Whether the user may change or remove the source, or give it another list. Everybody may
    search, choose and read."""
    return user.role == "admin" or not source.contract


def sources_for_set(request: Request, user: UserView, set_id: int) -> list[tuple[int, str]]:
    """The sources that are being set up and can take the set at once, the last ones first."""
    found = [
        one
        for one in sources_of(request).list_sources()
        if one.last_run is None
        and one.selected
        and one.source.removing_at is None
        and one.source.metadata_set_id != set_id
        and may_change(one.source, user)
    ]
    found.sort(key=lambda one: one.active_at, reverse=True)
    return [(one.source.id, one.source.name) for one in found[:_MOST_WAITING]]


def links_to_stop(request: Request, source: SourceView) -> int:
    """The stable links that contract mode would stop."""
    if source.contract:
        return 0
    return sum(not one.is_stopped for one in request.app.state.feeds.list(source.id))


def is_being_removed(request: Request, source: SourceView) -> bool:
    """Whether a removal is at work, and not one that was broken off."""
    return source.removing_at is not None and source.id in queue_of(request).changing_sources


def stage_of(request: Request, card: SourceCard) -> Stage:
    if card.source.removing_at is not None:
        return "removing" if is_being_removed(request, card.source) else "removal_broken"
    if card.last_run is not None and card.last_run.state in ("active", "paused"):
        return "reading" if card.last_run.state == "active" else "paused"
    if card.running:
        return "searching"
    if not card.found:
        return "empty"
    if not card.selected:
        return "choose"
    return "ready" if card.unread > card.failed else "read"


def after_metadata(card: SourceCard) -> str:
    """The next step on the way to a new source. The set may be chosen before the pages, which
    come next then."""
    return f"/sources/{card.source.id}{'/start' if card.selected else f'?note={CHOOSE_PAGES}'}"


def undecided_of(card: SourceCard) -> int:
    """The new pages that no rule covers, so that somebody has to decide."""
    return 0 if card.source.removing_at is not None else card.news


@dataclass(frozen=True)
class SearchNews:
    """What to say about the last search for pages."""

    view: DiscoveryView
    more_pages: bool  # it stopped at a limit, so the website may have more
    notes: Sequence[str]  # its other warnings; texts `search_note.<code>`
    page_errors: Sequence[str]  # of the start page: `error.<code>.what`
    advice: str | None  # a better text than `error.<code>.do`
    try_http: bool = False  # the website may have nothing at https://


_UNREACHED: Final = frozenset({"connection_error", "timeout"})
_LIMITS: Final = frozenset({"max_pages_reached", "page_limit_reached"})


def may_have_http(source: SourceView, error: str | None) -> bool:
    """Whether the website may answer at http://, since nothing was reached at https://."""
    return (source.start_url or "").startswith("https://") and error in _UNREACHED


def _search_news(view: DiscoveryView | None, source: SourceView) -> SearchNews | None:
    if view is None:
        return None
    known = CATALOGUES["en"]
    # That a worker allows less than was asked for matters only when it was not enough.
    warnings = [one for one in view.warnings if one != "limits_lowered" and one not in _LIMITS]
    advice = f"search_advice.{view.error_code}"
    return SearchNews(
        view,
        "max_pages_reached" in view.warnings,
        [one for one in view.warnings if one == "page_limit_reached"]
        + [one for one in warnings if f"search_note.{one}" in known],
        [one for one in warnings if f"search_note.{one}" not in known],
        advice if advice in known and source.kind == "website" else None,
        may_have_http(source, view.error_code),
    )


def _head_jobs(request: Request, source_id: int, tab: Tab) -> JobTable:
    """What runs for the source, with its buttons. One tab has them all below the head, and on some
    the judgement has a place of its own."""
    found: Sequence[Job] = ()
    if tab != "runs":
        found = jobs_service(request).list(source_id=source_id, is_open=True).items
    if tab == "pages":
        found = [one for one in found if one.kind != "choosing"]
    path = f"/sources/{source_id}" + ("" if tab == "pages" else f"/{tab}")
    return job_table(request, found, path, with_source=False, prefix="head")


@dataclass(frozen=True)
class ToConfirm:
    """A proposal for the selection that waits for a decision, so nothing else is next."""

    path: str  # the page with its tree
    pages: int | None  # that it would select; None: it is about what to leave out
    form: str = ""  # the id of the form that confirms it, on the page that has it


def to_confirm(view: ProposalView, form: str = "") -> ToConfirm:
    payload = view.payload
    pages = None
    if isinstance(payload, Selection) and payload.among != "selected":
        pages = sum(map(taken_of, payload.lines))
    return ToConfirm(f"/sources/{view.source_id}?proposal={view.id}", pages, form)


def _waiting(request: Request, source_id: int) -> ToConfirm | None:
    """The one that the page with the tree would show, see `suggestion_of`."""
    user, chat = visitor(request), open_chat(request)
    if user is None:
        return None
    proposals: ProposalService = request.app.state.proposals
    view = proposals.open_for(source_id, user.id, "selection")
    if view is None or (view.chat_id is not None and (chat is None or chat.id != view.chat_id)):
        return None
    return to_confirm(view)


def head_values(request: Request, source_id: int, tab: Tab) -> dict[str, Any]:
    card = sources_of(request).card(source_id)
    stage = stage_of(request, card)
    search = _search_news(discoveries_of(request).latest(source_id), card.source)
    runs: list[RunView] = []
    if stage in ("reading", "paused"):
        runs = queue_of(request).runs(source_id=source_id, limit=1)
    # A source has at most one that is open, and that is the newest.
    updates = updates_of(request).list(source_id, limit=2)
    over = next((one for one in updates if one.state not in OPEN), None)
    return {
        "card": card,
        "source": card.source,
        "stage": stage,
        "search": search,
        "searching": search is not None and search.view.state in OPEN_DISCOVERY,
        "run": runs[0] if runs else None,
        "fresh": max(card.unread - card.failed, 0),  # to be read for the first time
        "undecided": undecided_of(card),
        "has_file": request.app.state.exports.last_ready(source_id) is not None,
        "update": updates[0] if updates and updates[0].state in OPEN else None,
        "last_update": report_of(language_of(request), over) if over else None,
        "tab": tab,
        "head_jobs": _head_jobs(request, source_id, tab),
        "tabs": TABS,
        "is_new": card.is_new,
        "feed_count": len(request.app.state.feeds.list(source_id)),
        "to_confirm": _waiting(request, source_id) if tab != "pages" else None,
    }


_COUNTS: Final = ("added", "known", "invalid", "over")
NAMED_ROWS: Final = 10  # of those that were left out of a list


def list_news_in(request: Request) -> dict[str, Any] | None:
    """What the address says of an upload that has just been taken in: `_list_news.html`."""
    query = request.query_params
    if query.get("list") not in ("new", "again"):
        return None
    counts = {name: whole_number(query.get(name, "")) or 0 for name in _COUNTS}
    named = [whole_number(one) for one in query.get("rows", "").split(",")[:NAMED_ROWS]]
    rows = [str(one) for one in named if one]
    return counts | {"again": query["list"] == "again", "rows": rows}


def source_page(
    request: Request, part: str, values: dict[str, Any], problem: Problem | None = None
) -> Response:
    """A page of a source around the template ``part``."""
    if values["source"].removing_at is not None:
        return see_other("/sources")
    if request.method != "GET":
        tab = "" if values["tab"] == "pages" else f"/{values['tab']}"
        values = {"return_to": f"/sources/{values['source'].id}{tab}"} | values
    asks_pages = request.query_params.get("note") == CHOOSE_PAGES and not values["card"].selected
    values = {"choose_pages": asks_pages} | values
    return render(request, "source.html", part=part, problem=problem, **values)


def able_workers(
    request: Request,
    *,
    browser: bool = False,
    contract: bool = False,
    search: bool = False,
    chosen: Collection[int] | None = None,
) -> tuple[list[WorkerView], WaitReason | None]:
    """The workers that can read such pages or can search the web, or why there is none.
    ``chosen``: the only ones that a source allows."""
    able = [one for one in workers_of(request).list_workers() if one.enabled]
    missing: WaitReason | None = None if able else "no_worker"
    if contract and able:
        able = [one for one in able if one.version is None or one.can_unblock]
        missing = None if able else "no_contract_worker"
    if browser and able:
        able = [one for one in able if one.version is None or one.features.browser]
        missing = None if able else "no_browser_worker"
    if search and able:
        able = [one for one in able if one.version is None or one.features.search]
        missing = None if able else "no_search_worker"
    if chosen is not None and able:
        able = [one for one in able if one.id in chosen]
        missing = None if able else "no_chosen_worker"
    return able, missing


# How long reading takes


@dataclass(frozen=True)
class Estimate:
    pages: int
    minutes: int  # at least
    missing: WaitReason | None  # why no worker can do it


def estimate(
    request: Request,
    card: SourceCard,
    pages: int,
    *,
    per_minute: int,
    at_once: int,
    browser: bool,
    contract: bool,
) -> Estimate:
    """The least time for ``pages`` of the selected ones, see `least_minutes`."""
    able, missing = able_workers(
        request, browser=browser, contract=contract, chosen=card.source.worker_ids
    )
    minutes = least_minutes(
        *(pages, card.selected, sources_of(request).tree(card.source.id), able),
        per_minute=per_minute,
        at_once=at_once,
    )
    return Estimate(pages, minutes, missing)

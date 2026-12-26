"""Sources, their pages and the selection.

Every page stores its decision, so the tree, the lists and the counters are plain queries. A tick
changes all pages it is about in one statement; a page that is found later asks the rules once.

All methods use the database and block, so async code calls them in a thread.
"""

import hashlib
import itertools
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal, cast
from urllib.parse import urlsplit

import structlog
from pydantic import ValidationError
from sqlalchemy import (
    ColumnElement,
    ColumnExpressionArgument,
    Select,
    and_,
    bindparam,
    case,
    delete,
    exists,
    false,
    func,
    insert,
    not_,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from harvester.accounts.models import User
from harvester.db import Database, contains, in_address
from harvester.feeds.models import Feed
from harvester.llm.errors import ProfileNotFoundError
from harvester.llm.models import LlmJob, LlmProfile
from harvester.metadata.definition import SetDefinition
from harvester.metadata.errors import (
    ExtensionNotFoundError,
    MetadataInputError,
    SetNotFoundError,
)
from harvester.metadata.models import MetadataSet, is_set_of, mark_due
from harvester.previews.paths import PreviewMode
from harvester.queue.models import Run
from harvester.queue.store import QueueStore, RunState
from harvester.records.models import Record
from harvester.sources.errors import (
    AdminNeededError,
    InputProblem,
    NodeNotFoundError,
    NothingToReadError,
    SourceBusyError,
    SourceChangedError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.models import Discovery, Page, SelectionRule, Source
from harvester.sources.origins import LISTS, is_listing, kind_of
from harvester.sources.search import SearchOrder, checked, covers, domain_of
from harvester.sources.tree import (
    MAX_ROWS,
    Decision,
    Rules,
    TreeNode,
    below,
    children,
    count_news,
    covered,
    decide,
    find,
    host_name,
    is_news,
    origins_in,
    rule_for,
    shown_title,
)
from harvester.sources.urls import clean_url, name_of, node_of, url_key
from harvester.workers.client import (
    MAX_SELECTORS,
    ExtractOptions,
    Format,
    Mode,
    Scope,
    Selector,
)
from harvester.workers.models import Worker

type SourceKind = Literal["website", "list", "search"]
# An order is read once, and a source is kept up to date.
type Purpose = Literal["once", "keep"]
type ReadState = Literal["success", "partial", "failed"]

MAX_PAGES: Final = 200_000  # of a source
# Of a selection. SQLite takes conditions that are at most 1000 deep, and each folder is one more.
MAX_CHOICES: Final = 500
SETTINGS: Final = ("name", "format", "mode", "preview", "languages", "pages_per_minute")
MAX_DEPTH: Final = 10
MAX_OVERVIEW_URLS: Final = 50
MAX_PER_MINUTE: Final = 6000
MAX_AT_ONCE: Final = 200
MAX_CAP: Final = 100_000  # USD
PAGE_SIZE: Final = 50
ASK_AGAIN: Final = timedelta(days=30)  # that updates read a page that has answered 404
LINK: Final = "link"  # the origin that says the least
_WEAK_ORIGINS: Final = {LINK: 0, "feed": 1, "overview": 1}  # any other one says more
_MAX_NAME: Final = 200
_MAX_NOTE: Final = 2000
_CHUNK: Final = 5000  # pages in one transaction
_REMOVE_CHUNK: Final = 1000  # with their records, which are larger

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SourceDraft:
    """What a user enters. Only a website has the first three fields after ``name``."""

    kind: SourceKind
    name: str = ""  # of a website, empty: its address
    start_url: str | None = None
    overview_urls: Sequence[str] = ()
    scope: Scope = "host"
    max_pages: int = 10_000
    depth: int = 5
    mode: Mode = "auto"
    format: Format = "markdown"
    languages: Sequence[str] = ()
    contract: bool = False
    contract_note: str | None = None  # needed with ``contract``
    pages_per_minute: int = 60
    pages_at_once: int = 8
    preview: PreviewMode = "page_or_screenshot"
    preview_public: bool = True  # screenshots, without a login
    search: SearchOrder | None = None  # what a search order needs, and nothing else has
    # Both only count when it is made. An order is there for the texts, unless this says otherwise.
    purpose: Purpose = "keep"
    with_metadata: bool | None = None


@dataclass(frozen=True)
class SourceView:
    id: int
    kind: SourceKind
    name: str
    start_url: str | None
    overview_urls: Sequence[str]
    scope: Scope
    max_pages: int
    depth: int
    mode: Mode
    format: Format
    languages: Sequence[str]
    contract: bool
    contract_note: str | None
    pages_per_minute: int
    pages_at_once: int
    created_by: int | None
    created_at: datetime
    updated_at: datetime
    removing_at: datetime | None  # not None: `remove` has begun, and all else is refused
    metadata_set_id: int | None  # the next six: as in `SourceMetadata`
    extension: str | None
    fixed_values: Mapping[str, Any]
    selectors: Mapping[str, Mapping[str, Any]]
    import_map: Mapping[str, str]
    rules_on: bool  # else the selectors are only kept
    value_map: Mapping[str, Mapping[str, str | None]]  # as in `Source`
    preview: PreviewMode
    preview_public: bool
    search: SearchOrder | None  # only of a search order
    llm_enabled: bool  # the next three: as in `SourceLlm`
    llm_profile_id: int | None
    llm_cap: Decimal | None
    # As in `updates.schedule.Schedule`:
    schedule: Literal["never", "daily", "weekly", "monthly", "yearly"]
    schedule_at: str | None
    schedule_day: int | None
    schedule_month: int | None
    next_update_at: datetime | None  # None: it has no schedule
    wish: str | None  # which pages a user wants, in own words
    # Whether the language model says of each page that is read if it fits; None: nobody has
    # chosen yet, so it does not.
    check_fit: bool | None
    worker_ids: Sequence[int] | None  # that may work for it; None: all
    purpose: Purpose
    with_metadata: bool  # False: only the texts are wanted, whatever the metadata settings say

    @property
    def is_order(self) -> bool:
        """Whether it is read once, and nobody keeps it up to date."""
        return self.purpose == "once"

    @property
    def workers(self) -> frozenset[int] | None:
        """The same, as `Needs` wants it."""
        return None if self.worker_ids is None else frozenset(self.worker_ids)


@dataclass(frozen=True)
class SourceLlm:
    """Whether a language model fills what stays empty, and what one job of it may cost."""

    enabled: bool = False
    profile_id: int | None = None  # None: the one for metadata
    cap: Decimal | None = None  # USD


@dataclass(frozen=True)
class SourceMetadata:
    """Which metadata the records of a source get, and from where. The keys are those of fields;
    one that the set does not have does nothing."""

    metadata_set_id: int | None = None  # None: the template with the data of the page alone
    extension: str | None = None  # for all pages; None: as the type of content of each says
    fixed_values: Mapping[str, Any] = field(default_factory=dict)
    selectors: Mapping[str, Selector] = field(default_factory=dict)
    import_map: Mapping[str, str] = field(default_factory=dict)  # a column of the file to a key;
    # of several columns for one key, the first one that is filled counts
    rules_on: bool | None = None  # whether the selectors are used; None: as it is, but new ones are


@dataclass(frozen=True)
class Column:
    """A column of the uploaded list, which its pages have kept."""

    name: str
    example: str  # one of its cells


@dataclass(frozen=True)
class LastRun:
    id: int
    state: RunState
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class SourceCard:
    """A source with its numbers, which leave out the pages that are gone, but for their own."""

    source: SourceView
    found: int
    selected: int
    news: int  # that wait for a decision: see `is_news`
    doubtful: int  # that do not fit, as the language model says, and nobody has decided about
    kept_back: int  # those of them that are selected: see `is_given_out`
    unread: int  # selected ones that a run with ``only_unread`` would read
    read: int  # with a result, also in part
    failed: int
    gone: int  # and are in none of the other numbers
    last_run: LastRun | None
    running: bool  # a run or a discovery is not over
    active_at: datetime  # when something last happened: a run, a discovery or a change
    ai_paused: bool  # the LLM waits until somebody does something about it
    ai_active: bool  # it works, or will as soon as there are records

    @property
    def is_new(self) -> bool:
        """Whether it is on the way to its first reading."""
        return self.last_run is None and not self.read


@dataclass(frozen=True)
class FoundPage:
    """A page as it was found. ``origin`` is ``sitemap:<file name>``, ``wordpress:<post type>``,
    ``drupal:<type>``, ``feed``, ``link``, ``overview``, ``file``, ``hand`` or
    ``search:<term>``."""

    url: str
    origin: str
    title: str | None = None
    type_guess: str | None = None
    lastmod: str | None = None
    extra: Mapping[str, str] | None = None
    snippet: str | None = None


@dataclass(frozen=True)
class Added:
    """What became of found pages."""

    added: int = 0
    known: int = 0  # before, or twice among them
    invalid: int = 0
    over_limit: int = 0  # beyond `MAX_PAGES`, which counts the pages that are not gone

    def __add__(self, other: "Added") -> "Added":
        return Added(
            self.added + other.added,
            self.known + other.known,
            self.invalid + other.invalid,
            self.over_limit + other.over_limit,
        )


@dataclass(frozen=True)
class PageFilter:
    """Which pages of a source; None: any."""

    node: str | None = None  # an empty one is any, too
    below: bool = True  # with the pages below the node
    origin: str | None = None  # or a kind of page as in a row of the tree, with a node
    decision: Decision | None = None
    read_state: ReadState | Literal["unread"] | None = None
    text: str | None = None  # somewhere in the address or the title
    gone: bool | None = False
    is_news: bool = False  # only those that wait for a decision
    is_doubtful: bool = False  # only those with a `Page.doubt`


@dataclass(frozen=True)
class PageView:
    id: int
    url: str
    node: str
    origin: str
    title: str | None
    type_guess: str | None
    lastmod: str | None
    decision: Decision
    decided_by: Literal["rule", "user"] | None
    first_seen_at: datetime
    last_seen_at: datetime
    gone_at: datetime | None
    read_at: datetime | None
    read_state: ReadState | None
    error_code: str | None
    snippet: str | None
    doubt: str | None  # why it may not fit, which may be empty; None: there is no doubt
    is_news: bool  # it waits for a decision


@dataclass(frozen=True)
class Choice:
    """What to do with a row of the tree, now and later, as `decide_node` takes it."""

    node: str
    origin: str
    take: bool | None  # None: its pages are open, and wait for a decision one by one


@dataclass(frozen=True)
class Applied:
    """The pages that `SourceService.apply_selection` was about, without those that are gone."""

    selected: int = 0
    left: int = 0
    open: int = 0
    kept: int = 0  # in none of the others: a user has decided about each of them before


@dataclass(frozen=True)
class PagePage:
    items: Sequence[PageView]
    total: int
    page: int  # from 1
    pages: int  # at least 1


def _checked(draft: SourceDraft) -> dict[str, Any]:
    """The columns for a draft."""
    start_url: str | None = None
    overview: list[str] = []
    if draft.kind == "website":
        if not (draft.start_url or "").strip():
            raise SourceInputError("start_url_missing")
        start_url = clean_url(draft.start_url or "")
        if start_url is None:
            raise SourceInputError("start_url_invalid")
        cleaned = [clean_url(url) for url in draft.overview_urls]
        overview = list(dict.fromkeys(url for url in cleaned if url is not None))
        if None in cleaned or len(overview) > MAX_OVERVIEW_URLS:
            raise SourceInputError("overview_urls_invalid")
    search = None
    if draft.kind == "search":
        search = checked(draft.search or SearchOrder(()))
        # An agreement is with one website, and a search leads to any.
        draft = replace(draft, name=draft.name.strip() or _search_name(search), contract=False)
    name = draft.name.strip() or (name_of(start_url)[:_MAX_NAME] if start_url else None)
    if not name:
        raise SourceInputError("name_missing")
    if len(name) > _MAX_NAME or not name.isprintable():
        raise SourceInputError("name_invalid")
    ranges: tuple[tuple[int, int, int, InputProblem], ...] = (
        (1, draft.max_pages, MAX_PAGES, "max_pages_range"),
        (0, draft.depth, MAX_DEPTH, "depth_range"),
        (1, draft.pages_per_minute, MAX_PER_MINUTE, "pages_per_minute_range"),
        (1, draft.pages_at_once, MAX_AT_ONCE, "pages_at_once_range"),
    )
    for least, value, most, problem in ranges:
        if not least <= value <= most:
            raise SourceInputError(problem)
    note = (draft.contract_note or "").strip()
    if draft.contract and not 0 < len(note) <= _MAX_NOTE:
        raise SourceInputError("contract_note_missing")
    try:
        _options(draft)
    except ValidationError as error:
        field = error.errors()[0]["loc"][0]
        raise SourceInputError(cast(InputProblem, f"{field}_invalid")) from None
    return {
        "kind": draft.kind,
        "name": name,
        "start_url": start_url,
        "overview_urls": overview,
        "scope": draft.scope,
        "max_pages": draft.max_pages,
        "depth": draft.depth,
        "mode": draft.mode,
        "format": draft.format,
        "languages": list(draft.languages),
        "contract": draft.contract,
        "contract_note": note if draft.contract else None,
        "pages_per_minute": draft.pages_per_minute,
        "pages_at_once": draft.pages_at_once,
        "preview": draft.preview,
        "preview_public": draft.preview_public,
        "search": None if search is None else search.stored(),
    }


def _search_name(order: SearchOrder) -> str:
    if len(order.allowed) != 1:
        return order.terms[0]
    return f"{order.terms[0][:100]} · {host_name(order.allowed[0])}"[:_MAX_NAME]


def _place_of(url: str) -> tuple[str, str, str]:
    """What tells one website from another: neither ``www.`` nor ``http`` or ``https`` does."""
    parts = urlsplit(url)
    return parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/"), parts.query


def _free_name(session: Session, name: str) -> str:
    """``name``, or "name (2)" if a source has it."""
    taken = set(
        session.scalars(select(Source.name).where(Source.name.startswith(name, autoescape=True)))
    )
    if name not in taken:
        return name
    stem = name[: _MAX_NAME - 8]
    return next(one for number in itertools.count(2) if (one := f"{stem} ({number})") not in taken)


def check_draft(draft: SourceDraft) -> None:
    """`SourceInputError` if no source can be made from it."""
    _checked(draft)


def _options(
    source: SourceDraft | Source, selectors: Mapping[str, Mapping[str, Any]] | None = None
) -> ExtractOptions:
    """``selectors``: by the keys of the fields."""
    # The worker takes only plain names, and the keys have signs like ":".
    named = {f"f{number}": key for number, key in enumerate(selectors or {}, 1)}
    return ExtractOptions(
        mode=cast(Mode, source.mode),
        format=cast(Format, source.format),
        languages=tuple(source.languages),
        contract=source.contract,
        selectors={
            name: Selector.model_validate((selectors or {})[key]) for name, key in named.items()
        },
        selector_keys=named,
    )


def _source(session: Session, source_id: int) -> Source:
    source = session.get(Source, source_id)
    if source is None:
        raise SourceNotFoundError
    return source


def workers_of(session: Session, source_id: int) -> frozenset[int] | None:
    """The workers that may work for the source at this moment, as `Needs` wants them. None: all,
    also when the source is gone."""
    chosen = session.scalar(select(Source.worker_ids).where(Source.id == source_id))
    return None if chosen is None else frozenset(chosen)


def _metadata_of(source: Source) -> str:
    """The metadata settings as a text. The order of the columns counts."""
    settings = [
        *(source.metadata_set_id, source.extension, source.fixed_values, source.selectors),
        list(source.import_map.items()),
        *(source.rules_on, source.value_map, source.llm_enabled, source.llm_profile_id),
        None if source.llm_cap is None else str(source.llm_cap.normalize()),
        *([] if source.with_metadata else ["only texts"]),
    ]
    return json.dumps(settings, sort_keys=True)


def _metadata_mark(session: Session, source: Source) -> str:
    version = session.scalar(select(MetadataSet.version).where(is_set_of(source)))
    return hashlib.sha256(f"{version} {_metadata_of(source)}".encode()).hexdigest()[:16]


def selection_mark(session: Session, source_id: int) -> str:
    """See `SourceService.selection_mark`."""
    _source(session, source_id)
    rules = sorted((*key, take) for key, take in _rules(session, source_id).items())
    # Two questions, each of which an index answers alone.
    states = (Page.decision, Page.gone_at.is_not(None))
    places = (Page.origin, Page.decided_by)
    counts = [
        [
            list(row)
            for row in session.execute(
                # The newest id tells when one page has come and another one has gone.
                select(*kinds, func.count(), func.max(Page.id))
                .where(Page.source_id == source_id)
                .group_by(*kinds)
                .order_by(*kinds)
            )
        ]
        for kinds in (states, places)
    ]
    moved_at = session.scalar(select(func.max(Page.moved_at)).where(Page.source_id == source_id))
    text = json.dumps([rules, counts, None if moved_at is None else moved_at.isoformat()])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def metadata_mark(session: Session, source_id: int) -> str:
    """See `SourceService.metadata_mark`."""
    return _metadata_mark(session, _source(session, source_id))


def settings_mark(session: Session, source_id: int) -> str:
    """Another one whenever one of the settings is that ``change_settings`` or a schedule sets."""
    source = _source(session, source_id)
    names = (*SETTINGS, "schedule", "schedule_at", "schedule_day")
    values = [getattr(source, name) for name in names]
    if source.schedule_month is not None or source.purpose != "keep":
        values += [source.schedule_month, source.purpose]
    text = json.dumps(values)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _draft_of(source: Source) -> SourceDraft:
    values = {name: getattr(source, name) for name in SourceDraft.__dataclass_fields__}
    order = None if source.search is None else SearchOrder.of(source.search)
    return SourceDraft(**values | {"search": order})


def check_settings(session: Session, source_id: int, changes: Mapping[str, Any]) -> None:
    """`SourceInputError` if ``SourceService.change_settings`` would not take these."""
    _checked(replace(_draft_of(_source(session, source_id)), **changes))


def _require_admin(session: Session, user_id: int) -> None:
    user = session.get(User, user_id)
    if user is None or user.role != "admin":
        raise AdminNeededError


def is_running(source_id: ColumnExpressionArgument[int] | int) -> ColumnElement[bool]:
    """Whether a run or a discovery of the source is not over."""
    return or_(
        exists().where(Run.source_id == source_id, Run.state.in_(("active", "paused"))),
        _is_searching(source_id),
    )


def _is_searching(source_id: ColumnExpressionArgument[int] | int) -> ColumnElement[bool]:
    is_open = Discovery.state.in_(("waiting", "running"))
    return exists().where(Discovery.source_id == source_id, is_open)


# Found pages


def _text(value: str | None) -> str | None:
    """A foreign text on one line, or None if it says nothing. Half a character, which JSON can
    carry, does not go into the database."""
    text = " ".join((value or "").split())
    return text.encode("utf-8", "replace").decode() or None


@dataclass(frozen=True)
class PreparedPages:
    """Pages that are cleaned and ready to be stored, each address once."""

    rows: Sequence[dict[str, Any]]
    left_out: Added
    # When the discovery began that has found them. What a known page said about its date before
    # does not count any more then: a website may have stopped to say it.
    since: datetime | None = None


def prepare(pages: Iterable[FoundPage]) -> PreparedPages:
    """What ``add_found`` needs of the pages. It takes its time, so do it before a transaction."""
    rows: dict[str, dict[str, Any]] = {}
    known = invalid = 0
    for page in pages:
        url = clean_url(page.url)
        if url is None:
            invalid += 1
            continue
        key = url_key(url)
        row = {
            "url": url,
            "url_key": key,
            "node": node_of(url),
            "origin": _text(page.origin) or LINK,
            "title": _text(page.title),
            "type_guess": _text(page.type_guess),
            "lastmod": _text(page.lastmod),
            "extra": dict(page.extra) if page.extra else None,
            "snippet": _text(page.snippet),
        }
        before = rows.setdefault(key, row)
        if before is not row:
            known += 1
            if _is_better_title(row, before["origin"], before["title"]):
                before["title"] = row["title"]
            before["origin"] = better_origin(str(before["origin"]), str(row["origin"]))
            for name in ("type_guess", "lastmod", "extra"):
                before[name] = row[name] or before[name]
    return PreparedPages(list(rows.values()), Added(known=known, invalid=invalid))


def better_origin(known: str, other: str) -> str:
    """Which of two places where a page was found says more about it: a list of the website, such
    as a sitemap or the posts of WordPress, then its feed, then a link. Else the first one."""
    strongest = max(_WEAK_ORIGINS.values()) + 1
    is_better = _WEAK_ORIGINS.get(other, strongest) > _WEAK_ORIGINS.get(known, strongest)
    return other if is_better else known


def _is_better_title(row: Mapping[str, Any], origin: str, title: str | None) -> bool:
    """Whether a page of this ``origin`` takes over the title of ``row``: the last one, but the
    text of a link ("more") does not replace what a sitemap, a feed or a file says."""
    return bool(row["title"]) and (title is None or row["origin"] != LINK or origin == LINK)


def _is_one_of(column: ColumnExpressionArgument[Any], values: Collection[str | int]) -> Any:
    """``column IN values``, however many these are."""
    listed = func.json_each(json.dumps(list(values))).table_valued("value")
    return cast(Any, column).in_(select(listed.c.value))


# A feed names only the last pages, a search engine what it likes, and what a user has added need
# not be linked anywhere.
_CAN_BE_MISSED: Final = and_(
    Page.origin.not_in(("file", "hand", "feed")), Page.origin.not_like("search:%")
)
# A page keeps its doubt if it is found again, unless something else is decided about it, or a
# user has decided.
_STAYS_IN_DOUBT: Final = and_(
    Page.doubt.is_not(None),
    Page.decision == bindparam("new_decision"),
    bindparam("new_decided_by").is_distinct_from("user"),
)
_REFRESH: Final = (
    update(Page)
    .where(Page.id == bindparam("page_id"))
    .values(
        url=bindparam("new_url"),
        node=bindparam("new_node"),
        origin=bindparam("new_origin"),
        title=func.coalesce(bindparam("new_title"), Page.title),
        type_guess=func.coalesce(bindparam("new_type_guess"), Page.type_guess),
        lastmod=bindparam("new_lastmod"),
        extra=func.coalesce(bindparam("new_extra", type_=Page.extra.type), Page.extra),
        decision=bindparam("new_decision"),
        decided_by=bindparam("new_decided_by"),
        doubt=case((_STAYS_IN_DOUBT, Page.doubt)),
        last_seen_at=bindparam("seen_at", type_=Page.last_seen_at.type),
        missed=0,
        gone_at=case((bindparam("stays_gone"), Page.gone_at)),
        gone_by=case((bindparam("stays_gone"), Page.gone_by)),
        moved_at=case(
            (
                or_(
                    and_(Page.gone_at.is_not(None), not_(bindparam("stays_gone"))),
                    and_(Page.decision == "selected", Page.doubt.is_(None))  # `is_given_out`
                    != and_(bindparam("new_decision") == "selected", not_(_STAYS_IN_DOUBT)),
                ),
                bindparam("seen_at", type_=Page.last_seen_at.type),
            ),
            else_=Page.moved_at,
        ),
    )
)


class SourceService:
    """All rules about sources. Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        now: Callable[[], datetime],
        *,
        queue: QueueStore | None = None,
        on_removed: Callable[[], None] = lambda: None,
        on_agreement: Callable[[], None] = lambda: None,
        on_workers: Callable[[], None] = lambda: None,
    ) -> None:
        """``queue`` is the store that others use, too, so that both know which sources are being
        changed. ``on_removed`` is called after a source is gone, for what lies outside the
        database, and ``on_agreement`` after contract mode was switched on or off, for whoever has
        work with the source at a worker; ``on_workers`` after other workers were chosen."""
        self._database = database
        self._now = now
        self._on_removed = on_removed
        self._on_agreement = on_agreement
        self._on_workers = on_workers
        self._queue = queue or QueueStore(database, now)

    # Sources

    def create(self, draft: SourceDraft, by: int, *, wish: str | None = None) -> int:
        """A list gets its pages afterwards, with ``replace_list``. ``wish``: which pages the user
        wants, in own words; empty is none. It gets the default set for its metadata, with the
        language model switched off. A name that nobody has typed gets a number if there is one like
        it."""
        values, now = _checked(draft), self._now()
        with_metadata = draft.with_metadata
        if with_metadata is None:
            with_metadata = draft.purpose == "keep"
        with self._database.write() as session:
            if draft.contract:
                _require_admin(session, by)
            if not draft.name.strip():
                values["name"] = _free_name(session, values["name"])
            source = Source(
                **values,
                metadata_set_id=session.scalar(
                    select(MetadataSet.id).where(MetadataSet.is_default)
                ),
                purpose=draft.purpose,
                with_metadata=with_metadata,
                wish=wish or None,
                created_by=by,
                created_at=now,
                updated_at=now,
            )
            session.add(source)
        _log.info(
            "source_created",
            **{"source_id": source.id, "kind": draft.kind, "purpose": draft.purpose},
            contract=draft.contract,
        )
        return source.id

    def with_address(self, start_url: str) -> list[SourceView]:
        """The websites that begin at this address, the newest first; none if it is no address."""
        address = clean_url(start_url)
        if address is None:
            return []
        query = select(Source).where(Source.kind == "website", Source.removing_at.is_(None))
        with self._database.read() as session:
            return [
                _view(one)
                for one in session.scalars(query.order_by(Source.id.desc()))
                if _place_of(one.start_url or "") == _place_of(address)
            ]

    def update(
        self, source_id: int, draft: SourceDraft, by: int, *, wish: str | None = None
    ) -> None:
        """Change everything but the kind. The pages and the rules stay. When contract mode is
        switched on, the stable links stop until an admin switches them on again: until then
        anybody may have made them. Runs that are not over follow contract mode at once
        (`QueueStore.follow_agreement`), and so does a discovery. `SourceBusyError` while
        the source is being removed or gets a new list, which may be one that contract mode, set
        in between, reserves for admins. ``wish`` as in ``create``; None leaves it as it is."""
        with self._database.write() as session:
            before = _source(session, source_id).contract
            stopped = self._update(session, source_id, draft, by)
            if wish is not None:
                _change_wish(session, source_id, wish, self._now())
        _log.info(
            "source_changed", source_id=source_id, contract=draft.contract, links_stopped=stopped
        )
        if draft.contract != before:
            self._on_agreement()

    def change_settings(
        self,
        source_id: int,
        changes: Mapping[str, Any],
        by: int,
        *,
        seen: str,
        on_changed: Callable[[Session, Source], None] = lambda *_: None,
    ) -> None:
        """Change only these of the `SETTINGS`, as ``update`` does it. ``on_changed`` changes more
        of the source in the same transaction, such as its schedule. `SourceChangedError` if
        ``seen`` is not the `settings_mark` any more."""
        if not changes.keys() <= set(SETTINGS):
            raise ValueError("not all of these are settings")
        with self._database.write() as session:
            if settings_mark(session, source_id) != seen:
                raise SourceChangedError
            source = _source(session, source_id)
            self._update(session, source_id, replace(_draft_of(source), **changes), by)
            on_changed(session, source)
        _log.info("source_settings_changed", source_id=source_id, names=sorted(changes))

    def _update(self, session: Session, source_id: int, draft: SourceDraft, by: int) -> int:
        """Returns how many stable links this stops."""
        values = _checked(draft)
        self.refuse_changing(session, source_id)
        source = _source(session, source_id)
        if draft.kind != source.kind:
            raise ValueError("the kind of a source does not change")
        if draft.contract or source.contract:
            _require_admin(session, by)
        before = _blocked(source)
        stopped = 0
        if draft.contract and not source.contract:
            stopped = _stop_feeds(session, source_id, self._now())
        if draft.contract != source.contract:
            self._queue.follow_agreement(session, source_id, draft.contract)
        for name, value in values.items():
            setattr(source, name, value)
        _leave_domains(session, source_id, set(_blocked(source)) - set(before), self._now())
        source.updated_at = self._now()
        return stopped

    def search_for(self, source_id: int, terms: Sequence[str]) -> None:
        """Other words for a search order; what it has found stays. A name that was made from the
        old ones changes with them. Refuses as ``block_domain`` does, and with `SourceBusyError`
        while a search is open: it goes on with the words that it has read when it began."""
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            source = _source(session, source_id)
            if source.search is None:
                raise ValueError("only a search order has words")
            before = SearchOrder.of(source.search)
            order = checked(replace(before, terms=terms))
            if session.scalar(select(_is_searching(source_id))):
                if order == before:
                    return  # the second one of two clicks
                raise SourceBusyError
            if source.name == _search_name(before):
                source.name = _free_name(session, _search_name(order))
            source.search, source.updated_at = order.stored(), self._now()
        _log.info("source_words_changed", source_id=source_id)

    def block_domain(self, source_id: int, domain: str) -> None:
        """No hit of this domain any more: the known ones are left out, and new ones do not come
        in. `SourceInputError` if it is none or there are too many, `SourceBusyError` as in
        ``update``."""
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            source = _source(session, source_id)
            if source.search is None:
                raise ValueError("only a search order has domains to block")
            clean = domain_of(domain)
            if clean is None:
                raise SourceInputError("blocked_invalid")
            order = SearchOrder.of(source.search)
            order = checked(replace(order, blocked=[*order.blocked, clean]))
            source.search, source.updated_at = order.stored(), self._now()
            _leave_domains(session, source_id, [clean], self._now())
        _log.info("source_domain_blocked", source_id=source_id)

    def check_fit(self, source_id: int, on: bool) -> None:
        """Whether the language model also says of each page that is read if it fits the wish."""
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            _source(session, source_id).check_fit = on
        _log.info("source_check_fit_changed", source_id=source_id, on=on)

    def set_workers(self, source_id: int, ids: Collection[int] | None) -> None:
        """Which workers may work for the source: find its pages, read them, and take pictures of
        them; None: all. This counts from the next batch or call on: what a worker has already it
        finishes. Ids of workers that are not there any more are left out; `SourceInputError` if
        no other is left, `SourceBusyError` as in ``update``."""
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            chosen: list[int] | None = None
            if ids is not None:
                known = select(Worker.id).where(Worker.id.in_(ids)).order_by(Worker.id)
                chosen = list(session.scalars(known))
                if not chosen:
                    raise SourceInputError("workers_missing")
            source = _source(session, source_id)
            source.worker_ids, source.updated_at = chosen, self._now()
        _log.info("source_workers_changed", source_id=source_id, worker_ids=chosen)
        self._on_workers()

    def workers_of(self, source_id: int) -> frozenset[int] | None:
        """See `workers_of`."""
        with self._database.read() as session:
            return workers_of(session, source_id)

    def metadata_mark(self, source_id: int) -> str:
        """Another one whenever the metadata of the source or the version of its set are, for
        ``change_metadata``. Read it before what a form shows."""
        with self._database.read() as session:
            return metadata_mark(session, source_id)

    def change_metadata(
        self,
        source_id: int,
        metadata: SourceMetadata,
        by: int,
        *,
        llm: SourceLlm | None = None,
        seen: str | None = None,
    ) -> None:
        """From now on metadata are wanted, if only the texts were before.

        What the records say already stays until they are computed again, and the LLM is asked
        about them only by a job. ``llm`` None: as it is; `ProfileNotFoundError`, and
        `SourceInputError` with a cap that makes no sense. `SetNotFoundError`,
        `ExtensionNotFoundError`, `MetadataInputError` with too many selectors, and the rights
        and `SourceBusyError` as in ``update``. `SourceChangedError` if ``seen`` is not the
        ``metadata_mark`` any more, unless what is there is the same already, as after a double
        click."""
        if len(metadata.selectors) > MAX_SELECTORS:
            raise MetadataInputError("too_many_selectors")
        if llm is not None and llm.cap is not None and not 0 < llm.cap <= MAX_CAP:
            raise SourceInputError("llm_cap_invalid")
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            source = _source(session, source_id)
            if source.contract:
                _require_admin(session, by)
            set_id, extension = metadata.metadata_set_id, metadata.extension
            chosen = None if set_id is None else session.get(MetadataSet, set_id)
            if set_id is not None and chosen is None:
                raise SetNotFoundError
            if extension is not None:
                known = SetDefinition.model_validate(chosen.definition if chosen else {})
                if extension not in {one.key for one in known.extensions}:
                    raise ExtensionNotFoundError
            has_changed = seen is not None and seen != _metadata_mark(session, source)
            before = _metadata_of(source)
            source.metadata_set_id, source.extension = set_id, extension
            source.fixed_values = dict(metadata.fixed_values)
            selectors = {key: one.model_dump() for key, one in metadata.selectors.items()}
            if metadata.rules_on is not None:
                source.rules_on = metadata.rules_on
            elif selectors != source.selectors:
                source.rules_on = bool(selectors)
            source.selectors = selectors
            source.import_map = dict(metadata.import_map)
            source.with_metadata = True
            if llm is not None:
                if llm.profile_id is not None and not session.get(LlmProfile, llm.profile_id):
                    raise ProfileNotFoundError
                source.llm_enabled, source.llm_profile_id = llm.enabled, llm.profile_id
                source.llm_cap = llm.cap
            if has_changed and _metadata_of(source) != before:
                raise SourceChangedError  # which takes all of this back
            flag_modified(source, "import_map")  # another order alone would not be stored
            source.updated_at = self._now()
        _log.info("source_metadata_changed", source_id=source_id, set_id=set_id)

    def change_rules(
        self,
        source_id: int,
        by: int,
        *,
        selectors: Mapping[str, Selector] | None = None,
        value_map: Mapping[str, Mapping[str, str | None]] | None = None,
        seen: str | None = None,
    ) -> None:
        """The places of values on the pages, and what found words mean; None: as it is. With
        places they are switched on. Refuses as ``change_metadata`` does."""
        if selectors is not None and len(selectors) > MAX_SELECTORS:
            raise MetadataInputError("too_many_selectors")
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            source = _source(session, source_id)
            if source.contract:
                _require_admin(session, by)
            has_changed = seen is not None and seen != _metadata_mark(session, source)
            before = _metadata_of(source)
            if selectors is not None:
                source.selectors = {key: one.model_dump() for key, one in selectors.items()}
                source.rules_on = source.rules_on or bool(selectors)
            if value_map is not None:
                source.value_map = {key: dict(one) for key, one in value_map.items() if one}
            if has_changed and _metadata_of(source) != before:
                raise SourceChangedError  # which takes all of this back
            source.updated_at = self._now()
        _log.info("source_rules_changed", source_id=source_id)

    def want_only_texts(self, source_id: int, by: int, *, seen: str | None = None) -> None:
        """Nobody wants metadata, and no language model is asked. The settings for them stay as they
        are, so that `change_metadata` can take them up again. Refuses as that does."""
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            source = _source(session, source_id)
            if source.contract:
                _require_admin(session, by)
            if not source.with_metadata:
                return
            if seen is not None and seen != _metadata_mark(session, source):
                raise SourceChangedError
            source.with_metadata, source.llm_enabled = False, False
            source.updated_at = self._now()
        _log.info("source_wants_only_texts", source_id=source_id)

    def leave_out_pictures(self, source_id: int) -> None:
        """Before the first reading of a source of which only the texts are wanted, by somebody
        who was not asked about pictures. Later they are a setting of their own."""
        card = self.card(source_id)
        if card.source.with_metadata or not card.is_new or card.source.preview == "none":
            return
        with self._database.write() as session:
            _source(session, source_id).preview = "none"

    def columns(self, source_id: int) -> list[Column]:
        """The columns of the pages that are not gone, about in the order of the file: a page
        brings only those that are filled for it."""
        cell = func.json_each(Page.extra).table_valued("key", "value", "id")
        query = (
            select(cell.c.key, func.min(cell.c.value))
            .select_from(Page)
            .join(cell, Page.extra.is_not(None))
            .where(Page.source_id == source_id, Page.gone_at.is_(None))
            .group_by(cell.c.key)
            .order_by(func.max(cell.c.id), func.min(Page.id))
        )
        with self._database.read() as session:
            return [Column(name, str(example)) for name, example in session.execute(query)]

    def read_before_selectors(self, source_id: int) -> int:
        """The records that were read without one of the selectors as it is now. Only another
        reading brings its values."""
        with self._database.read() as session:
            source = _source(session, source_id)
            wanted = source.rules
            if not wanted:
                return 0
            query = select(Record.run_id, func.count()).where(Record.source_id == source_id)
            counts = {run_id: count for run_id, count in session.execute(query.group_by("run_id"))}
            runs = session.execute(select(Run.id, Run.options).where(Run.id.in_(counts)))
            options = {run_id: options for run_id, options in runs}
        found = 0
        for run_id, count in counts.items():
            used = options.get(run_id, {})
            keys = used.get("selector_keys", {}).items()
            rules = {key: used["selectors"][name] for name, key in keys}
            if any(rules.get(key) != rule for key, rule in wanted.items()):
                found += count
        return found

    def get(self, source_id: int) -> SourceView:
        with self._database.read() as session:
            return _view(_source(session, source_id))

    def list_sources(self) -> list[SourceCard]:
        """All sources, by name."""
        with self._database.read() as session:
            sources = session.scalars(select(Source).order_by(Source.id)).all()
            return _cards(session, sorted(sources, key=lambda one: _name_order(one.name)))

    def card(self, source_id: int) -> SourceCard:
        """One source with its numbers."""
        with self._database.read() as session:
            (card,) = _cards(session, [_source(session, source_id)])
        return card

    def remove(self, source_id: int, by: int) -> None:
        """Delete a source with its pages and records; one with contract mode only for an admin,
        since the note on the agreement goes with it. It goes in portions, so that others can
        write in between. The first one marks the source with ``removing_at``: from then on
        nothing else can begin with it, and when the removal is broken off, also by the end of
        the process, the next call of this goes on with it."""
        some = select(Page.id).where(Page.source_id == source_id).limit(_REMOVE_CHUNK)
        with self._changing(source_id, by, removing=True):
            while self._delete_pages(some):
                pass
            with self._database.write() as session:
                session.delete(_source(session, source_id))
        _log.info("source_removed", source_id=source_id)
        self._on_removed()

    def _delete_pages(self, some: Select[int]) -> int:
        """Delete these pages with their records; returns their number."""
        with self._database.write() as session:
            return len(
                session.scalars(
                    delete(Page).where(Page.id.in_(some)).returning(Page.id),
                    execution_options={"synchronize_session": False},
                ).all()
            )

    @contextmanager
    def _changing(self, source_id: int, by: int, *, removing: bool = False) -> Iterator[None]:
        """Have the source for a change in several transactions. Before anything is written:
        `AdminNeededError` if it has contract mode on and the user ``by`` is no admin, and
        `SourceBusyError` if a run, a discovery or another such change is not over."""
        changing = self._queue.changing_sources
        mine = False
        try:
            # Every one who begins something with a source looks at the set in a writing
            # transaction, too, and of these there is only one at a time.
            with self._database.write() as session:
                source = _source(session, source_id)
                if source.kind != "list" and not removing:
                    raise ValueError("only a list can be replaced")
                if source.contract:
                    _require_admin(session, by)
                if source_id in changing or session.scalar(select(is_running(source_id))):
                    raise SourceBusyError
                if removing:
                    source.removing_at = source.removing_at or self._now()
                elif source.removing_at is not None:
                    raise SourceBusyError
                changing.add(source_id)
                mine = True
            yield
        finally:
            if mine:
                changing.discard(source_id)

    def refuse_changing(self, session: Session, source_id: int) -> None:
        """`SourceBusyError` while the source is being removed or gets a new list. For those who
        begin something with it, in their writing transaction."""
        self._queue.refuse_changing(session, source_id)

    # Pages

    def add_found(
        self,
        session: Session,
        source_id: int,
        pages: Iterable[FoundPage] | PreparedPages,
        *,
        decision: Decision | None = None,
    ) -> Added:
        """Store found pages in the transaction of the caller, at most some thousand at once;
        ``prepare`` many of them before it. A new page follows the rules, or gets the
        ``decision`` of a user, as does a known one then. What was found last replaces older
        titles and dates, but never with nothing, and the text of a link only that of another
        link. A page that was gone is there again, but for one that has answered 404: websites
        have links to such pages for years, so only another reading brings it back."""
        self.refuse_changing(session, source_id)
        ready = pages if isinstance(pages, PreparedPages) else prepare(pages)
        return ready.left_out + self._store(
            session, source_id, ready.rows, decision=decision, since=ready.since
        )

    def add_hits(
        self, session: Session, source_id: int, pages: Iterable[FoundPage], most: int
    ) -> Added:
        """Store at most ``most`` hits of a search order, in the transaction of the caller. Only
        an address that is not known counts: a known one keeps its decision and its texts. What
        the user has left out by a domain or a row of the tree does not come in. ``over_limit``
        counts the new ones that found no place."""
        self.refuse_changing(session, source_id)
        ready, rules = prepare(pages), _rules(session, source_id)
        known = self.known_keys(session, source_id, [row["url_key"] for row in ready.rows])
        blocked = _blocked(_source(session, source_id))
        new = [
            row
            for row in ready.rows
            if row["url_key"] not in known
            and not covers(blocked, _host(row["node"]))
            and decide(rules, row["node"], row["origin"]) != "rejected"
        ]
        most = max(most, 0)
        result = ready.left_out + self._store(session, source_id, new[:most])
        return result + Added(known=len(known), over_limit=len(new[most:]))

    def known_keys(
        self,
        session: Session,
        source_id: int,
        keys: Collection[str],
        before: datetime | None = None,
    ) -> set[str]:
        """Those of the `url_key`s that the source has, or had ``before`` a moment."""
        query = select(Page.url_key).where(
            Page.source_id == source_id, _is_one_of(Page.url_key, keys)
        )
        if before is not None:
            query = query.where(Page.first_seen_at < before)
        return set(session.scalars(query))

    def replace_list(self, source_id: int, pages: Iterable[FoundPage], by: int) -> Added:
        """Make ``pages`` the pages of a list; with contract mode only an admin may, or anybody
        could have any website read in it. Those that are missing now are marked as gone and
        keep their decision and their record. Without a usable address nothing changes.

        A source has room for `MAX_PAGES` pages that are not gone. Those that are gone and have
        no record make room when there are more than that in all, the first ones first.

        It goes in portions and stores the new pages first. When it is broken off, old and new
        pages are there together, and nothing says so; the same upload once more repairs it."""
        ready = prepare(pages)
        values, result = ready.rows, ready.left_out
        if not values:
            return result
        kept, left = values[:MAX_PAGES], len(values[MAX_PAGES:])
        result += Added(over_limit=left)
        keys = [row["url_key"] for row in kept]
        with self._changing(source_id, by):
            for start in range(0, len(kept), _CHUNK):
                with self._database.write() as session:
                    chunk = kept[start : start + _CHUNK]
                    result += self._store(session, source_id, chunk, whole_list=True)
            with self._database.write() as session:
                session.execute(
                    update(Page)
                    .where(
                        Page.source_id == source_id,
                        # Also those that have answered 404: nobody asks about them any more.
                        or_(Page.gone_at.is_(None), Page.gone_by == "answer"),
                        ~_is_one_of(Page.url_key, keys),
                    )
                    .values(gone_at=func.coalesce(Page.gone_at, self._now()), gone_by="list"),
                    execution_options={"synchronize_session": False},
                )
                count = select(func.count()).select_from(Page).where(Page.source_id == source_id)
                too_many = (session.scalar(count) or 0) - MAX_PAGES
            unread = (
                select(Page.id)
                .where(
                    Page.source_id == source_id,
                    Page.gone_at.is_not(None),
                    ~exists().where(Record.page_id == Page.id),
                )
                .order_by(Page.gone_at, Page.id)
            )
            while too_many > 0:
                deleted = self._delete_pages(unread.limit(min(too_many, _CHUNK)))
                if not deleted:
                    break
                too_many -= deleted
        _log.info("source_list_replaced", source_id=source_id, pages=len(kept))
        return result

    def _store(
        self,
        session: Session,
        source_id: int,
        rows: Sequence[dict[str, Any]],
        *,
        decision: Decision | None = None,
        whole_list: bool = False,
        since: datetime | None = None,
    ) -> Added:
        """``whole_list``: the rows are a part of a new list. A known page takes over how its
        address is written now, and the limit is the caller's, since old pages leave later."""
        source, now = _source(session, source_id), self._now()
        if not rows:
            return Added()
        known = {
            page.url_key: page
            for page in session.execute(
                select(
                    *(Page.id, Page.url_key, Page.url, Page.node, Page.origin),
                    *(Page.title, Page.decision, Page.decided_by, Page.gone_at, Page.gone_by),
                    *(Page.lastmod, Page.last_seen_at, Page.extra),
                ).where(
                    Page.source_id == source_id,
                    _is_one_of(Page.url_key, [row["url_key"] for row in rows]),
                )
            )
        }

        def stays_gone(page: Any) -> bool:
            return page.gone_by == "answer" and decision is None and not whole_list

        unknown = [row for row in rows if row["url_key"] not in known]
        added = unknown
        if not whole_list:
            live = select(func.count()).where(Page.source_id == source_id, Page.gone_at.is_(None))
            returning = sum(
                page.gone_at is not None and not stays_gone(page) for page in known.values()
            )
            added = unknown[: max(MAX_PAGES - (session.scalar(live) or 0) - returning, 0)]
        if source.kind == "list":
            _take_new_hosts(session, source_id, added)
        rules = _rules(session, source_id)
        rules |= _rules_of_new_files(session, source_id, rows, rules)
        takes_all = source.search is not None and SearchOrder.of(source.search).take == "all"

        def decided(node: str, origin: str) -> tuple[Decision, str | None]:
            if decision is not None:
                return decision, "user"
            if rule_for(rules, node, origin) is not None:
                return decide(rules, node, origin), "rule"
            # Else a user has said so once for all new hits.
            return ("selected", "user") if takes_all else ("open", None)

        new, seen, refilled = [], [], []
        for row in added:
            choice, by = decided(row["node"], row["origin"])
            new.append(
                row
                | {"source_id": source_id, "decision": choice, "decided_by": by}
                | {"first_seen_at": now, "last_seen_at": now}
            )
        for row in rows:
            page = known.get(row["url_key"])
            if page is None:
                continue
            url, node = (row["url"], row["node"]) if whole_list else (page.url, page.node)
            origin = better_origin(page.origin, row["origin"])
            choice, by = page.decision, page.decided_by
            if decision is not None or by != "user":
                choice, by = decided(node, origin)
            if row["extra"] and row["extra"] != page.extra:
                refilled.append(page.id)
            is_old = since is not None and page.last_seen_at < since
            title = row["title"] if _is_better_title(row, page.origin, page.title) else None
            seen.append(
                {"page_id": page.id, "new_url": url, "new_node": node, "new_origin": origin}
                | {"new_title": title}
                | {"new_type_guess": row["type_guess"]}
                | {"new_lastmod": row["lastmod"] or (None if is_old else page.lastmod)}
                | {"new_extra": row["extra"], "new_decision": choice, "new_decided_by": by}
                | {"seen_at": now, "stays_gone": stays_gone(page)}
            )
        if new:
            session.connection().execute(insert(Page), new)
        if seen:
            session.connection().execute(_REFRESH, seen)
        if refilled:  # the metadata may use the columns
            mark_due(session, select(Record.id).where(_is_one_of(Record.page_id, refilled)))
        return Added(added=len(new), known=len(seen), over_limit=len(unknown) - len(new))

    def tree(
        self, source_id: int, node: str | None = None, most: int = MAX_ROWS, keep: str = ""
    ) -> list[TreeNode]:
        """The rows below ``node``, the largest first; without a node the hosts. Beyond ``most``
        there is one more for the others, but for the one with the node ``keep``."""
        with self._database.read() as session:
            return children(session, source_id, node, most, keep)

    def find_folders(
        self,
        source_id: int,
        name: str,
        most: int,
        named: Callable[[str], str] = lambda key: key,
    ) -> list[TreeNode]:
        """The folders with ``name`` in theirs, the largest first, as rows with their whole
        path; and the kinds of pages, which ``named`` calls by their names."""
        with self._database.read() as session:
            return find(session, source_id, name, most, named)

    def has_page(self, source_id: int, url: str) -> bool:
        with self._database.read() as session:
            query = select(Page.id).where(Page.source_id == source_id, Page.url == url)
            return session.scalar(query) is not None

    def pages(
        self, source_id: int, filter: PageFilter, page: int = 1, size: int = PAGE_SIZE
    ) -> PagePage:
        """``size`` of the pages, in the order of the tree. A ``page`` beyond the last one is the
        last."""
        with self._database.read() as session:
            wanted = _matching(session, source_id, filter)
            total = session.scalar(select(func.count()).select_from(Page).where(*wanted)) or 0
            pages = max((total + size - 1) // size, 1)
            page = min(max(page, 1), pages)
            query = (
                _page_views(source_id)
                .where(*wanted)
                .order_by(Page.node, Page.id)
                .limit(size)
                .offset((page - 1) * size)
            )
            items = [PageView(*row) for row in session.execute(query)]
        return PagePage(items, total, page, pages)

    def pages_by_id(self, source_id: int, page_ids: Collection[int]) -> dict[int, PageView]:
        """Without those that are not there any more, or belong to another source."""
        query = _page_views(source_id).where(
            Page.source_id == source_id, _is_one_of(Page.id, page_ids)
        )
        with self._database.read() as session:
            return {row.id: PageView(*row) for row in session.execute(query)}

    # The selection

    def decide_node(self, source_id: int, node: str, origin: str, take: bool) -> None:
        """Take or leave a row of the tree, now and for pages that are found later. This replaces
        every decision below it."""
        self.decide_nodes(source_id, [(node, origin)], take)

    def decide_nodes(
        self,
        source_id: int,
        rows: Collection[tuple[str, str]],
        take: bool,
        *,
        spares_blocked: bool = False,
    ) -> None:
        """The same for several rows at once, by their nodes and origins. `NodeNotFoundError` if
        there is none of them. ``spares_blocked``: domains that are blocked are not taken, since
        nobody has named them."""
        with self._database.write() as session:
            blocked = _blocked(_source(session, source_id))
            if take and spares_blocked and blocked:
                rows = [one for one in rows if not covers(blocked, _host(one[0]))]
            for node, origin in _places(session, source_id, rows):
                rule = SelectionRule
                place = (
                    (rule.node == node, rule.origin == origin)
                    if origin
                    else (below(node, rule.node),)
                )
                session.execute(delete(rule).where(rule.source_id == source_id, *place))
                session.add(rule(source_id=source_id, node=node, origin=origin, take=take))
                pages = (Page.source_id == source_id, covered(node, origin))
                _set_decision(session, pages, take, "rule", self._now())
        _log.info("source_node_decided", source_id=source_id, take=take, rows=len(rows))

    def decide_only(self, source_id: int, node: str, origin: str) -> None:
        """Take a row of the tree and leave all else, now and later."""
        with self._database.write() as session:
            source = _source(session, source_id)
            places = _places(session, source_id, [(node, origin)])
            _decide_everything(session, source, False, places, self._now())
        _log.info("source_all_decided", source_id=source_id, take=False, but=len(places))

    def decide_all(self, source_id: int, take: bool) -> None:
        """Take or leave all pages, now and later. For a search order only now: what it finds
        later was never seen by anybody. Pages of the domains that it blocks are not taken."""
        with self._database.write() as session:
            _decide_everything(session, _source(session, source_id), take, (), self._now())
        _log.info("source_all_decided", source_id=source_id, take=take)

    def decide_pages(self, source_id: int, page_ids: Collection[int], take: bool) -> None:
        """Take or leave single pages, whatever the rules say."""
        with self._database.write() as session:
            _source(session, source_id)
            pages = (Page.source_id == source_id, _is_one_of(Page.id, page_ids))
            _set_decision(session, pages, take, "user", self._now())

    def decide_filtered(self, source_id: int, filter: PageFilter, take: bool) -> None:
        """The same for all pages of a filtered list."""
        with self._database.write() as session:
            _source(session, source_id)
            _set_decision(session, _matching(session, source_id, filter), take, "user", self._now())

    def selection_mark(self, source_id: int) -> str:
        """Another one whenever a rule, the pages, where they were found, or the decisions about
        them and who has made these are others, for ``apply_selection``. Read it before what a
        proposal is made from."""
        with self._database.read() as session:
            return selection_mark(session, source_id)

    def apply_selection(
        self,
        source_id: int,
        choices: Sequence[Choice],
        pages: Mapping[int, bool],
        by: int,
        *,
        seen: str,
        wish: str | None = None,
    ) -> Applied:
        """Decide about folders and single pages at once. A choice replaces the rules of its
        folder and below it, and of two choices the more specific one counts, in whatever order
        they come. Pages that a user has decided one by one keep that, unless ``pages`` names
        them; these are decided like in ``decide_pages`` and change no rule. Pages of another
        source are ignored. ``wish``: see ``create``; None leaves it as it is.

        `SourceChangedError` if ``seen`` is not the ``selection_mark`` any more, and
        `SourceBusyError` as in ``update``. At most `MAX_CHOICES`."""
        rules = {(one.node, one.origin): one.take for one in choices}
        if any(node.find("/") < 1 or not node.endswith("/") for node, _ in rules):
            raise NodeNotFoundError
        if len(rules) > MAX_CHOICES:
            raise ValueError("too many choices")
        now, rule = self._now(), SelectionRule
        with self._database.write() as session:
            self.refuse_changing(session, source_id)
            if selection_mark(session, source_id) != seen:
                raise SourceChangedError
            for node, origin in _outermost(rules):
                old = (
                    (rule.node == node, rule.origin == origin)
                    if origin
                    else (below(node, rule.node),)
                )
                session.execute(delete(rule).where(rule.source_id == source_id, *old))
            session.add_all(
                rule(source_id=source_id, node=node, origin=origin, take=take)
                for (node, origin), take in rules.items()
            )
            is_named = _is_one_of(Page.id, pages)
            is_kept = and_(Page.decided_by.is_not_distinct_from("user"), ~is_named)
            is_meant = or_(false(), *(covered(*key) for key in _outermost(rules)))
            if rules:
                others = (Page.decided_by.is_distinct_from("user"), ~is_named)
                _decide_by(session, source_id, rules, others, now)
            for take in (True, False):
                some = [page_id for page_id, taken in pages.items() if taken is take]
                if some:
                    chosen = (Page.source_id == source_id, _is_one_of(Page.id, some))
                    _set_decision(session, chosen, take, "user", now)
            counts: Counter[str] = Counter()
            for decision, kept, count in session.execute(
                select(Page.decision, is_kept, func.count())
                .where(Page.source_id == source_id, Page.gone_at.is_(None), or_(is_meant, is_named))
                .group_by(Page.decision, is_kept)
            ):
                counts["kept" if kept else decision] += count
            if wish is not None:
                _change_wish(session, source_id, wish, now)
        done = Applied(counts["selected"], counts["rejected"], counts["open"], counts["kept"])
        _log.info(
            "source_selection_applied",
            **{"source_id": source_id, "user_id": by},
            **{"choices": len(rules), "pages": len(pages)},
        )
        return done

    def finds_few(self, session: Session, source_id: int, since: datetime) -> bool:
        """Whether a discovery that began at ``since`` has seen fewer than half of the pages that
        were known: rather the website is in trouble than that so many are gone at once."""
        seen = func.count(case((Page.last_seen_at >= since, 1)))
        query = select(func.count(), seen).where(
            Page.source_id == source_id,
            Page.gone_at.is_(None),
            Page.first_seen_at < since,
            _CAN_BE_MISSED,
        )
        known, found = session.execute(query).one()
        return bool(2 * found < known)

    def note_missing(self, session: Session, source_id: int, since: datetime) -> None:
        """After a complete discovery that began at ``since``, in the transaction of the caller: a
        page that two of them in a row did not have is gone."""
        now = self._now()
        is_second = Page.missed >= 1
        session.execute(
            update(Page)
            .where(
                Page.source_id == source_id,
                Page.gone_at.is_(None),
                Page.last_seen_at < since,
                _CAN_BE_MISSED,
            )
            .values(
                missed=Page.missed + 1,
                gone_at=case((is_second, now)),
                gone_by=case((is_second, "missing")),
            ),
            execution_options={"synchronize_session": False},
        )

    def start_run(self, source_id: int, by: int, *, only_unread: bool) -> int:
        """Read the selected pages that are not gone; with ``only_unread`` those without a
        result, which includes the failed ones. `SourceBusyError` while another run of the source
        is active or paused, or the source is being removed or gets a new list."""
        with self._database.read() as session:
            source = _source(session, source_id)
            self._queue.refuse_second_run(session, source_id)  # `create_run` looks again
            query = select(Page.url, Page.id).where(*_selected(source_id))
            if only_unread:
                query = query.where(or_(Page.read_state.is_(None), Page.read_state == "failed"))
            pages = session.execute(query.order_by(Page.id)).all()
        if not pages:
            raise NothingToReadError
        return self._create_run(source, pages, by)

    def start_update(
        self,
        source_id: int,
        by: int | None,
        *,
        since: datetime | None,
        is_complete: bool,
        read_all: bool,
        on_created: Callable[[Session, int, int], None],
    ) -> int | None:
        """Read what an update has to read (`_wanted`); ``since``: when its discovery began, and
        ``is_complete`` as in `DiscoveryView`.
        ``on_created`` gets the id of the run, and the number of selected pages that are left out,
        in the transaction that stores the run. Without a page to read there is no run, and this
        returns that number. `SourceBusyError` as for ``start_run``."""
        with self._database.read() as session:
            source = _source(session, source_id)
            self._queue.refuse_second_run(session, source_id)
            query = select(Page.url, Page.id, Page.gone_at.is_(None))
            wanted = _wanted(source, since, is_complete, self._now(), read_all=read_all)
            found = session.execute(query.where(*wanted).order_by(Page.id)).all()
            live = select(func.count()).select_from(Page).where(*_selected(source_id))
            left_out = (session.scalar(live) or 0) - sum(is_live for *_, is_live in found)
        if not found:
            return left_out
        pages = [(url, page_id) for url, page_id, _ in found]
        self._create_run(
            source, pages, by, lambda session, run_id: on_created(session, run_id, left_out)
        )
        return None

    @property
    def queue(self) -> QueueStore:
        return self._queue

    def _create_run(
        self,
        source: Source,
        pages: Sequence[Any],
        by: int | None,
        on_created: Callable[[Session, int], None] | None = None,
    ) -> int:
        """``pages``: address and id."""
        return self._queue.create_run(
            source.name,
            [url for url, _ in pages],
            _options(source, source.rules),
            contract=source.contract,
            pages_per_minute=source.pages_per_minute,
            pages_at_once=source.pages_at_once,
            created_by=by,
            source_id=source.id,
            page_ids=[page_id for _, page_id in pages],
            on_created=on_created,
        )


def _name_order(name: str) -> list[str | int]:
    """Numbers in a name count as such, so that "Source 2" comes before "Source 10". Every second
    part is one, so that only like is compared with like."""
    parts = re.split(r"([0-9]+)", name.casefold())
    return [int(part) if number % 2 else part for number, part in enumerate(parts)]


def _view(source: Source) -> SourceView:
    values = {name: getattr(source, name) for name in SourceView.__dataclass_fields__}
    order = None if source.search is None else SearchOrder.of(source.search)
    return SourceView(**values | {"search": order})


def _cards(session: Session, sources: Sequence[Source]) -> list[SourceCard]:
    ids = [source.id for source in sources]
    counts: defaultdict[int, Counter[str]] = defaultdict(Counter)
    for source_id, decision, read_state, count in session.execute(
        select(Page.source_id, Page.decision, Page.read_state, func.count())
        .where(Page.source_id.in_(ids), Page.gone_at.is_(None))
        .group_by(Page.source_id, Page.decision, Page.read_state)
    ):
        names = ["found", decision]
        if read_state is not None:
            names.append("failed" if read_state == "failed" else "read")
        if decision == "selected" and read_state in (None, "failed"):
            names.append("unread")
        counts[source_id].update(dict.fromkeys(names, count))
    doubts = select(Page.source_id, Page.decision, func.count()).where(
        Page.source_id.in_(ids), Page.doubt.is_not(None), Page.gone_at.is_(None)
    )
    for source_id, decision, count in session.execute(
        doubts.group_by(Page.source_id, Page.decision)
    ):
        names = ["doubtful"] + (["kept_back"] if decision == "selected" else [])
        counts[source_id].update(dict.fromkeys(names, count))
    news = count_news(session, ids)
    newest = select(func.max(Run.id)).where(Run.source_id.in_(ids)).group_by(Run.source_id)
    runs = {run.source_id: run for run in session.scalars(select(Run).where(Run.id.in_(newest)))}
    running = set(session.scalars(select(Source.id).where(is_running(Source.id))))
    # Of those whose records are still being collected nobody has to do anything.
    waits = (LlmJob.state == "paused", LlmJob.reason != "filling")
    of_these = LlmJob.source_id.in_(ids)
    ai_paused = set(session.scalars(select(LlmJob.source_id).where(of_these, *waits)))
    is_open = LlmJob.state.in_(("active", "paused"))
    ai_open = set(session.scalars(select(LlmJob.source_id).where(of_these, is_open)))
    left = select(Page.source_id, func.count()).where(
        Page.source_id.in_(ids), Page.gone_at.is_not(None)
    )
    gone = {one: count for one, count in session.execute(left.group_by(Page.source_id))}
    searched = {
        source_id: moment
        for source_id, moment in session.execute(
            select(
                Discovery.source_id,
                func.max(func.coalesce(Discovery.finished_at, Discovery.created_at)),
            )
            .where(Discovery.source_id.in_(ids))
            .group_by(Discovery.source_id)
        )
    }

    def active_at(source: Source) -> datetime:
        run = runs.get(source.id)
        ran = None if run is None else run.finished_at or run.created_at
        moments = (source.updated_at, searched.get(source.id), ran)
        return max(moment for moment in moments if moment is not None)

    return [
        SourceCard(
            source=_view(source),
            found=counts[source.id]["found"],
            selected=counts[source.id]["selected"],
            news=news.get(source.id, 0),
            doubtful=counts[source.id]["doubtful"],
            kept_back=counts[source.id]["kept_back"],
            unread=counts[source.id]["unread"],
            read=counts[source.id]["read"],
            failed=counts[source.id]["failed"],
            gone=gone.get(source.id, 0),
            last_run=None
            if (run := runs.get(source.id)) is None
            else LastRun(run.id, cast(RunState, run.state), run.created_at, run.finished_at),
            running=source.id in running,
            active_at=active_at(source),
            ai_paused=source.id in ai_paused,
            ai_active=source.id in ai_open - ai_paused,
        )
        for source in sources
    ]


def _rules(session: Session, source_id: int) -> dict[tuple[str, str], bool | None]:
    rule = SelectionRule
    query = select(rule.node, rule.origin, rule.take).where(rule.source_id == source_id)
    return {(node, origin): take for node, origin, take in session.execute(query)}


def _rules_of_new_files(
    session: Session, source_id: int, rows: Iterable[Mapping[str, Any]], rules: Rules
) -> dict[tuple[str, str], bool | None]:
    """A website that grows begins another file for the same kind of page, and the tree has one row
    for all of them. So the new file gets the rule of the others, if it is the same for each. The
    first one of another kind that only lists pages gets that of the other lists, whose row it has.
    """
    said: dict[tuple[str, str], dict[str, bool | None]] = defaultdict(dict)
    for (node, origin), take in rules.items():
        if (kind := kind_of(origin)) != origin:
            said[node, kind][origin] = take
            if is_listing(kind):
                said[node, LISTS][origin] = take
    wanted: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows if said else ():
        origin, kind = row["origin"], kind_of(row["origin"])
        if (row["node"], kind) not in said and is_listing(kind):
            kind = LISTS
        place = row["node"], kind
        if place in said and origin not in said[place]:
            wanted[place].add(origin)
    new: dict[tuple[str, str], bool | None] = {}
    for (node, kind), origins in wanted.items():
        before = said[node, kind]
        takes = set(before.values())
        if len(takes) == 1 and set(before) >= set(origins_in(session, source_id, node, kind)):
            new |= {(node, origin): next(iter(takes)) for origin in origins}
    session.add_all(
        SelectionRule(source_id=source_id, node=node, origin=origin, take=take)
        for (node, origin), take in new.items()
    )
    return new


def _host(node: str) -> str:
    return node[: node.index("/")]


def _blocked(source: Source) -> Sequence[str]:
    return () if source.search is None else SearchOrder.of(source.search).blocked


def _stop_feeds(session: Session, source_id: int, now: datetime) -> int:
    works = (Feed.source_id == source_id, Feed.revoked_at.is_(None), Feed.stopped_at.is_(None))
    stopped = update(Feed).where(*works).values(stopped_at=now, as_of=None, fingerprint=None)
    return len(session.scalars(stopped.returning(Feed.id)).all())


def _nodes_of(session: Session, source_id: int, domains: Collection[str]) -> list[str]:
    """The folders with pages of these domains."""
    nodes = session.scalars(select(Page.node).where(Page.source_id == source_id).distinct())
    return [node for node in nodes if covers(domains, _host(node))]


def _leave_domains(
    session: Session, source_id: int, domains: Collection[str], now: datetime
) -> None:
    """Leave all pages of these domains out, as a decision of the user: when the domains are
    allowed again, nothing of it holds back new ones."""
    if not domains:
        return
    pages = [
        Page.source_id == source_id,
        _is_one_of(Page.node, _nodes_of(session, source_id, domains)),
    ]
    _set_decision(session, pages, False, "user", now)


def _take_new_hosts(session: Session, source_id: int, rows: Iterable[dict[str, Any]]) -> None:
    """A list is there to be read: a host that has no rule yet gets one."""
    hosts = {row["node"][: row["node"].index("/") + 1] for row in rows}
    if hosts:
        session.execute(
            sqlite_insert(SelectionRule).on_conflict_do_nothing(),
            [{"source_id": source_id, "node": h, "origin": "", "take": True} for h in hosts],
        )


def _selected(source_id: int) -> list[ColumnElement[bool]]:
    return [Page.source_id == source_id, Page.decision == "selected", Page.gone_at.is_(None)]


def _wanted(
    source: Source, since: datetime | None, is_complete: bool, now: datetime, *, read_all: bool
) -> list[ColumnElement[bool]]:
    """The pages that an update reads: all of which nobody knows that they are as they were.

    A page that a discovery did not have, though that proves nothing, has no date that counts, so
    it is asked itself. One that has answered 404 is asked again for some time, as long as the
    website or the list still names it."""
    may_be_same: ColumnElement[bool] = and_(
        Page.read_state.in_(("success", "partial")),
        Page.lastmod.is_not(None),
        Page.lastmod == Page.read_lastmod,
    )
    if source.kind == "search":  # its date is that of the publication, which never changes
        may_be_same = false()
    is_named: ColumnElement[bool] = true()
    if since is not None and source.kind == "website":
        is_named = Page.last_seen_at >= since
        may_be_same = and_(may_be_same, or_(is_named, _CAN_BE_MISSED) if is_complete else is_named)
    comes_back = and_(Page.gone_by == "answer", is_named)
    live: ColumnElement[bool] = Page.gone_at.is_(None)
    if not read_all:
        live = and_(live, not_(func.coalesce(may_be_same, false())))
        comes_back = and_(comes_back, Page.gone_at > now - ASK_AGAIN)
    return [
        Page.source_id == source.id,
        Page.decision == "selected",
        or_(live, comes_back),
    ]


def _matching(session: Session, source_id: int, filter: PageFilter) -> list[ColumnElement[bool]]:
    wanted = [Page.source_id == source_id]
    if filter.node:  # the row "and n more" of the hosts has an empty one
        wanted.append(below(filter.node) if filter.below else Page.node == filter.node)
    if filter.origin is not None:
        origins = origins_in(session, source_id, filter.node or "", filter.origin)
        wanted.append(Page.origin.in_(origins or [filter.origin]))
    if filter.decision is not None:
        wanted.append(Page.decision == filter.decision)
    if filter.read_state == "unread":
        wanted.append(Page.read_state.is_(None))
    elif filter.read_state is not None:
        wanted.append(Page.read_state == filter.read_state)
    if filter.text:
        wanted.append(or_(in_address(Page.url, filter.text), contains(shown_title(), filter.text)))
    if filter.gone is not None:
        wanted.append(Page.gone_at.is_not(None) if filter.gone else Page.gone_at.is_(None))
    if filter.is_news:
        wanted.append(is_news(source_id))
    if filter.is_doubtful:
        wanted.append(Page.doubt.is_not(None))
    return wanted


def _set_decision(
    session: Session,
    pages: Iterable[ColumnElement[bool]],
    take: bool,
    by: Literal["rule", "user"],
    now: datetime,
) -> None:
    decision = "selected" if take else "rejected"
    changes = or_(
        Page.decision != decision, Page.decided_by.is_distinct_from(by), Page.doubt.is_not(None)
    )
    session.execute(
        update(Page)
        .where(*pages, changes)
        .values(
            decision=decision,
            decided_by=by,
            doubt=None,
            moved_at=case((is_given_out() != take, now), else_=Page.moved_at),
        ),
        execution_options={"synchronize_session": False},
    )


def _places(
    session: Session, source_id: int, rows: Iterable[tuple[str, str]]
) -> list[tuple[str, str]]:
    """What the rules for these rows of the tree are about: nodes, and origins in them."""
    found: dict[tuple[str, str], None] = {}
    for node, origin in rows:
        if origin:
            some = [(node, one) for one in origins_in(session, source_id, node, origin)]
        else:
            query = select(Page.id).where(Page.source_id == source_id, below(node)).limit(1)
            is_there = node.endswith("/") and session.scalar(query)
            some = [(node, "")] if is_there else []
        found |= dict.fromkeys(some)
    if not found:
        raise NodeNotFoundError
    return _outermost(dict.fromkeys(found, None))


def _decide_everything(
    session: Session, source: Source, take: bool, taken: Collection[tuple[str, str]], now: datetime
) -> None:
    """``taken``: the places that are taken in any case. In one statement, since a page that stays
    as it is has not moved."""
    is_search, rule = source.kind == "search", SelectionRule
    session.execute(delete(rule).where(rule.source_id == source.id))
    rules = dict.fromkeys(taken, True)
    if not is_search:
        nodes = session.scalars(select(Page.node).where(Page.source_id == source.id).distinct())
        hosts = {(f"{_host(node)}/", "") for node in nodes}
        rules = dict.fromkeys(hosts, take) | rules
    if rules:
        session.execute(
            insert(rule),
            [
                {"source_id": source.id, "node": node, "origin": origin, "take": one}
                for (node, origin), one in rules.items()
            ],
        )
    is_taken = or_(false(), *(covered(*key) for key in taken))
    decision = case((is_taken, "selected"), else_="selected" if take else "rejected")
    by = case((is_taken, "rule"), else_="user" if is_search else "rule")
    changes = or_(
        Page.decision != decision, Page.decided_by.is_distinct_from(by), Page.doubt.is_not(None)
    )
    if take and (blocked := _blocked(source)):
        spared = _nodes_of(session, source.id, blocked)
        changes = and_(changes, or_(is_taken, ~_is_one_of(Page.node, spared)))
    moves = is_given_out() != (decision == "selected")
    session.execute(
        update(Page)
        .where(Page.source_id == source.id, changes)
        .values(
            decision=decision,
            decided_by=by,
            doubt=None,
            moved_at=case((moves, now), else_=Page.moved_at),
        ),
        execution_options={"synchronize_session": False},
    )


def is_given_out() -> ColumnElement[bool]:
    """That a page is one of the selected ones that others get, if it is not gone: nobody doubts
    that it fits."""
    return and_(Page.decision == "selected", Page.doubt.is_(None))


def _page_views(source_id: int) -> Select[Any]:
    """The columns of `PageView`, in this order."""
    columns: dict[str, Any] = {
        name: getattr(Page, name) for name in PageView.__dataclass_fields__ if name != "is_news"
    }
    columns["title"] = shown_title()
    columns["is_news"] = func.coalesce(is_news(source_id), false())
    return select(*columns.values())


def _change_wish(session: Session, source_id: int, wish: str, now: datetime) -> None:
    """Every doubt was an answer to the wish before, so it goes with it."""
    source = _source(session, source_id)
    if (source.wish or "") == wish:
        return
    source.wish = wish or None
    session.execute(
        update(Page)
        .where(Page.source_id == source_id, Page.doubt.is_not(None))
        .values(doubt=None, moved_at=case((Page.decision == "selected", now), else_=Page.moved_at)),
        execution_options={"synchronize_session": False},
    )


def note_fit(
    session: Session, source_id: int, found: Mapping[int, str | None], now: datetime
) -> None:
    """What the language model says of selected pages that it has read, by their ids: why one does
    not fit, or None if it does. A page that a user has decided about stays as it is."""
    for page_id, doubt in found.items():
        session.execute(
            update(Page)
            .where(
                Page.id == page_id,
                Page.source_id == source_id,
                Page.decision == "selected",
                Page.decided_by.is_distinct_from("user"),
                Page.doubt.is_distinct_from(doubt),
            )
            .values(
                doubt=doubt,
                moved_at=case((Page.doubt.is_(None) != (doubt is None), now), else_=Page.moved_at),
            ),
            execution_options={"synchronize_session": False},
        )


def decide_hits(
    session: Session,
    source_id: int,
    take: Collection[int],
    doubts: Mapping[int, str],
    now: datetime,
) -> None:
    """What the language model says of the hits of a search order that nobody has decided about:
    those to ``take`` are selected as with "all", and the others stay open with their doubt."""
    is_open = (
        *(Page.source_id == source_id, Page.gone_at.is_(None)),
        *(Page.decision == "open", Page.decided_by.is_(None)),
    )
    _set_decision(session, [*is_open, _is_one_of(Page.id, take)], True, "user", now)
    for reason in set(doubts.values()):
        some = [page_id for page_id, one in doubts.items() if one == reason]
        session.execute(
            update(Page).where(*is_open, _is_one_of(Page.id, some)).values(doubt=reason),
            execution_options={"synchronize_session": False},
        )


def unjudged_hits(session: Session, source_id: int) -> list[int]:
    """The open hits of a search order of which the language model has not said anything yet.
    Those below a rule that asks are for a user."""
    rules = _rules(session, source_id)
    query = select(Page.id, Page.node, Page.origin).where(
        *(Page.source_id == source_id, Page.gone_at.is_(None), Page.decision == "open"),
        *(Page.decided_by.is_(None), Page.doubt.is_(None)),
    )
    return [
        page_id
        for page_id, node, origin in session.execute(query.order_by(Page.id))
        if rule_for(rules, node, origin) is None
    ]


def _outermost(rules: Rules) -> list[tuple[str, str]]:
    """Without those that lie in the folder of another one. Together they cover the same pages."""
    found: list[tuple[str, str]] = []
    folder = ""
    for node, origin in sorted(rules):  # so a folder comes before what lies in it
        if folder and node.startswith(folder):
            continue
        found.append((node, origin))
        if not origin:
            folder = node
    return found


def _decide_by(
    session: Session,
    source_id: int,
    rules: Rules,
    others: Iterable[ColumnElement[bool]],
    now: datetime,
) -> None:
    """Give the pages that the rules cover what these say. In one statement, since a page that a
    wider rule leaves and a narrower one takes has not moved in between."""
    # The first condition that is true counts, so the most specific rule comes first.
    ordered = sorted(rules, key=lambda key: (-len(key[0]), not key[1]))
    words = {True: "selected", False: "rejected", None: "open"}
    decision = case(*((covered(*key), words[rules[key]]) for key in ordered))
    moves = is_given_out() != (decision == "selected")
    changes = or_(
        Page.decision != decision, Page.decided_by.is_distinct_from("rule"), Page.doubt.is_not(None)
    )
    is_meant = or_(*(covered(*key) for key in _outermost(rules)))
    session.execute(
        update(Page)
        .where(Page.source_id == source_id, is_meant, *others, changes)
        .values(
            decision=decision,
            decided_by="rule",
            doubt=None,
            moved_at=case((moves, now), else_=Page.moved_at),
        ),
        execution_options={"synchronize_session": False},
    )

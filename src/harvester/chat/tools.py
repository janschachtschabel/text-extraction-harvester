"""What the tools of the chat do: they read, or they say what a proposal would be.

The model names everything by numbers that a result has shown. They are kept in the messages of
the chat (``more["numbers"]``), so a number that this chat has not shown leads nowhere.

Whatever websites or other people have written stands between marks, one line for each thing. No
tool opens an address that the model has named.
"""

import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, Final, Literal, Protocol

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from harvester.chat import prompt
from harvester.chat.dialog import Message
from harvester.chat.groups import ListedGroups
from harvester.chat.prompt import MORE_PAGES, explain, line
from harvester.chat.specs import (
    BY_NAME,
    MAX_SEARCH,
    ChangedField,
    DraftField,
    DraftSet,
    ListGroups,
    ListJobs,
    ListPages,
    ListSets,
    ListSources,
    OpenSource,
    ReadPage,
    SearchWeb,
    Show,
    ShowSource,
    SuggestFile,
    SuggestMetadata,
    SuggestReading,
    SuggestSelection,
    SuggestSetChange,
    SuggestSettings,
    SuggestSource,
    SuggestStop,
)
from harvester.db import Database
from harvester.exports.service import ExportFormat
from harvester.jobs.kinds import JobKind
from harvester.jobs.service import JobsService
from harvester.jobs.views import Job
from harvester.llm.answer import is_image_license
from harvester.llm.errors import NoProfileError
from harvester.llm.estimate import Estimator
from harvester.metadata.definition import FieldDef, Instruction, Label, SetDefinition, make_key
from harvester.metadata.editing import BASE, PlaceGoneError, taken_keys
from harvester.metadata.engine import LICENSE_PARTS, role_of
from harvester.metadata.errors import (
    DefinitionError,
    ExtensionNotFoundError,
    MetadataError,
    MetadataInputError,
    SetNotFoundError,
)
from harvester.metadata.models import PAGE_DATA
from harvester.metadata.service import MetadataService, SetView, offered
from harvester.proposals.kinds import (
    MAX_WISH,
    Among,
    FieldChange,
    FileOrder,
    Kind,
    MetadataChange,
    NamedJob,
    NewSet,
    NewSource,
    Reading,
    ReadingKind,
    ScheduleValues,
    Search,
    SetChange,
    SettingsChange,
    Stop,
)
from harvester.queue.dispatcher import (
    Dispatcher,
    Needs,
    NoWorkerError,
    SiteBusyError,
    SiteVisit,
    WorkerBusyError,
)
from harvester.queue.ledger import note_site
from harvester.queue.limits import SiteLimit
from harvester.queue.models import SitePause
from harvester.queue.store import site_of
from harvester.queue.timing import Sleep
from harvester.records.models import Record, RecordText
from harvester.records.service import RecordService
from harvester.selection.errors import JudgementOpenError
from harvester.selection.models import Judgement
from harvester.sources.discovery import PAGE_LIMIT, DiscoveryService
from harvester.sources.errors import (
    InputProblem,
    SourceBusyError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.extent import Extent
from harvester.sources.hits import is_public
from harvester.sources.models import Page, Source
from harvester.sources.reading import least_minutes
from harvester.sources.service import PageFilter, PageView, SourceCard, SourceService, SourceView
from harvester.sources.urls import clean_url, url_key, words_of
from harvester.statistics import Statistics
from harvester.updates.schedule import ScheduleInputError
from harvester.updates.service import UpdateService
from harvester.workers.client import (
    ExtractOptions,
    PageResult,
    WorkerClient,
    WorkerFeatures,
    search_payload,
)
from harvester.workers.errors import WorkerError
from harvester.workers.service import WorkerService, WorkerView

MAX_RESULT: Final = 8000  # characters
MAX_TEXT: Final = 4000  # of a page
READS: Final = 5  # pages that one turn may read
SEARCHES: Final = 3
_ROOM: Final = 7400  # of `MAX_RESULT` for the lines; the rest is for what we say about them
_MOST_SOURCES: Final = 20
_MOST_HITS: Final = 10
_MOST_FIELDS: Final = 50
SEARCH_LIMITS: Final = ("max_pages_reached", PAGE_LIMIT)  # so there may be more pages
_MOST_ERRORS: Final = 8
_PATIENCE: Final = timedelta(seconds=30)  # with a website or a worker that is busy
_EXTENTS: Final[Mapping[Extent, str]] = {
    "whole": "the whole website",
    "area": "one area of the website",
    "topic": "single pages on a topic, of this website alone",
}
_NO_EXTENT: Final[Mapping[InputProblem, str]] = {  # why there is no card
    "area_missing": "There is no card: this address is that of the whole website and names no "
    "area. Use the address of the area, or ask the user for it.",
    "terms_missing": "There is no card: a topic needs terms for the search.",
}
# Why nothing can search the internet, for the model to pass on; and how that changes.
type NoSearch = Literal[
    "no_worker",
    "no_search_worker",
    "busy",
    "failed",
    "unauthorized",
    "forbidden",
    "refused",
    "invalid_answer",
    "disk_full",
]
_NO_SEARCH: Final[Mapping[NoSearch, str]] = {
    "no_worker": "No worker is connected and switched on, so nothing can search the internet.",
    "no_search_worker": "None of the connected workers can search the internet.",
    "busy": "The workers that can search the internet are busy or do not answer right now. It may "
    "work in a few minutes.",
    "failed": "A worker has tried to search the internet, but the search engines gave no answer "
    "this time. It may work later.",
    "unauthorized": "The worker that can search the internet does not accept the key that is "
    "stored here.",
    "forbidden": "The key that is stored here for the worker may not search the internet.",
    "refused": "The worker did not take the request to search the internet. Trying again does not "
    "help.",
    "invalid_answer": "What answers at the address of the worker is no text-extraction service, so "
    "nothing can search the internet.",
    "disk_full": "The storage of the harvester is full, so it gives no work to the workers.",
}
_SEARCH_FOR_ADMINS: Final[Mapping[NoSearch, str]] = {
    "no_worker": 'The user is an admin and can connect one on the page "Worker" ("Workers").',
    "no_search_worker": "The user is an admin and can change it: SEARCH_ENABLED=true in the .env "
    'of the worker, then deploy it again. The page "Worker" ("Workers") shows whether it '
    "can.",
    "unauthorized": "The user is an admin and can enter the key of the worker again on the page "
    '"Worker" ("Workers").',
    "forbidden": "The user is an admin and can enter a key with more rights on the page "
    '"Worker" ("Workers").',
    "refused": 'The user is an admin. The page "Worker" ("Workers") shows the state and the '
    "version of the worker; perhaps it is too old.",
    "invalid_answer": "The user is an admin and can check the address of the worker on the page "
    '"Worker" ("Workers"), also whether https:// or http:// is right.',
    "disk_full": "The user is an admin and can make room: delete finished files and old backups.",
}
_BUSY_WORKER: Final = ("unreachable", "limited", "overloaded")
_JOBS: Final[Mapping[JobKind, str]] = {
    "search": "looking for pages",
    "reading": "reading pages",
    "update": "updating",
    "choosing": "choosing the right pages",
    "describing": "an AI fills fields",
}
_USUAL_CAP: Final = Decimal(5)  # USD, for a source without one, as its page suggests
_OPEN: Final = ("waiting", "running")
# What stands between spaces, brackets and quotation marks.
_ADDRESS: Final = re.compile("[^\\s<>\"'\u201e\u201c\u201d\u201a\u2018\u2019\u00bb\u00ab()\\[\\]]+")

type NumberKind = Literal["source", "group", "page", "set", "job"]
type Ref = tuple[Any, ...]


class SelectionJudge(Protocol):
    """What the chat needs of `selection.service.SelectionService`."""

    def begin(
        self,
        source_id: int,
        by: int | None,
        wish: str,
        *,
        among: Among = "all",
        chat_id: int | None = None,
    ) -> int: ...

    def get(self, judgement_id: int, /) -> "Judged": ...

    def cancel(self, judgement_id: int, /) -> None: ...


class Judged(Protocol):
    @property
    def reason(self) -> str | None: ...

    @property
    def proposal_id(self) -> int | None: ...


# What a tool gets and gives


class Numbers:
    """What the numbers of a chat stand for. One that was given stays, also for the same thing in
    a later list."""

    def __init__(self, messages: Sequence[Message]) -> None:
        self._refs: dict[str, dict[int, Ref]] = {}
        self._known: dict[tuple[str, Ref], int] = {}
        self.new: dict[str, dict[str, Ref]] = {}  # given since then, for the next message
        for message in messages:
            for kind, given in message.more.get("numbers", {}).items():
                for number, ref in given.items():
                    self._add(kind, int(number), tuple(ref))

    def _add(self, kind: str, number: int, ref: Ref) -> None:
        self._refs.setdefault(kind, {})[number] = ref
        self._known[kind, ref] = number

    def find(self, kind: NumberKind, number: int) -> Ref:
        ref = self._refs.get(kind, {}).get(number)
        if ref is None:
            raise RefusalError(
                f"This chat has shown no {kind} with the number {number}. List them."
            )
        return ref

    def pages(self) -> dict[int, tuple[int, int]]:
        """All of the pages: the ids of the source and of the page."""
        return {number: (ref[0], ref[1]) for number, ref in self._refs.get("page", {}).items()}

    def give(self, kind: NumberKind, *ref: Any) -> int:
        number = self._known.get((kind, ref))
        if number is None:
            number = max(self._refs.get(kind, {}), default=0) + 1
            self._add(kind, number, ref)
            self.new.setdefault(kind, {})[str(number)] = ref
        return number


@dataclass(frozen=True)
class Context:
    """The chat at the moment of a call."""

    chat_id: int
    user_id: int
    is_admin: bool  # as it is now, whatever it was when the chat began
    language: Literal["de", "en"]
    source_id: int | None
    messages: Sequence[Message]
    used: Counter[str]  # how often each tool was called in this turn


@dataclass(frozen=True)
class Card:
    """A proposal that nobody has stored yet."""

    kind: Kind
    payload: BaseModel
    source_id: int | None = None


@dataclass(frozen=True)
class Result:
    """``text`` is ours, ``data`` has what others have written. The rest is what the chat stores
    with it."""

    text: str
    data: str = ""
    numbers: Mapping[str, Mapping[str, Ref]] = field(default_factory=dict)
    card: Card | None = None
    foreign_address: bool = False  # of the card: no message of the user has it
    opens: int | None = None  # the source that the chat is about from now on
    judgement_id: int | None = None  # the result comes when this is over
    is_misfit: bool = False  # the arguments could not be read

    def whole(self) -> str:
        return f"{self.text}\n<data>\n{self.data}\n</data>" if self.data else self.text


class RefusalError(Exception):
    """A tool cannot do this; the sentence says why, and is for the model. ``data`` is what others
    have written."""

    def __init__(self, text: str, data: str = "") -> None:
        super().__init__(text)
        self.data = data


class _Lines:
    """Lines for a result, as many as there is room for."""

    def __init__(self, room: int = _ROOM) -> None:
        self._room = room
        self.lines: list[str] = []
        self.left_out = 0

    def add(self, text: str) -> bool:
        if self.left_out or len(text) + 1 > self._room:
            self.left_out += 1
            return False
        self._room -= len(text) + 1
        self.lines.append(text)
        return True

    def number(self, numbers: "Numbers", kind: NumberKind, ref: Ref, text: str) -> None:
        """A line with a number, which only something gets that is shown."""
        if self.left_out or len(text) + 9 > self._room:
            self.left_out += 1
        else:
            self.add(f"{numbers.give(kind, *ref)}. {text}")

    def note(self, what: str) -> str:
        return f" There was no room for {self.left_out} more {what}." if self.left_out else ""

    def __str__(self) -> str:
        return "\n".join(self.lines)


def problem_of(error: Exception) -> str | None:
    """What the model can do better about a proposal that nobody could carry out; None: it is not
    an error of this kind."""
    match error:
        case ValidationError():
            what = _misfits(error)
        case DefinitionError():
            what = "; ".join(f"{one.path}: {one.code}" for one in error.problems[:10])
        case SourceInputError() | MetadataInputError() | ScheduleInputError():
            what = error.problem
        case (
            SetNotFoundError() | ExtensionNotFoundError() | SourceNotFoundError() | PlaceGoneError()
        ):
            what = str(error)
        case _:
            return None
    return f"There is no card, since this does not fit: {line(what, 1500)}"


# The tools


class Toolbox:
    def __init__(
        self,
        database: Database,
        selection: SelectionJudge,
        sources: SourceService,
        discoveries: DiscoveryService,
        records: RecordService,
        metadata: MetadataService,
        updates: UpdateService,
        statistics: Statistics,
        dispatcher: Dispatcher,
        estimates: Estimator,
        workers: WorkerService,
        jobs: JobsService,
        groups: ListedGroups,
        now: Callable[[], datetime],
        sleep: Sleep,
    ) -> None:
        self._database = database
        self._selection = selection
        self._sources = sources
        self._discoveries = discoveries
        self._records = records
        self._metadata = metadata
        self._updates = updates
        self._statistics = statistics
        self._dispatcher = dispatcher
        self._estimates = estimates
        self._workers = workers
        self._jobs = jobs
        self._groups = groups
        self._now = now
        self._sleep = sleep
        # Those that wait for a worker are coroutines, the others use the database and block.
        self._waiting: dict[str, Callable[[Any, Context], Awaitable[Result]]] = {
            "read_page": self._read_page,
            "search_web": self._search_web,
        }
        self._blocking: dict[str, Callable[[Any, Context], Result]] = {
            "show_source": self._show_source,
            "list_sources": self._list_sources,
            "open_source": self._open_source,
            "list_groups": self._list_groups,
            "list_pages": self._list_pages,
            "list_sets": self._list_sets,
            "suggest_selection": self._suggest_selection,
            "suggest_source": self._suggest_source,
            "suggest_metadata": self._suggest_metadata,
            "suggest_settings": self._suggest_settings,
            "draft_set": self._draft_set,
            "suggest_reading": self._suggest_reading,
            "list_jobs": self._list_jobs,
            "suggest_stop": self._suggest_stop,
            "suggest_set_change": self._suggest_set_change,
            "suggest_file": self._suggest_file,
        }

    async def run(
        self,
        name: str,
        arguments: str,
        context: Context,
        in_thread: Callable[[Callable[[], Result]], Awaitable[Result]],
    ) -> Result:
        """What the call gives. Whatever is wrong with it is a result, too."""
        spec = BY_NAME.get(name)
        if spec is None:
            return Result("There is no such tool.", is_misfit=True)
        try:
            given = spec.model.model_validate_json(arguments or "{}")
        except ValidationError as error:
            text = f"The arguments do not fit. {_misfits(error)}"
            return Result(f"{text} Send the call again with all arguments.", is_misfit=True)
        try:
            if name in self._waiting:
                return await self._waiting[name](given, context)
            return await in_thread(partial(self._blocking[name], given, context))
        except RefusalError as refusal:
            return Result(str(refusal), refusal.data)
        except (SourceNotFoundError, SourceBusyError):  # it was there a moment ago
            return Result("This source is not there any more, or is being removed.")
        except (ValidationError, MetadataError) as error:  # of a card
            return Result(problem_of(error) or "There is no card.")

    # What they share

    def _subject(self, context: Context) -> int:
        if context.source_id is None:
            raise RefusalError(
                "This chat is about no source yet. Use list_sources and open_source, or "
                "suggest_source for a new one."
            )
        return context.source_id

    def _changeable(self, context: Context) -> SourceCard:
        """The source for a card that changes it."""
        card = self._sources.card(self._subject(context))
        if card.source.removing_at is not None:
            raise RefusalError("This source is being removed.")
        if card.source.contract and not context.is_admin:
            raise RefusalError(
                "There is an agreement with the website of this source, so only an admin can "
                "change this. The user is no admin and can ask one."
            )
        return card

    # Reading

    def _show_source(self, _: ShowSource, context: Context) -> Result:
        source_id = self._subject(context)
        card, lines = self._sources.card(source_id), _Lines()
        source = card.source
        counts = self._records.counts(source_id)
        chosen = self._metadata.get_set(source.metadata_set_id)
        search = self._discoveries.latest(source_id)
        update = next(iter(self._updates.list(source_id, limit=1)), None)
        lines.add(f"Name: {line(source.name)}")
        lines.add(f"Kind: {_purpose(source)}, {source.kind}. {_place(source)}")
        if source.wish:
            lines.add(f"Wish for its pages: {line(source.wish, 500)}")
        lines.add(f"State: {_state(card)}")
        lines.add(
            f"Pages: {card.found} found, {card.selected} selected, {card.read} read, "
            f"{card.failed} failed, {card.unread} selected but not read, {card.news} new ones "
            "wait for a decision"
        )
        lines.add(
            f"Texts: {counts.total}, of these {counts.changed} changed in the last reading, "
            f"{counts.partial} only in part, {counts.outdated} from an earlier reading"
        )
        ai = "off"
        if source.llm_enabled:
            cap = "no limit" if source.llm_cap is None else f"at most {source.llm_cap} USD per job"
            ai = f"on, {cap}" + (", and waits for somebody" if card.ai_paused else "")
        if source.with_metadata:
            lines.add(
                f"Metadata set: {line(chosen.name)}. Type of content for all pages: "
                f"{line(source.extension or 'as each page says')}. AI for empty fields: {ai}"
            )
            if source.rules_on:
                lines.add(
                    f"Rules for this website, used without AI: places for {len(source.selectors)} "
                    "fields. Only the page of the source for its rules changes them"
                )
        else:
            lines.add("Metadata: none, only the texts are wanted")
        lines.add(
            f"Reading: format {source.format}, mode {source.mode}, languages "
            f"{', '.join(source.languages) or 'any'}, {source.pages_per_minute} pages per "
            f"minute, preview images {source.preview}"
        )
        lines.add(f"Schedule: {_schedule(source)}")
        if card.last_run is not None:
            run = card.last_run
            lines.add(f"Last run: {run.state}, begun {run.created_at:%Y-%m-%d %H:%M} UTC")
        if search is not None:
            text = f"Last search for pages: {search.state}, {search.found} found"
            if search.error_code:
                text += f". {explain(search.error_code)}"
            elif any(one in SEARCH_LIMITS for one in search.warnings):
                text += f". {MORE_PAGES}"
            lines.add(text)
        if update is not None:
            text = f"Last update: {update.state}"
            if update.error_code:
                text += f". {explain(update.error_code)}"
            lines.add(text)
        if source.contract:
            lines.add("There is an agreement with the website: only admins change this source")
        figures = self._statistics.figures(source_id) if card.failed else None
        for code, count in figures.errors[:_MOST_ERRORS] if figures else ():
            lines.add(f"Failed, {count} pages: {explain(code)}")
        return Result("The source of this chat:", str(lines))

    def _list_sources(self, arguments: ListSources, context: Context) -> Result:
        wanted = (arguments.text or "").casefold()
        cards = [
            one
            for one in self._sources.list_sources()
            if one.source.removing_at is None
            and wanted in f"{one.source.name} {_place(one.source)}".casefold()
        ]
        numbers, lines = Numbers(context.messages), _Lines()
        for card in cards[:_MOST_SOURCES]:
            text = (
                f"{line(card.source.name, 150)} | {_purpose(card.source)}, {card.source.kind} | "
                f"{line(_place(card.source), 150)} | {_state(card)}, {card.found} pages, "
                f"{card.selected} selected, {card.read} read, {card.failed} failed, "
                f"{card.news} wait for a decision"
            )
            lines.number(numbers, "source", (card.source.id,), text)
        if not cards:
            return Result("There is no such source.")
        text = f"{len(cards)} sources and orders" + (
            f", the first {_MOST_SOURCES} of them:" if len(cards) > _MOST_SOURCES else ":"
        )
        return Result(text, str(lines), numbers.new)

    def _open_source(self, arguments: OpenSource, context: Context) -> Result:
        (source_id,) = Numbers(context.messages).find("source", arguments.number)
        shown = self._show_source(ShowSource(), replace(context, source_id=source_id))
        return replace(shown, text="This chat is about this source now:", opens=source_id)

    def _list_groups(self, arguments: ListGroups, context: Context) -> Result:
        source_id = self._subject(context)
        numbers, lines = Numbers(context.messages), _Lines()
        node: str | None = None
        if arguments.folder is not None:
            node, origin, is_rest = self._group(numbers, source_id, arguments.folder)
            if origin or is_rest:
                raise RefusalError("This group is no folder. list_pages shows its pages.")
        found = self._groups(source_id, node)
        if not found:
            raise RefusalError(
                "There are no groups below this folder. list_pages shows its pages."
                if node
                else "This source has no pages yet."
            )
        for one in found:
            name = line(one.node or "all other websites", 150) + (
                f" ({line(one.origin, 80)})" if one.origin else ""
            )
            if one.is_rest and one.node:
                name += " (the rest of this folder)"
            samples = "; ".join(line(text, 80) for text in one.samples)
            text = f"{name} | {one.pages} pages, {one.now} selected"
            if one.folders:
                etc = ", ..." if one.folders > len(one.names) else ""
                names = ", ".join(line(text, 40) for text in one.names)
                text += f", with {one.folders} folders in it: {names}{etc}"
            text += f" | such as: {samples}"
            ref = (source_id, one.node, one.origin, one.is_rest)
            lines.number(numbers, "group", ref, text)
        text = "Groups, each with its folder, where its pages were found, and examples:"
        return Result(text + lines.note("groups"), str(lines), numbers.new)

    def _group(self, numbers: Numbers, source_id: int, number: int) -> tuple[str, str, bool]:
        of, node, origin, is_rest = numbers.find("group", number)
        if of != source_id:
            raise RefusalError(f"The group {number} is of another source. Open that one first.")
        return node, origin, is_rest

    def _list_pages(self, arguments: ListPages, context: Context) -> Result:
        source_id = self._subject(context)
        numbers, lines = Numbers(context.messages), _Lines()
        wanted, note = PageFilter(text=arguments.text or None), ""
        if arguments.group is not None:
            node, origin, is_rest = self._group(numbers, source_id, arguments.group)
            wanted = replace(wanted, node=node, below=not origin, origin=origin or None)
            if is_rest:
                note = " These are all pages of the folder, also those of its other groups."
        found = self._sources.pages(source_id, _shown(wanted, arguments.show), arguments.part)
        if not found.total:
            return Result("There are no such pages.")
        for one, text in zip(found.items, _page_lines(found.items), strict=True):
            lines.number(numbers, "page", (source_id, one.id), text)
        text = f"{found.total} pages, part {found.page} of {found.pages}:{note}"
        return Result(text + lines.note("pages of this part"), str(lines), numbers.new)

    async def _read_page(self, arguments: ReadPage, context: Context) -> Result:
        if context.used["read_page"] >= READS:
            raise RefusalError(
                f"No more than {READS} pages in one answer. Go on with what you have."
            )
        source_id = self._subject(context)
        of, page_id = Numbers(context.messages).find("page", arguments.page)
        if of != source_id:
            raise RefusalError(f"Page {arguments.page} is of another source. Open that one first.")
        source, page = await asyncio.to_thread(self._page, source_id, page_id)
        text = page.text
        if text is None:
            text = await self._visit(source, page.url)
        shown = prompt.untagged(text[:MAX_TEXT].strip())
        data = f"Title: {line(page.title or '')}\nAddress: {line(page.url)}\n\n{shown}"
        where = "as it was read" if page.text is not None else "as it is on the website now"
        return Result(f"The beginning of page {arguments.page}, {where}:", data)

    def _page(self, source_id: int, page_id: int) -> tuple[SourceView, "_Page"]:
        query = (
            select(Page.url, Page.title, Record.title, RecordText.content)
            .outerjoin(Record, Record.page_id == Page.id)
            .outerjoin(RecordText, RecordText.record_id == Record.id)
            .where(Page.id == page_id, Page.source_id == source_id)
        )
        with self._database.read() as session:
            row = session.execute(query).one_or_none()
        if row is None:
            raise RefusalError("This page is not there any more.")
        url, found, read, text = row
        return self._sources.get(source_id), _Page(url, read or found, text)

    async def _visit(self, source: SourceView, url: str) -> str:
        """The text of a page that nobody has read, with the options of its source. It counts for
        the rate of the website like the pages of a run."""
        host = site_of(url)
        if host is None:
            raise RefusalError("This page cannot be opened.")
        options = ExtractOptions(
            mode=source.mode,
            format=source.format,
            languages=tuple(source.languages),
            contract=source.contract,
        )
        needs = Needs(
            contract=source.contract,
            browser=source.mode == "browser",
            workers=source.workers,
        )
        site = SiteVisit(host, SiteLimit(source.pages_per_minute, source.pages_at_once))
        until = self._now() + _PATIENCE
        while True:
            try:
                view = self._dispatcher.pick(needs)
                sent_at = self._now()

                def read(client: WorkerClient, features: WorkerFeatures = view.features) -> Any:
                    return client.extract(url, options, enforce=features.compliance_choice)

                result = await self._dispatcher.call(
                    read,
                    worker_id=view.id,
                    site=site,
                    agreement=source.id if source.contract else None,
                )
                break
            except (SiteBusyError, WorkerBusyError) as busy:
                if busy.until > until:
                    raise RefusalError("The website is busy right now. Try it later.") from None
                await self._sleep(max((busy.until - self._now()).total_seconds(), 0.1))
            except (NoWorkerError, WorkerError):
                raise RefusalError("No worker can read this page right now.") from None
        await asyncio.to_thread(self._note_visit, host, url, sent_at, result)
        if result.status == "failed" or result.data is None:
            raise RefusalError(f"The page could not be read. {explain(result.error_code)}")
        return result.data.content or "(no text)"

    def _note_visit(self, host: str, url: str, sent_at: datetime, result: PageResult) -> None:
        """What the website said to it counts for the others, too."""
        if result.status != "failed":
            with self._database.read() as session:
                if session.get(SitePause, host) is None:
                    return
        with self._database.write() as session:
            note_site(session, host, sent_at, result, self._now(), url=url)

    def _list_sets(self, _: ListSets, context: Context) -> Result:
        numbers = Numbers(context.messages)
        lists = _Lines(_ROOM // 3)
        for one in self._metadata.list_vocabularies():
            words = one.vocabulary
            name = line(words.name.get(context.language), 60)
            lists.add(f"- {words.key}: {name}, {len(words.entries)} values")
        sets = offered(self._metadata.list_sets())  # those of the users first, if room is short
        room = _ROOM - len(str(lists)) - 200
        lines = _Lines(room)
        for number, view in enumerate(sets):
            left = (room - len(str(lines))) // (len(sets) - number)
            if left < 120:
                lines.left_out += len(sets) - number
                break
            lines.add(_described(view, numbers.give("set", view.id), context.language, left - 2))
        text = "Sets, each with its fields and types of content, then the vocabularies by key."
        text += lines.note("sets") + lists.note("vocabularies")
        return Result(text, f"{lines}\n\nVocabularies:\n{lists}", numbers.new)

    async def _search_web(self, arguments: SearchWeb, context: Context) -> Result:
        if context.used["search_web"] >= SEARCHES:
            raise RefusalError(f"No more than {SEARCHES} searches in one answer.")
        if not arguments.terms or len(arguments.terms) > MAX_SEARCH:
            raise RefusalError(f"The terms need 1 to {MAX_SEARCH} characters.")
        if await asyncio.to_thread(self._has_contract, context):
            raise RefusalError(
                "There is an agreement with the website of a source that this chat is or was "
                "about, so nothing from this chat goes to a search engine. A new chat can search."
            )
        body = search_payload(line(arguments.terms), most=_MOST_HITS)
        try:
            found = await self._dispatcher.call(
                partial(self._discoveries.ask_in_turn, body), needs=Needs(search=True)
            )
        except (NoWorkerError, WorkerError) as error:
            reason = _no_search(error)
            raise RefusalError(await asyncio.to_thread(self._no_search, reason, context)) from None
        if found.data is None or found.status == "failed":
            raise RefusalError(await asyncio.to_thread(self._no_search, "failed", context))
        lines = _Lines()
        for hit in found.data.results[:_MOST_HITS]:
            url = clean_url(hit.url)
            if url is not None and is_public(site_of(url) or ""):
                snippet = line(hit.snippet or "", 300)
                lines.add(f"- {line(hit.title, 150)} | {line(url)} | {snippet}")
        if not lines.lines:
            return Result("Nothing was found.")
        return Result("What the search engines name:", str(lines))

    def _has_contract(self, context: Context) -> bool:
        """Of any source whose texts may be in this chat, also if it is about another one now."""
        messages = context.messages
        if any(one.more.get("contract") for one in messages):
            return True
        ids = {one.more.get("source_id") for one in messages} | {context.source_id}
        query = select(Source.id).where(
            Source.id.in_([one for one in ids if one is not None]), Source.contract
        )
        with self._database.read() as session:
            return session.scalar(query.limit(1)) is not None

    # Cards

    def _suggest_selection(self, arguments: SuggestSelection, context: Context) -> Result:
        source_id = self._subject(context)
        if not 0 < len(arguments.wish) <= MAX_WISH:
            raise RefusalError(f"The wish needs 1 to {MAX_WISH} characters.")
        card = self._sources.card(source_id)
        if card.source.removing_at is not None:
            raise RefusalError("This source is being removed.")
        with self._database.read() as session:
            begun = _begun(session, context, arguments.wish)
        if begun is not None:  # before a restart
            return Result("", judgement_id=begun)
        search = self._discoveries.latest(source_id)
        if not card.found and (search is None or search.state not in _OPEN):
            raise RefusalError(
                "This source has no pages yet. The user can search for them on its page."
            )
        try:
            judgement_id = self._selection.begin(
                source_id,
                context.user_id,
                arguments.wish,
                among=arguments.among,
                chat_id=context.chat_id,
            )
        except JudgementOpenError:
            raise RefusalError(
                "The pages of this source are being judged already, by somebody else or on the "
                "page of the source. Wait until that is over."
            ) from None
        return Result("", judgement_id=judgement_id)

    def _suggest_source(self, arguments: SuggestSource, context: Context) -> Result:
        wish = arguments.wish[:MAX_WISH]
        chosen: dict[str, Any] = {
            "purpose": arguments.purpose,
            "with_metadata": not arguments.texts_only,
        }
        what = "order" if arguments.purpose == "once" else "source"
        if arguments.kind == "search":
            search = Search(terms=tuple(arguments.terms or ()))
            source = NewSource(kind="search", search=search, wish=wish, **chosen)
            return Result(
                "The user sees a card for the new search order now.", card=Card("source", source)
            )
        address = clean_url(arguments.address or "")
        if address is None:
            raise RefusalError(
                "There is no card: this is no address of a website. Ask the user for it."
            )
        if arguments.extent is None:
            raise RefusalError(
                "There is no card: say with extent how much of the website the user wants, or ask."
            )
        if arguments.extent == "topic" and (reason := self._search_missing()) is not None:
            raise RefusalError(f"There is no card. {self._no_search(reason, context, address)}")
        try:
            source = NewSource.about(arguments.extent, address, arguments.terms or (), wish)
        except SourceInputError as error:
            raise RefusalError(_NO_EXTENT.get(error.problem, "There is no card.")) from None
        source = source.model_copy(update=chosen)
        is_foreign = url_key(address) not in _addresses_of_user(context.messages)
        text = (
            f"The user sees a card for the new {what} now: {_EXTENTS[arguments.extent]}. With it "
            "the user can also switch to another extent."
        )
        if source.kind == "website":
            text += (
                " Say so, and that the click only makes a list of the addresses there; nothing is "
                "read yet."
            )
        if is_foreign:
            text += " It says that the address did not come from the user, who has to check it."
        with self._database.read() as session:
            query = select(Source.start_url).where(Source.start_url.is_not(None))
            known = source.start_url
            if known and any(
                url_key(one or "") == url_key(known) for one in session.scalars(query)
            ):
                text += " There is a source with this address already; list_sources finds it."
        return Result(text, card=Card("source", source), foreign_address=is_foreign)

    def _search_missing(self) -> NoSearch | None:
        """None: a worker can search. Of one without a good check yet nobody knows."""
        workers = [one for one in self._workers.list_workers() if one.enabled]
        if not workers:
            return "no_worker"
        can = any(one.version is None or one.features.search for one in workers)
        return None if can else "no_search_worker"

    def _no_search(self, reason: NoSearch, context: Context, address: str | None = None) -> str:
        """What to tell the user, and how the wish can be met all the same. ``address``: of the
        website that it is about, if the model has said it."""
        parts = [_NO_SEARCH[reason]]
        if reason in _SEARCH_FOR_ADMINS:
            for_others = "The user is no admin and can ask one."
            parts.append(_SEARCH_FOR_ADMINS[reason] if context.is_admin else for_others)
        parts.append("Tell the user this reason.")
        if (pages := self._pages_there(context, address)) is not None:
            if address is None:
                parts.append("If the wish is about the website of the source of this chat:")
            parts.append(
                f"The wish can be met without it, since {pages}. Call suggest_selection now with "
                "the wish in the user's words; it judges these pages, and waits for a search that "
                "is still running. Do not ask the user for an area."
            )
        else:
            parts.append(
                "For one website it works without that, too: suggest_source with the extent whole, "
                "or area if the user has named one, and then suggest_selection with the wish."
            )
        return " ".join(parts)

    def _pages_there(self, context: Context, address: str | None) -> str | None:
        """That the source of this chat has pages to judge, or will have them. None: it has not, or
        the wish is about another website."""
        if context.source_id is None:
            return None
        card = self._sources.card(context.source_id)
        source = card.source
        if source.removing_at is not None or source.kind == "search":
            return None
        if address is not None and not _is_same_site(address, source.start_url):
            return None
        search = self._discoveries.latest(source.id)
        if search is not None and search.state in _OPEN:
            return "the harvester is looking for the pages of this website already"
        return f"{card.found} pages of this website are known already" if card.found else None

    def _suggest_metadata(self, arguments: SuggestMetadata, context: Context) -> Result:
        source = self._changeable(context).source
        set_id, extension = source.metadata_set_id, source.extension
        if arguments.set is not None:
            (set_id,) = Numbers(context.messages).find("set", arguments.set)
            if set_id != source.metadata_set_id:
                extension = None
        extension = arguments.extension or extension
        uses_ai = source.llm_enabled if arguments.with_ai is None else arguments.with_ai
        cap = None if arguments.cap is None else _usd(arguments.cap)
        if cap is not None and cap <= 0:
            raise RefusalError(
                "There is no card: the cap has to be at least 0.01 USD. For no cost at all set "
                "with_ai to false and cap to null."
            )
        text = "The user sees a card for the metadata now, with the old and the new values."
        if uses_ai:
            cap = cap or source.llm_cap or _USUAL_CAP
            try:
                self._estimates.for_records(source.id, 1)
            except NoProfileError:
                text += (
                    " But no AI is ready for metadata. An admin chooses one on the page "
                    '"KI" ("AI").'
                )
        change = MetadataChange(set_id=set_id, extension=extension, llm=uses_ai, cap=cap)
        return Result(text, card=Card("metadata", change, source.id))

    def _suggest_settings(self, arguments: SuggestSettings, context: Context) -> Result:
        source = self._changeable(context).source
        values = arguments.model_dump(exclude={"every", "at", "day", "month"}, exclude_none=True)
        if arguments.every is not None:
            values["schedule"] = ScheduleValues(
                every=arguments.every, at=arguments.at, day=arguments.day, month=arguments.month
            )
            if arguments.every != "never" and source.is_order:
                values.setdefault("purpose", "keep")
            if arguments.every != "never" and values.get("purpose") == "once":
                raise RefusalError("There is no card: an order is never updated by itself.")
        elif any(one is not None for one in (arguments.at, arguments.day, arguments.month)):
            raise RefusalError("There is no card: a time or a day needs every, too.")
        if not values:
            raise RefusalError("There is no card: no setting was named.")
        return Result(
            "The user sees a card for the settings now, with the old and the new values.",
            card=Card("settings", SettingsChange.model_validate(values), source.id),
        )

    def _draft_set(self, arguments: DraftSet, context: Context) -> Result:
        if not 0 < len(arguments.fields) <= _MOST_FIELDS:
            raise RefusalError(f"There is no card: a set needs 1 to {_MOST_FIELDS} fields.")
        fields: dict[str, FieldDef] = {}
        for one in arguments.fields:
            key = make_key(one.label_de or one.label_en, fields)
            fields[key] = _field(key, one, context.language)
        definition = SetDefinition(fields=tuple(fields.values()))
        return Result(
            "The user sees a card for the new metadata set now. Once it is made, "
            "suggest_set_change changes it, and suggest_metadata chooses it for a source.",
            card=Card("set", NewSet(name=arguments.name, definition=definition)),
        )

    def _suggest_reading(self, arguments: SuggestReading, context: Context) -> Result:
        source_id = self._subject(context)
        reading, costs, is_readable = self._reading(source_id, arguments.what, arguments.file)
        text = f"The user sees a card now that begins it: {reading_text(reading)}, {costs}."
        if reading.file is not None:
            text += f" After the reading the {reading.file} file is made by itself."
        if not is_readable:
            text += " But no worker can read these pages. An admin can add one."
        return Result(text, card=Card("reading", reading, source_id))

    def reading(self, source_id: int, before: Reading) -> Reading | None:
        """What this card about reading would say now; None: there could be no such card."""
        try:
            return self._reading(source_id, before.what, before.file)[0]
        except (RefusalError, SourceNotFoundError):
            return None

    def _reading(
        self, source_id: int, what: ReadingKind, file: ExportFormat | None
    ) -> tuple[Reading, str, bool]:
        """With the cost in words, and whether a worker can read the pages."""
        card = self._sources.card(source_id)
        source = card.source
        if source.removing_at is not None:
            raise RefusalError("This source is being removed.")
        if source.is_order and what != "new":
            raise RefusalError(
                "There is no card: this is an order, which is read once. If the user wants it kept "
                "up to date, suggest_settings with purpose keep makes a source of it."
            )
        if card.running:
            raise RefusalError(
                "The harvester is reading this source or looking for its pages right now. Wait "
                "until that is over."
            )
        pages = card.unread if what == "new" else card.selected
        if not pages:
            raise RefusalError(
                "All selected pages have been read already."
                if card.selected
                else "No page of this source is selected yet, so there is nothing to read."
            )
        workers = _able(self._workers.list_workers(), source)
        minutes = least_minutes(
            *(pages, card.selected, self._sources.tree(source.id), workers),
            per_minute=source.pages_per_minute,
            at_once=source.pages_at_once,
        )
        cost, costs = None, "no AI is asked"
        if source.llm_enabled:
            try:
                cost = self._estimates.for_records(source.id, pages).cost
                costs = "unknown cost of the AI" if cost is None else f"about {cost:.2f} USD"
            except NoProfileError:
                costs = "no AI is ready for the metadata"
        reading = Reading(what=what, pages=pages, minutes=minutes, cost=cost, file=file)
        return reading, costs, bool(workers)

    def _list_jobs(self, arguments: ListJobs, context: Context) -> Result:
        source_id = None if arguments.everywhere else self._subject(context)
        numbers, lines = Numbers(context.messages), _Lines()
        for one in self._jobs.list(source_id=source_id, is_open=True).items:
            lines.number(numbers, "job", (one.kind, one.id), _job_text(one))
        if not lines.lines:
            return Result("Nothing is running or waiting now.")
        return Result("What runs or waits now:" + lines.note("jobs"), str(lines), numbers.new)

    def _suggest_stop(self, arguments: SuggestStop, context: Context) -> Result:
        found: list[Job | None] = []
        if arguments.jobs is None:
            found += self._jobs.list(source_id=self._subject(context), is_open=True).items
        else:
            numbers = Numbers(context.messages)
            refs = [numbers.find("job", number) for number in dict.fromkeys(arguments.jobs)]
            found += [self._jobs.get(kind, id) for kind, id in refs]
        jobs = [one for one in found if one is not None and one.can_stop]
        if not jobs:
            raise RefusalError("Nothing is running that could be stopped; it is over already.")
        if arguments.pause:
            jobs = [one for one in jobs if one.can_pause]
            if not jobs:
                raise RefusalError(
                    "There is no card: this cannot pause, or it is paused already. It can only be "
                    "stopped for good. Offer that."
                )
        text = "The user sees a card now that "
        text += "pauses it; the user can have it go on." if arguments.pause else "stops it."
        named = tuple(NamedJob(kind=one.kind, id=one.id, name=one.source_name) for one in jobs)
        stop = Stop(jobs=named, pauses=arguments.pause)
        return Result(f"{text} What was read stays.", card=Card("stop", stop))

    def _suggest_set_change(self, arguments: SuggestSetChange, context: Context) -> Result:
        (set_id,) = Numbers(context.messages).find("set", arguments.set)
        view = self._metadata.get_set(set_id)
        definition, changes = view.definition, list[FieldChange]()
        for gone in arguments.remove or ():
            place, one = _named_field(definition, gone, context.language)
            changes.append(FieldChange(place=place, key=one.key))
        for wanted in arguments.change or ():
            place, one = _named_field(definition, wanted.field, context.language)
            field = _changed_field(one, wanted, context.language)
            if field == one:
                raise RefusalError("There is no card: one of the fields would not change.")
            changes.append(FieldChange(place=place, key=one.key, field=field))
        taken = taken_keys(definition, (BASE,))
        for new in arguments.add or ():
            key = make_key(new.label_de or new.label_en, taken)
            taken.add(key)
            changes.append(FieldChange(key=key, field=_field(key, new, context.language)))
        if not changes and not arguments.name:
            raise RefusalError("There is no card. Name what to add, to change or to remove.")
        if len({(one.place, one.key) for one in changes}) < len(changes):
            raise RefusalError("There is no card: name each field only once.")
        is_copy = view.builtin_key is not None
        name: str | None = arguments.name or None
        text = "The user sees a card now with what is added, changed and removed."
        if is_copy:
            name = name or self._copy_name(view, context.language)
            text += (
                " This is a template, which nobody can change, so the card makes a copy of it with "
                "the changes, as a set of its own."
            )
        change = SetChange(set_id=set_id, name=name, changes=tuple(changes))
        return Result(text, card=Card("set_change", change))

    def _copy_name(self, view: SetView, language: Literal["de", "en"]) -> str:
        """As the page of the sets would call it."""
        taken = {one.name for one in self._metadata.list_sets()}
        first = prompt.ui_text(language, f"set_template.{view.builtin_key}.name")
        name, number = prompt.ui_text(language, "sets.copy_name").format(name=first), 2
        while name in taken:
            again = prompt.ui_text(language, "sets.copy_name_again")
            name, number = again.format(name=first, number=number), number + 1
        return name

    def _suggest_file(self, arguments: SuggestFile, context: Context) -> Result:
        source_id = self._subject(context)
        if not self._records.counts(source_id).total:
            raise RefusalError(
                "There is no card: Nothing of this source was read yet, so there is nothing for a "
                "file. suggest_reading takes the kind of file, too."
            )
        return Result(
            f"The user sees a card now that makes the {arguments.format} file. It can be loaded "
            "down there as soon as it is ready.",
            card=Card("file", FileOrder(format=arguments.format), source_id),
        )


def _no_search(error: NoWorkerError | WorkerError) -> NoSearch:
    if isinstance(error, WorkerError):
        match error.kind:
            case "unauthorized" | "forbidden" | "refused" | "invalid_answer":
                return error.kind
        return "busy" if error.kind in _BUSY_WORKER else "failed"
    match error.reason:
        case "no_worker" | "no_search_worker" | "disk_full":
            return error.reason
    return "busy"


def _is_same_site(address: str, other: str | None) -> bool:
    """Also if one of them is a part of the other, as de.a.org is of a.org: people say the short
    name."""
    one, two = site_of(address), site_of(other or "")
    if one is None or two is None:
        return False
    return one == two or one.endswith(f".{two}") or two.endswith(f".{one}")


def _job_text(job: Job) -> str:
    text = f'{_JOBS[job.kind]}, source "{line(job.source_name, 100)}": {job.state}'
    if job.total is not None:
        return f"{text}, {job.done} of {job.total}"
    return f"{text}, {job.done} pages so far" if job.kind == "search" else text


def _named_field(
    definition: SetDefinition, name: str, language: Literal["de", "en"]
) -> tuple[str, FieldDef]:
    """A field, and the type of content that it belongs to."""
    fields = [(BASE, one) for one in definition.fields]
    fields += [
        (extension.key, one) for extension in definition.extensions for one in extension.fields
    ]
    wanted = " ".join(name.split()).casefold()
    found = [(place, one) for place, one in fields if one.key == wanted]
    found = found or [
        (place, one)
        for place, one in fields
        if wanted in (one.label.de.casefold(), one.label.en.casefold())
    ]
    if len(found) == 1:
        return found[0]
    lines = _Lines()
    for _, one in found or fields:
        lines.add(f"{one.key} = {line(one.label.get(language), 60)}")
    why = "There are several fields" if found else "The set has no field"
    raise RefusalError(
        f"There is no card. {why} with one of the names. Use a key of these:", str(lines)
    )


def _changed_field(
    field: FieldDef, wanted: ChangedField, language: Literal["de", "en"]
) -> FieldDef:
    """What the tool cannot say, such as the group, stays as it is."""
    values: dict[str, Any] = {
        "label": Label(de=wanted.label_de or field.label.de, en=wanted.label_en or field.label.en)
    }
    if wanted.type is not None and wanted.type != field.type:
        if field.fields:
            raise RefusalError(
                "There is no card: this field has parts, so its type can only be changed in the "
                "editor of the set."
            )
        values |= {"type": wanted.type, "pattern": None, "max_length": None, "vocabulary": None}
    if wanted.vocabulary:
        values["vocabulary"] = wanted.vocabulary
    if wanted.several is not None:
        values["multiple"] = wanted.several
    if wanted.required is not None:
        values["required"] = wanted.required
    if wanted.instruction is not None:
        new: dict[str, Any] = {language: wanted.instruction}
        values["instruction"] = field.instruction.model_copy(update=new)
    if wanted.page_source is not None:
        others = (one for one in field.page_sources if one != wanted.page_source)
        values["page_sources"] = (wanted.page_source, *others)
    return field.model_copy(update=values)


def reading_text(reading: Reading) -> str:
    most = "" if reading.what == "new" else "at most "
    return f"{most}{reading.pages} pages, {reading.minutes} minutes or more"


@dataclass(frozen=True)
class _Page:
    url: str
    title: str | None
    text: str | None  # None: nobody has read it


def _misfits(error: ValidationError) -> str:
    return "; ".join(
        f"{line('.'.join(map(str, one['loc'])), 80) or 'all'}: {line(one['msg'], 150)}"
        for one in error.errors(include_url=False, include_input=False, include_context=False)[:10]
    )


def _begun(session: Session, context: Context, wish: str) -> int | None:
    """The judgement that this very call has begun, if the process ended before the chat had
    noted that."""
    answers = [one for one in context.messages if one.role == "assistant"]
    known = [one.more["judgement_id"] for one in context.messages if "judgement_id" in one.more]
    query = select(Judgement.id).where(
        Judgement.chat_id == context.chat_id,
        Judgement.source_id == context.source_id,
        Judgement.wish == wish,
        Judgement.created_at >= answers[-1].at,
        Judgement.id.not_in(known),
    )
    return session.scalar(query.order_by(Judgement.id.desc()).limit(1))


def _addresses_of_user(messages: Sequence[Message]) -> set[str]:
    found = set()
    for message in messages:
        if message.role == "user":
            for word in _ADDRESS.findall(message.text):
                url = clean_url(word.rstrip(".,;:!?*_"))
                if url is not None:
                    found.add(url_key(url))
    return found


def _place(source: SourceView) -> str:
    if source.search is not None:
        return "Terms: " + ", ".join(source.search.terms)
    return source.start_url or "a list of addresses"


def _state(card: SourceCard) -> str:
    if card.source.removing_at is not None:
        return "is being removed"
    if card.last_run is not None and card.last_run.state in ("active", "paused"):
        return "is being read" if card.last_run.state == "active" else "reading is paused"
    if card.running:
        return "its pages are being looked for"
    if not card.found:
        return "has no pages yet"
    return "no page is selected yet" if not card.selected else "ready"


def _purpose(source: SourceView) -> str:
    return "order, read once" if source.is_order else "source, kept up to date"


def _schedule(source: SourceView) -> str:
    if source.schedule == "never":
        return "never updated by itself"
    day = "" if source.schedule_day is None else f", day {source.schedule_day}"
    if source.schedule_month is not None:
        day += f", month {source.schedule_month}"
    return f"{source.schedule} at {source.schedule_at}{day}"


def _shown(wanted: PageFilter, show: Show) -> PageFilter:
    match show:
        case "selected":
            return replace(wanted, decision="selected")
        case "open":
            return replace(wanted, decision="open")
        case "left_out":
            return replace(wanted, decision="rejected")
        case "unread":
            return replace(wanted, decision="selected", read_state="unread")
        case "failed":
            return replace(wanted, read_state="failed")
    return wanted


def _page_lines(pages: Sequence[PageView]) -> list[str]:
    """One for each, so short that there is room for all."""

    def texts(title: int, address: int) -> list[str]:
        found = []
        for one in pages:
            state = "left out" if one.decision == "rejected" else str(one.decision)
            if one.read_state is not None:
                state += f", {one.read_state}"
            if one.error_code is not None:
                state += f" ({line(one.error_code, 30)})"
            name = line(one.title or words_of(one.url), title)
            found.append(f"{name} | {line(one.url, address)} | {state}")
        return found

    for widths in ((100, 200), (70, 80)):
        found = texts(*widths)
        if sum(len(one) + 9 for one in found) < _ROOM:
            return found
    return texts(40, 45)


def _described(view: SetView, number: int, language: Literal["de", "en"], room: int) -> str:
    """A set on one line, with as many fields as there is room for."""
    note = " (template)" if view.builtin_key else ""
    note += " (what the pages say themselves)" if view.builtin_key == PAGE_DATA else ""
    note += " (the default of new sources)" if view.is_default else ""
    text = f"{number}. {line(view.name, 100)}{note}"
    kinds = [
        f"{one.key} = {line(one.label.get(language), 40)}" for one in view.definition.extensions
    ]
    if kinds:
        text += f" | types of content: {', '.join(kinds)}"
    fields = [one for one in view.definition.fields if one.active]
    text = f"{text[: max(room // 2, 80)]} | {len(fields)} fields: "
    names: list[str] = []
    for one in fields:
        name = line(one.label.get(language), 60)
        if len(text) + len(", ".join([*names, name])) > room - 5:
            names.append("...")
            break
        names.append(name)
    return text + ", ".join(names)


def _field(key: str, wanted: DraftField, language: Literal["de", "en"]) -> FieldDef:
    """What the page says of itself goes before an answer of the AI, as in all sets."""
    instruction = {language: wanted.instruction or ""}
    field = FieldDef(
        key=key,
        label=Label(de=wanted.label_de, en=wanted.label_en),
        type=wanted.type,
        multiple=wanted.several,
        required=wanted.required,
        vocabulary=wanted.vocabulary or None,
        instruction=Instruction(**instruction),
        page_sources=(wanted.page_source,) if wanted.page_source else (),
    )
    if role_of(field) in LICENSE_PARTS and is_image_license(field):
        return field.model_copy(update={"page_sources": ()})  # the page declares only its own
    return field


def _usd(amount: float) -> Decimal:
    try:
        return round(Decimal(str(amount)), 2)
    except InvalidOperation:  # too large, or no number at all
        raise RefusalError("There is no card: the cap is no amount of money.") from None


def _able(workers: Sequence[WorkerView], source: SourceView) -> list[WorkerView]:
    """The workers that can read the pages of the source and may; what one can do is not known
    before its first good check."""
    return [
        one
        for one in workers
        if one.enabled
        and (source.worker_ids is None or one.id in source.worker_ids)
        and (
            one.version is None
            or (
                (one.can_unblock or not source.contract)
                and (one.features.browser or source.mode != "browser")
            )
        )
    ]

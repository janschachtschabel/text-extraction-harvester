"""A language model judges which pages of a source fit a wish. What comes of it is a proposal;
nothing changes before a user confirms this.

    service = SelectionService(database, sources, dispatcher, caller, proposals, now)
    service.start()                 # in the event loop of the dispatcher, after it
    judgement_id = service.begin(source_id, by, "Alle Artikel")     # from any thread, as are
    service.get(judgement_id)                                       # `get`, `cancel`, ...
    await service.stop()            # before the dispatcher is stopped

Of a search order that takes only what fits, new hits are judged without a button, and what fits is
selected at once: by an update, which waits for it, or by itself after a search.

A judgement waits until no search for pages of the source is open. Then the model gives a verdict
on each group of the tree (`groups.cut`), and one with too many folders is divided further. Of
groups that it cannot judge some pages are read, and mixed ones are judged page by page. Hits of a
search order, and the selected pages when misfits are wanted, are judged page by page at once.

One task leads each judgement. What it has learned is in `Judgement.progress` before it goes on, so
after a restart at most the calls that were open are made again. All database work runs in one
thread of its own, but for what `Caller` books.
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from itertools import zip_longest
from math import ceil
from typing import Final, Literal, cast

import structlog
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from harvester import disk
from harvester.accounts.models import User
from harvester.chat.caps import cap_of
from harvester.chat.cards import name_card, name_stop
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.llm.caller import AT_ONCE, Caller, Cap
from harvester.llm.client import ChatMessage, Usage
from harvester.llm.errors import AskError, AskReason
from harvester.logging import place_of
from harvester.proposals.kinds import MAX_WISH, Among, Line, Selection
from harvester.proposals.models import Proposal
from harvester.proposals.service import ProposalService
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.selection import question
from harvester.selection.errors import JudgementNotFoundError, JudgementOpenError
from harvester.selection.groups import (
    EXCERPT,
    MOST,
    Group,
    NodeCount,
    Sample,
    as_samples,
    cut,
    divided,
    node_counts,
    page_ids,
    rule_counts,
    samples,
)
from harvester.selection.lines import proposed_lines
from harvester.selection.models import Judgement
from harvester.selection.progress import Key, Kind, OwnRule, Progress, Step
from harvester.selection.question import Language, Question
from harvester.selection.reading import CannotReadError, PageReader, Patience
from harvester.sources.errors import SourceBusyError, SourceNotFoundError
from harvester.sources.models import Discovery, Page, SelectionRule, Source
from harvester.sources.search import SearchOrder
from harvester.sources.service import (
    SourceService,
    decide_hits,
    selection_mark,
    unjudged_hits,
)
from harvester.updates.models import Update

type JudgementState = Literal["waiting", "judging", "done", "failed", "cancelled"]
# Why one has failed; the texts are those of `ui.proposal_words.ask_error_text`.
type JudgementReason = AskReason | Literal["internal_error"]

type LeftOut = Literal[
    "chat_cap",  # that of the chat was reached
    "cap",
    "no_answer",
    "untried",  # pages that it wanted to read had no turn
]

CAP: Final = Cap(usd=Decimal("0.25"), tokens=500_000, calls=40)
# With those that a crowded group is divided into; each round is one more question.
MOST_GROUPS: Final = 420
MOST_VISITS: Final = 30  # pages that one judgement reads
VISIT_TIME: Final = timedelta(minutes=3)  # for all of them, without the time that they wait
LONGEST_WAIT: Final = timedelta(minutes=30)  # for pages of others, which go first
_OPEN: Final = ("waiting", "judging")
_PER_GROUP: Final = 3  # pages that are looked at
# The most of an answer, with what the model thinks.
_ANSWER_TOKENS: Final = {"groups": 6000, "pages": 3000, "misfits": 4000}
_HALVINGS: Final = 3  # of a question that is too large, or whose answer is
# So many refusals in a row, and it is the endpoint, not a page. One page alone brings 4 at most.
_REFUSALS: Final = 8
_LONGEST_ANSWER: Final = 20_000  # signs that are sent back to be repaired
_TITLES: Final = 3  # of a group on the card
_MAX_TITLE: Final = 100  # signs there
_LOOK_AGAIN: Final = 1.0  # seconds, while a search for pages is open
_AFTER_CRASH: Final = 5.0  # seconds
_LOOK_EVERY: Final = timedelta(seconds=5)  # for the hits of searches that are over
_CRASHES: Final = 3  # of one judgement
# About, for the estimate: tokens of a group and of a page in a question, and in its answer.
_RULES_IN, _GROUP_IN, _PAGE_IN = 700, 130, 50
_GROUP_OUT, _PAGE_OUT = 25, 5

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class JudgementView:
    state: JudgementState
    reason: JudgementReason | None  # why it has failed
    groups: int  # that take part, and their pages; 0 while it waits
    pages: int
    calls: int
    cost: Decimal  # USD; 0 without prices
    proposal_id: int | None  # what came of it. None when done: there was no page, or no misfit
    id: int = 0
    source_id: int = 0
    chat_id: int | None = None
    among: Among = "all"
    wish: str = ""
    automatic: bool = False
    step: Step = "waiting"  # what it does now, and how far this is
    step_done: int = 0
    step_total: int = 0
    waits: bool = False  # for its turn, while pages of others are read
    can_go_on: bool = False  # it is over and has left something out: see ``goes_on`` of `begin`
    left_out: LeftOut | None = None  # why it has, although it is done
    created_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class Estimate:
    pages: int  # that take part
    groups: int  # 0: they are judged one by one at once
    calls: int  # as it is usual
    cost: Decimal | None  # USD, for these; None: the profile has no prices, or there is none
    most_calls: int
    most: Decimal  # USD: it stops before


@dataclass
class _Order:
    """A judgement that is not over."""

    id: int
    source_id: int
    chat_id: int | None
    by: int | None
    among: Among
    wish: str
    automatic: bool
    progress: Progress
    # What its steps have looked up, by the numbers of the groups.
    samples: dict[int, list[Sample]] = field(default_factory=dict)
    members: dict[int, list[int]] = field(default_factory=dict)
    refusals: int = 0  # of the model, one after the other


class _OverError(Exception):
    """The judgement was cancelled, or its source is gone."""


class SelectionService:
    def __init__(
        self,
        database: Database,
        sources: SourceService,
        dispatcher: Dispatcher,
        caller: Caller,
        proposals: ProposalService,
        now: Clock,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._database = database
        self._sources = sources
        self._caller = caller
        self._proposals = proposals
        self._now = now
        self._sleep = sleep
        self._reader = PageReader(database, dispatcher, self._in_thread, now, sleep)
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._tasks: dict[int, asyncio.Task[None]] = {}

    # For the server

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the judgements have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="selection")
        self._main = asyncio.create_task(self._supervise(), name="judgements")

    async def stop(self) -> None:
        """End within some seconds. The next start goes on with what is open."""
        main, self._main = self._main, None
        if main is None or self._executor is None:
            return
        tasks = [main, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # A transaction that has begun is finished, and nothing new begins.
        await self._in_thread(lambda: None)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        """Look at once at what there is to do."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    # For the pages and the chat; these block

    def begin(
        self,
        source_id: int,
        by: int | None,
        wish: str,
        *,
        among: Among = "all",
        chat_id: int | None = None,
        automatic: bool = False,
        goes_on: int | None = None,
    ) -> int:
        """Judge the live pages of a source: ``all`` of them, those that are still ``open``, or
        the ``selected`` ones, to find those that do not belong there; then ``wish`` is what does
        not. Without a wish that of the source counts. Of a search order ``all`` are the open hits.

        ``goes_on``: another judgement of the source that is over. Its wish and its pages count,
        its verdicts are taken over, and only what it has not looked at is asked about.

        `JudgementOpenError` if one of the source is not over, `SourceNotFoundError`, and
        `SourceBusyError` while the source is being removed."""
        with self._database.write() as session:
            judgement_id = self._add(
                session,
                source_id,
                by,
                wish,
                among=among,
                chat_id=chat_id,
                automatic=automatic,
                goes_on=goes_on,
            )
        self.wake()
        return judgement_id

    def begin_automatic(self, session: Session, source_id: int, by: int | None) -> int | None:
        """For a search order that takes what fits: judge the hits of which nothing is said yet,
        and select those that fit, without a proposal; the others stay open with their reason. In
        the transaction of the caller, who calls ``wake`` after it. None: there is nothing to
        judge. `SourceBusyError` while another judgement of the source is open."""
        source = session.get(Source, source_id)
        if source is None or not _takes_fitting(source) or not unjudged_hits(session, source_id):
            return None
        try:
            return self._add(session, source_id, by, "", among="open", automatic=True)
        except JudgementOpenError as error:
            raise SourceBusyError from error

    def _add(
        self,
        session: Session,
        source_id: int,
        by: int | None,
        wish: str,
        *,
        among: Among,
        chat_id: int | None = None,
        automatic: bool = False,
        goes_on: int | None = None,
    ) -> int:
        source = session.get(Source, source_id)
        if source is None:
            raise SourceNotFoundError
        if source.removing_at is not None:
            raise SourceBusyError
        query = select(Judgement.id).where(
            Judgement.source_id == source_id, Judgement.state.in_(_OPEN)
        )
        if (other := session.scalar(query.limit(1))) is not None:
            raise JudgementOpenError(other)
        progress = Progress()
        if goes_on is not None:
            before = session.get(Judgement, goes_on)
            # That of a chat is only for this chat.
            if before is None or before.source_id != source_id or before.chat_id != chat_id:
                raise JudgementNotFoundError
            progress = Progress.of(before.progress).carried_over()
            wish, among = before.wish, cast(Among, before.among)
        row = Judgement(
            source_id=source_id,
            chat_id=chat_id,
            among=among,
            wish=wish.strip()[:MAX_WISH],
            state="waiting",
            progress=progress.as_json(),
            cap=CAP.usd,
            automatic=automatic,
            created_by=by,
            created_at=self._now(),
        )
        session.add(row)
        session.flush()
        _log.info(
            "judgement_begun",
            **{"judgement_id": row.id, "source_id": source_id, "chat_id": chat_id},
            **{"among": among, "automatic": automatic, "goes_on": goes_on},
        )
        return row.id

    def cancel(self, judgement_id: int) -> None:
        """Without effect on one that is over. What was paid stays paid."""
        with self._database.write() as session:
            row = session.get(Judgement, judgement_id)
            if row is None:
                raise JudgementNotFoundError
            if row.state not in _OPEN:
                return
            row.state, row.finished_at = "cancelled", self._now()
        _log.info("judgement_over", judgement_id=judgement_id, state="cancelled")
        self.wake()

    def get(self, judgement_id: int) -> JudgementView:
        with self._database.read() as session:
            row = session.get(Judgement, judgement_id)
            if row is None:
                raise JudgementNotFoundError
            return self._view(session, row)

    def latest(self, source_id: int) -> JudgementView | None:
        """The last one of a source, also one that a chat has begun."""
        query = select(Judgement).where(Judgement.source_id == source_id)
        with self._database.read() as session:
            row = session.scalar(query.order_by(Judgement.id.desc()).limit(1))
            return None if row is None else self._view(session, row)

    def _view(self, session: Session, row: Judgement) -> JudgementView:
        progress = Progress.of(row.progress)
        used = self._caller.used(judgement_id=row.id)
        proposal = select(Proposal.id).where(Proposal.judgement_id == row.id)
        is_over = row.state not in _OPEN
        left_out = _left_out(progress) if is_over else None
        return JudgementView(
            state=cast(JudgementState, row.state),
            reason=cast(JudgementReason | None, row.reason),
            groups=len(progress.groups),
            pages=sum(one.pages for one in progress.groups),
            calls=used.calls,
            cost=used.cost,
            proposal_id=session.scalar(proposal.order_by(Proposal.id.desc()).limit(1)),
            id=row.id,
            source_id=row.source_id,
            chat_id=row.chat_id,
            among=cast(Among, row.among),
            wish=row.wish,
            automatic=row.automatic,
            step=progress.step,
            step_done=progress.done,
            step_total=progress.total,
            waits=progress.waits,
            can_go_on=left_out is not None or row.state == "failed",
            left_out=left_out,
            created_at=row.created_at,
            finished_at=row.finished_at,
        )

    def estimate(self, source_id: int, among: Among = "all") -> Estimate:
        """What a judgement would cost, about."""
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            kind = _kind_of(source, among)
            counts = node_counts(session, source_id, _taking_part(kind, among))
            pages = sum(one.pages for one in counts)
            parts = cut(counts, _rules(session, source_id)) if kind == "groups" else []
        in_one = question.MISFITS_PER_CALL if kind == "misfits" else question.PAGES_PER_CALL
        by_page = ceil(pages / in_one)
        most_calls = min(by_page + (1 if parts else 0), cast(int, CAP.calls))
        calls = min(1, len(parts)) if kind == "groups" else most_calls
        judged = min(pages, calls * in_one)
        read = calls * _RULES_IN + (len(parts) * _GROUP_IN if parts else judged * _PAGE_IN)
        written = len(parts) * _GROUP_OUT if parts else judged * _PAGE_OUT
        return Estimate(
            pages=pages,
            groups=len(parts),
            calls=calls,
            cost=self._caller.price(Usage(input=read, output=written)),
            most_calls=most_calls,
            most=CAP.usd,
        )

    # The work

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, partial(function, *args, **kwargs)
        )

    async def _supervise(self) -> None:
        while True:
            try:
                await self._in_thread(self._begin_for_new_hits)
            except Exception as error:  # what is ordered goes on all the same
                _log.error("new_hits_not_looked_at", **place_of(error))
            try:
                orders = await self._in_thread(self._read)
            except Exception as error:  # such as a lock of the database
                _log.error("judgements_not_read", **place_of(error))
                await self._sleep(_AFTER_CRASH)
                continue
            for one, task in self._tasks.items():
                if one not in orders:
                    task.cancel()
            for one, order in orders.items():
                if one not in self._tasks:
                    self._begin_task(order)
            await self._alarm.wait_until(self._now() + _LOOK_EVERY)

    def _begin_for_new_hits(self) -> None:
        """After searches without an update. Once for each search, also if this fails: the next
        search brings what is left another time."""
        with self._database.read() as session:
            found = session.execute(_WITH_NEW_HITS).all()
        for source_id, by in found:
            with contextlib.suppress(SourceBusyError), self._database.write() as session:
                self.begin_automatic(session, source_id, by)

    def _begin_task(self, order: _Order) -> None:
        async def run() -> None:
            try:
                await self._judge_safely(order)
            except Exception as error:  # such as a full disk; what is stored brings it back
                _log.error("judgement_task_failed", judgement_id=order.id, **place_of(error))
                await self._sleep(_AFTER_CRASH)

        def ended(_: asyncio.Task[None]) -> None:
            del self._tasks[order.id]
            self._alarm.ring()

        self._tasks[order.id] = asyncio.create_task(run(), name=f"judgement-{order.id}")
        self._tasks[order.id].add_done_callback(ended)

    def _read(self) -> dict[int, _Order]:
        with self._database.read() as session:
            rows = session.scalars(select(Judgement).where(Judgement.state.in_(_OPEN)))
            return {
                row.id: _Order(
                    *(row.id, row.source_id, row.chat_id, row.created_by),
                    *(cast(Among, row.among), row.wish, row.automatic),
                    Progress.of(row.progress),
                )
                for row in rows
            }

    async def _judge_safely(self, order: _Order) -> None:
        for crash in range(1, _CRASHES + 1):
            try:
                await self._judge(order)
                return
            except _OverError:
                return
            except AskError as error:
                await self._in_thread(self._fail, order, error.reason)
                return
            except Exception as error:
                if disk.is_full_error(error) and not self._caller.has_room():
                    raise  # no fault of the judgement, and a new task takes it up again
                _log.error(
                    "judgement_crashed", judgement_id=order.id, crash=crash, **place_of(error)
                )
                await self._sleep(_AFTER_CRASH)
            # From what is stored, as after a restart.
            again = (await self._in_thread(self._read)).get(order.id)
            if again is None:
                return
            order = again
        await self._in_thread(self._fail, order, "internal_error")

    async def _judge(self, order: _Order) -> None:
        progress = order.progress
        if not progress.mark:
            while await self._in_thread(self._is_searching, order):
                await self._sleep(_LOOK_AGAIN)
            await self._in_thread(self._survey, order)
            await self._store(order)
        try:
            if progress.kind == "groups":
                await self._ask_groups(order)
                while await self._in_thread(self._split_crowd, order):
                    await self._store(order)
                    await self._ask_groups(order)
                await self._look(order)
            await self._ask_pages(order)
        except AskError as error:
            # With what is there. After any other error the next one goes on with it.
            if error.reason != "cap":
                raise
            progress.is_limited = True
        await self._in_thread(self._look_up_members, order)
        lines: list[Line] = []
        if not order.automatic:
            waiting = await self._in_thread(self._waiting_places, order)
            lines = await self._in_thread(proposed_lines, progress, order.members, waiting)
        await self._in_thread(self._finish, order, lines)

    # 1. What there is to judge

    def _is_searching(self, order: _Order) -> bool:
        with self._database.read() as session:
            self._row(session, order)
            query = exists().where(
                Discovery.source_id == order.source_id,
                Discovery.state.in_(("waiting", "running")),
            )
            return bool(session.scalar(select(query)))

    def _survey(self, order: _Order) -> None:
        """All from one state of the database, and with its mark: so a tick that a user sets
        meanwhile is not run over by the proposal."""
        progress = order.progress
        with self._database.read() as session:
            source = session.get(Source, order.source_id)
            if source is None:
                raise _OverError
            user = None if order.by is None else session.get(User, order.by)
            progress.language = cast(Language, (user and user.language) or "de")
            progress.kind = kind = _kind_of(source, order.among)
            progress.wish = order.wish or _wish_of(source)
            if kind == "misfits":
                progress.wish, progress.chosen_for = order.wish, source.wish or ""
            progress.mark = selection_mark(session, order.source_id)
            progress.judged_at = self._now()
            among = _taking_part(kind, order.among)
            counts = node_counts(session, order.source_id, among)
            rules = _rules(session, order.source_id)
            if kind == "hits":
                pages = sum(one.pages for one in counts)
                if order.automatic:
                    order.members = {1: unjudged_hits(session, order.source_id)}
                    pages = len(order.members[1])
                progress.groups = [Group(1, "", "", pages, True, "none")] if pages else []
                return
            progress.groups = cut(counts, rules)
            for one in progress.groups:  # what is taken over may be about another tree
                if one.key in progress.said:
                    progress.say(one, *progress.said[one.key])
            everything = counts if among == "all" else node_counts(session, order.source_id)
            decided = rule_counts(everything, rules)
            progress.rules = [OwnRule(*key, rules[key], decided[key]) for key in sorted(rules)]
            if kind == "groups":
                order.samples = samples(session, order.source_id, progress.groups, among=among)
                progress.titles = {number: _titles(some) for number, some in order.samples.items()}

    def _look_up_samples(self, order: _Order) -> None:
        if not order.samples:
            with self._database.read() as session:
                order.samples = samples(
                    session, order.source_id, order.progress.groups, among=order.among
                )

    def _look_up_members(self, order: _Order) -> None:
        """The pages of the groups that are judged page by page."""
        progress = order.progress
        numbers = {
            one.number
            for one in progress.groups
            if progress.kind != "groups" or not one.node or progress.verdict(one.key) == "mixed"
        }
        if order.members.keys() >= numbers:
            return
        with self._database.read() as session:
            if order.automatic:
                order.members = {1: unjudged_hits(session, order.source_id)}
                return
            if progress.kind == "hits":
                query = select(Page.id).where(
                    Page.source_id == order.source_id,
                    Page.gone_at.is_(None),
                    Page.decision == "open",
                )
                order.members = {1: list(session.scalars(query.order_by(Page.id)))}
                return
            found = page_ids(
                *(session, order.source_id, progress.groups),
                _taking_part(progress.kind, order.among),
                # What a user has decided about a page stays, so there is nothing to ask.
                without_own=progress.kind == "groups",
            )
        order.members = {number: found[number] for number in numbers}

    def _waiting_places(self, order: _Order) -> list[NodeCount]:
        """Where pages wait for a decision, which a rule for misfits must not take from a user."""
        if order.progress.kind != "misfits":
            return []
        with self._database.read() as session:
            return node_counts(session, order.source_id, "open")

    # 2. One verdict for each group

    async def _ask_groups(self, order: _Order) -> None:
        progress = order.progress
        waiting = [
            one
            for one in progress.groups
            if one.node and one.key not in progress.said and one.key not in progress.notes
        ]
        if not waiting:
            return
        await self._in_thread(self._look_up_samples, order)
        done = len(progress.groups) - len(waiting)
        await self._begin_step(order, "groups", len(progress.groups), done)
        await self._put_groups(order, waiting, order.samples)

    def _split_crowd(self, order: _Order) -> bool:
        """Divide the largest group that holds too many folders and pages for one verdict, so that
        its parts can be asked about. False: there is none, or no room for more groups."""
        progress = order.progress
        crowds = [one for one in progress.groups if progress.notes.get(one.key) == "crowded"]
        room = MOST_GROUPS - len(progress.groups) + 1
        if not crowds or room < 2:
            return False
        keys = dict.fromkeys((one.key for one in progress.groups), None)
        with self._database.read() as session:
            counts = node_counts(session, order.source_id, order.among)
            rules = _rules(session, order.source_id)
            for crowd in sorted(crowds, key=lambda one: -one.pages):
                parts = divided(crowd, progress.groups, counts, rules, keys, min(MOST, room))
                if len(parts) > 1:
                    break
            else:
                return False
            others = [one for one in progress.groups if one is not crowd]
            progress.groups = sorted([*others, *parts], key=lambda one: (-one.pages, one.key))
            del progress.said[crowd.key], progress.notes[crowd.key]
            progress.read.discard(crowd.key)
            order.samples = samples(session, order.source_id, progress.groups, among=order.among)
        progress.titles.pop(crowd.number, None)
        progress.titles |= {one.number: _titles(order.samples[one.number]) for one in parts}
        return True

    async def _put_groups(
        self,
        order: _Order,
        groups: Sequence[Group],
        shown: dict[int, list[Sample]],
        *,
        were_read: bool = False,
    ) -> None:
        """Once more about those that the answer leaves out, as it happens in long lists."""
        progress = order.progress
        left_out: list[Group] = []

        async def keep(asked: Sequence[Group], said: dict[int, question.Said] | None) -> None:
            settled = []
            for one in asked:
                answer = None if said is None else said[one.number]
                if answer is not None and answer.is_answer:
                    progress.say(one, answer.verdict, answer.reason)
                elif said is None or is_last:
                    progress.notes[one.key] = "no_answer"
                else:
                    left_out.append(one)
                    continue
                settled.append(one.key)
            if were_read:
                progress.read |= set(settled)
            else:
                progress.done += len(settled)
            await self._store(order)

        for is_last in (False, True):
            asked, left_out = (left_out if is_last else groups), []
            if asked:
                await self._put(
                    order,
                    asked,
                    lambda some: question.groups(progress.wish, some, shown, progress.language),
                    question.read_groups,
                    keep,
                    "groups",
                )

    # 3. A look at some pages

    async def _look(self, order: _Order) -> None:
        """Read three pages each of the groups that the model could not judge, and of those of
        which it has seen nothing but numbers; then ask about these once more."""
        progress = order.progress
        unread = [
            one
            for one in progress.groups
            if one.node
            and one.key not in progress.read
            and progress.notes.get(one.key) not in ("unread", "untried", "crowded")
        ]
        if not unread:
            return
        await self._in_thread(self._look_up_samples, order)
        for one in unread:
            if all(page.is_bare for page in order.samples.get(one.number, ())):
                progress.say(one, "unsure", "")  # whatever it has guessed, or not
        unsure = [one for one in unread if progress.verdict(one.key) == "unsure"]
        if not unsure:
            return
        chosen = {
            one.number: _some(order.samples.get(one.number, []), _PER_GROUP) for one in unsure
        }
        ids = [page.page_id for some in chosen.values() for page in some]
        stored = await self._in_thread(self._as_samples, ids, question.READ_SIGNS)
        await self._begin_step(order, "looking", len(ids))
        await self._visit(order, chosen, stored)

        def with_text(page: Sample) -> Sample:
            page = stored.get(page.page_id, page)
            title, text = progress.texts.get(page.page_id, ("", ""))
            if title and not page.has_title:
                page = replace(page, title=title, has_title=True)
            return replace(page, text=text) if text else page

        shown = {
            one.number: [with_text(page) for page in order.samples.get(one.number, ())]
            for one in unsure
        }
        judged = [one for one in unsure if any(page.text for page in shown[one.number])]
        for one in unsure:
            if one not in judged:
                wanted = [page for page in chosen[one.number] if page.page_id in stored]
                has_all = all(page.page_id in progress.texts for page in wanted)
                progress.notes[one.key] = "unread" if has_all else "untried"
        await self._store(order)
        if judged:
            await self._put_groups(order, judged, shown, were_read=True)

    def _as_samples(self, ids: Sequence[int], signs: int) -> dict[int, Sample]:
        with self._database.read() as session:
            return as_samples(session, ids, signs)

    async def _visit(
        self, order: _Order, chosen: dict[int, list[Sample]], stored: dict[int, Sample]
    ) -> None:
        """Read those without a stored text, first one of each group, then the second ones; the
        largest groups first, if they are too many."""
        texts = order.progress.texts
        without = [
            [page for page in some if page.page_id in stored and not stored[page.page_id].text]
            for some in chosen.values()
        ]
        wanted: set[int] = set()
        for some in without:
            if len(wanted) + len(some) <= MOST_VISITS:
                wanted |= {page.page_id for page in some}
        turns = [page for turn in zip_longest(*without) for page in turn if page is not None]
        waiting = [page for page in turns if page.page_id in wanted and page.page_id not in texts]
        if not waiting:
            return
        source = await self._in_thread(self._sources.get, order.source_id)

        async def on_wait(waits: bool) -> None:
            if order.progress.waits != waits:
                order.progress.waits = waits
                await self._store(order)

        patience = Patience(self._now() + VISIT_TIME, LONGEST_WAIT, on_wait)
        for page in waiting:
            try:
                found = await self._reader.read(page.url, source, patience)
            except CannotReadError:
                _log.info("judgement_cannot_read", judgement_id=order.id)
                order.progress.waits = False
                return
            title, text = found or ("", "")
            text = " ".join(text[: 4 * question.READ_SIGNS].split())[: question.READ_SIGNS]
            texts[page.page_id] = ((title or "").strip()[:_MAX_TITLE], text)
            order.progress.done += 1
            await self._store(order)

    # 4. Page by page

    async def _ask_pages(self, order: _Order) -> None:
        progress = order.progress
        await self._in_thread(self._look_up_members, order)
        # The small groups first: so the cap leaves fewer of them half done.
        ids = [one for some in sorted(order.members.values(), key=len) for one in some]
        waiting = [one for one in ids if one not in progress.pages]
        if not waiting:
            return
        size = question.PAGES_PER_CALL
        if progress.kind == "misfits":
            size = question.MISFITS_PER_CALL
        await self._begin_step(order, "pages", len(ids), len(ids) - len(waiting))
        batches = deque(waiting[start : start + size] for start in range(0, len(waiting), size))
        # The first one alone: it brings the rules into the cache of the endpoint.
        await self._put_pages(order, batches.popleft())
        for at_once in (AT_ONCE, 1):
            # Several at once reserve more of the cap than they use, so the last ones go alone.
            if not await self._work_off(order, batches, at_once):
                return
        raise AskError("cap")

    async def _work_off(self, order: _Order, batches: deque[list[int]], at_once: int) -> bool:
        """Ask about the batches. True: the cap does not allow the ones that are left."""
        errors: list[Exception] = []

        async def work() -> None:
            while batches and not errors:
                batch = batches.popleft()
                try:
                    await self._put_pages(order, batch)
                except Exception as error:  # the others finish what they have begun: it is paid
                    batches.append([one for one in batch if one not in order.progress.pages])
                    errors.append(error)

        async with asyncio.TaskGroup() as group:
            for _ in range(min(at_once, len(batches))):
                group.create_task(work())
        for error in errors:
            if not isinstance(error, AskError) or error.reason != "cap":
                raise error
        return bool(errors)

    async def _put_pages(self, order: _Order, ids: Sequence[int]) -> None:
        progress = order.progress
        found = await self._in_thread(self._as_samples, ids, EXCERPT)
        pages = [found[one] for one in ids if one in found]
        kind: Literal["pages", "misfits"] = "misfits" if progress.kind == "misfits" else "pages"
        parse = question.read_misfits if kind == "misfits" else question.read_pages

        def ask(some: Sequence[Sample]) -> Question:
            if kind == "pages":
                return question.pages(progress.wish, some, progress.language)
            return question.misfits(
                progress.wish, some, progress.language, chosen_for=progress.chosen_for
            )

        async def keep(asked: Sequence[Sample], said: list[question.SaidOfPage] | None) -> None:
            progress.keep_pages([one.page_id for one in asked], said)
            progress.done += len(asked)
            await self._store(order)

        if pages:
            await self._put(
                order, pages, ask, lambda text, some: parse(text, len(some)), keep, kind
            )

    # A question

    async def _put[T, A](
        self,
        order: _Order,
        items: Sequence[T],
        ask: Callable[[Sequence[T]], Question],
        parse: Callable[[str, Sequence[T]], A | None],
        keep: Callable[[Sequence[T], A | None], Awaitable[None]],
        about: Literal["groups", "pages", "misfits"],
        halvings: int = _HALVINGS,
    ) -> None:
        """Ask about the items, once more if the answer cannot be read, and in halves if they are
        too many for the model. ``keep`` gets None for those without a usable answer."""
        messages, schema = ask(items)
        chat_cap = await self._in_thread(self._chat_cap, order)

        async def answer(messages: Sequence[ChatMessage]) -> str:
            try:
                done = await self._caller.ask(
                    messages,
                    schema,
                    purpose="selection",
                    max_tokens=_ANSWER_TOKENS[about],
                    chat_id=order.chat_id,
                    judgement_id=order.id,
                    source_id=order.source_id,
                    cap=CAP,
                    chat_cap=chat_cap,
                )
            except AskError as error:
                if error.reason == "cap":
                    order.progress.at_chat_cap = error.is_of_chat
                raise
            order.refusals = 0
            return done.text

        said: A | None = None
        try:
            text = await answer(messages)
            said = parse(text, items)
            if said is None:
                repair = question.repair(text[:_LONGEST_ANSWER], about=about)
                said = parse(await answer([*messages, *repair]), items)
        except AskError as error:
            if error.reason not in ("too_large", "cut_off", "refused"):
                raise
            order.refusals += error.reason == "refused"
            if len(items) > 1 and halvings and order.refusals < _REFUSALS:
                half = len(items) // 2
                for some in (items[:half], items[half:]):
                    await self._put(order, some, ask, parse, keep, about, halvings - 1)
                return
        await keep(items, said)

    def _chat_cap(self, order: _Order) -> Cap | None:
        """That of its chat, as the user has raised it by now."""
        if order.chat_id is None:
            return None
        with self._database.read() as session:
            chat = session.get(Chat, order.chat_id)
            return None if chat is None else cap_of(chat.cap)

    # What is written down

    def _row(self, session: Session, order: _Order) -> Judgement:
        row = session.get(Judgement, order.id)
        if row is None or row.state not in _OPEN:
            raise _OverError
        return row

    async def _begin_step(self, order: _Order, step: Step, total: int, done: int = 0) -> None:
        order.progress.step, order.progress.done, order.progress.total = step, done, total
        await self._store(order)

    async def _store(self, order: _Order) -> None:
        # The present state, as other calls of this judgement may change it next.
        progress = order.progress.as_json()

        def store() -> None:
            with self._database.write() as session:
                row = self._row(session, order)
                row.state, row.progress = "judging", progress

        await self._in_thread(store)

    def _finish(self, order: _Order, lines: Sequence[Line]) -> None:
        progress = order.progress
        progress.step, progress.texts = "done", {}
        stored = progress.as_json()
        wish = progress.wish if progress.kind == "misfits" else order.wish
        payload = Selection(
            wish=wish,
            among="open" if progress.kind == "hits" else order.among,
            lines=tuple(lines),
            judged_at=progress.judged_at,
        )
        left_out, now = _left_out(progress), self._now()
        # A button has begun it, so nothing in the chat waits for the card.
        chat_id = order.chat_id if progress.goes_on else None
        # Nothing was asked: a new card would say what the one before says.
        is_open = progress.is_limited or progress.has_untried
        is_same = is_open and not self._caller.used(judgement_id=order.id).calls
        with self._database.write() as session:
            row = self._row(session, order)
            if order.automatic:
                self._decide(session, order)
            elif chat_id is not None and is_same:
                name_stop(session, chat_id, left_out, now)
            elif lines:
                proposal_id = self._proposals.add(
                    session,
                    "selection",
                    payload,
                    source_id=order.source_id,
                    by=order.by,
                    mark=progress.mark,
                    chat_id=order.chat_id,
                    judgement_id=order.id,
                )
                if chat_id is not None:
                    name_card(session, chat_id, proposal_id, left_out, now)
            row.state, row.progress, row.finished_at = "done", stored, now
        _log.info(
            "judgement_over",
            **{"judgement_id": order.id, "source_id": order.source_id, "state": "done"},
            **{"groups": len(progress.groups), "lines": len(lines)},
            limited=progress.is_limited,
        )

    def _fail(self, order: _Order, reason: JudgementReason) -> None:
        with self._database.write() as session:
            row = session.get(Judgement, order.id)
            if row is None or row.state not in _OPEN:
                return
            if order.automatic:
                self._decide(session, order)  # what is paid is not lost
            row.state, row.reason, row.finished_at = "failed", reason, self._now()
        _log.warning("judgement_over", judgement_id=order.id, state="failed", reason=reason)

    def _decide(self, session: Session, order: _Order) -> None:
        """Nothing is rejected: what does not fit, or may not, waits for a user. If the source has
        another wish by now, this may fit it, and the next search asks again."""
        progress = order.progress
        source = session.get(Source, order.source_id)
        is_same = source is not None and _wish_of(source) == progress.wish
        take = [one for one, (verdict, _) in progress.pages.items() if verdict == "take"]
        doubts = {
            one: progress.why(one)
            for one, (verdict, _) in progress.pages.items()
            if is_same and verdict in ("leave", "unsure")
        }
        decide_hits(session, order.source_id, take, doubts, self._now())


_LAST_SEARCH: Final = (
    select(func.max(Discovery.id))
    .where(Discovery.source_id == Source.id)
    .correlate(Source)
    .scalar_subquery()
)
# Search orders that take what fits, whose last search has come to its end and is newer than the
# last judgement, and who has begun the search.
_WITH_NEW_HITS: Final = (
    select(Source.id, func.coalesce(Discovery.created_by, Source.created_by))
    .join(Discovery, Discovery.id == _LAST_SEARCH)
    .where(
        *(Source.kind == "search", Source.search["take"].as_string() == "fitting"),
        *(Source.removing_at.is_(None), Discovery.state == "finished"),
        # An update has the hits of its own search judged, unless it was cancelled before.
        ~exists().where(
            Update.source_id == Source.id,
            or_(Update.finished_at.is_(None), Update.discovery_id == Discovery.id),
        ),
        ~exists().where(
            Judgement.source_id == Source.id,
            or_(
                Judgement.state.in_(_OPEN),
                Judgement.automatic & (Judgement.created_at >= Discovery.finished_at),
            ),
        ),
        exists().where(
            *(Page.source_id == Source.id, Page.gone_at.is_(None), Page.decision == "open"),
            *(Page.decided_by.is_(None), Page.doubt.is_(None)),
        ),
    )
)


def _left_out(progress: Progress) -> LeftOut | None:
    """Why something has no verdict."""
    if progress.is_limited:
        return "chat_cap" if progress.at_chat_cap else "cap"
    if progress.has_untried:
        return "untried"
    return "no_answer" if progress.has_gaps else None


def _titles(some: Sequence[Sample]) -> list[str]:
    return [one.title[:_MAX_TITLE] for one in some[:_TITLES]]


def _takes_fitting(source: Source) -> bool:
    return source.kind == "search" and SearchOrder.of(source.search or {}).take == "fitting"


def _wish_of(source: Source) -> str:
    """Of a search order without one it is what it looks for."""
    if source.wish or source.kind != "search":
        return source.wish or ""
    return " / ".join(SearchOrder.of(source.search or {}).terms)


def _kind_of(source: Source, among: Among) -> Kind:
    if among == "selected":
        return "misfits"
    return "hits" if source.kind == "search" else "groups"


def _taking_part(kind: Kind, among: Among) -> Among:
    return "open" if kind == "hits" else among


def _rules(session: Session, source_id: int) -> dict[Key, bool | None]:
    rule = SelectionRule
    query = select(rule.node, rule.origin, rule.take).where(rule.source_id == source_id)
    return {(node, origin): take for node, origin, take in session.execute(query)}


def _some(pages: Sequence[Sample], most: int) -> list[Sample]:
    """Evenly spread."""
    if len(pages) <= most:
        return list(pages)
    return [pages[n * (len(pages) - 1) // (most - 1)] for n in range(most)]

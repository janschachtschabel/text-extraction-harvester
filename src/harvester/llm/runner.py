"""Asks the language models about the records of the active jobs.

    runner = LlmRunner(database, profiles, metadata_runner)
    runner.start()          # in the event loop of the server
    runner.wake()           # from any thread, after a job has changed
    await runner.stop()     # breaks off the open calls; their records wait for the next start

One task looks after all jobs: it plans the next calls of each in portions, and begins them as
fast as the profile allows, the jobs in turn. Each call is a task that touches no database. When
it is over, its answer goes to a second task, which checks and stores all that have come in one
transaction. Both do that work in one thread of their own, so a call never waits for a lock.

Nothing about a call is stored before it is over, so there is nothing to clean up after a crash:
only the calls that were open are made again. What was paid is booked in any case; an answer
counts only for the text that the model has read.

**Trouble.** A request that is too large fails its record alone. After another refusal the record
stands behind the others: when the endpoint takes them, it was the fault of this one, and after
three different ones in a row the job pauses. It also pauses after many answers in a row that
nobody can use, since these are paid. Nothing that one record, source or endpoint brings is tried
without an end, or stops the jobs of the others.
"""

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Final, cast

import structlog
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from harvester import disk
from harvester.db import Database, utcnow
from harvester.llm.answer import Fit, read, repair_message
from harvester.llm.client import Completion, LlmClient, Profile, Usage, cost, paid_for
from harvester.llm.errors import LlmError, LlmInputError, PauseReason, ProfileNotFoundError
from harvester.llm.jobs import Only, close, drop_unfilled
from harvester.llm.metrics import count_call
from harvester.llm.models import LlmAnswer, LlmJob, LlmProfile, LlmTask
from harvester.llm.plan import Ask, Planner, Reading, Settled, read_records
from harvester.llm.profiles import ProfileService
from harvester.metadata.models import RecordMetadata, mark_due
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import Recipe
from harvester.queue.models import Run
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.records.models import Record
from harvester.secrets import SecretUnreadableError
from harvester.sources.models import Source
from harvester.sources.service import note_fit

ATTEMPTS: Final = 3  # after errors of the endpoint
REFUSALS: Final = 3  # of different records in a row, until the job pauses
USELESS: Final = 20  # answers in a row
LIMITED_ATTEMPTS: Final = 6  # after a 429, which may also say that this one request is too large
_WAITS: Final = (10, 60)  # seconds after the first and the second attempt
_FIRST_REST: Final = 5  # seconds after a 429 without a time; it doubles
_LONGEST_REST: Final = 300
_GOOD_ONES: Final = 20  # calls in a row until one more goes out at once
_LET_OTHERS_GO: Final = timedelta(seconds=10)  # before the same record is tried again
_LOOK_EVERY: Final = timedelta(seconds=1)  # runs make jobs without a word to this service
_TRY_AGAIN: Final = timedelta(seconds=5)  # after an error, such as a locked database
_CACHED_FOR: Final = timedelta(minutes=5)  # that an endpoint knows a question again
_FRESH: Final = timedelta(seconds=10)  # after that a call is planned again before it begins
_PORTION: Final = 250  # records at once, where they need no call
_KEPT_REPAIRS: Final = 1000
_GATHER_SECONDS: Final = 0.05  # between two transactions, so that each stores several answers
_STOP_SECONDS: Final = 3.0  # for what is being stored
_ANSWER_TOKENS: Final = 4000  # some six times what the largest set needs
_THINKING_TOKENS: Final = 16_000  # with what the model thinks, which counts as well

_log = structlog.get_logger(__name__)


_USELESS: Final = ("cut_off", "no_json", "refused")  # answers that are paid for nothing
_REFUSED: Final = ("bad_request", "too_large")


# What is known while it runs


class Lane:
    """The pace of a profile, over all its jobs."""

    def __init__(self, most: int) -> None:
        self.most = most  # calls at once, as the profile says
        self.limit = most  # and for now
        self.open = 0
        self.rests_until: datetime | None = None
        self.next_at: datetime | None = None  # with a number of requests per minute
        self.generation = 0  # grows with each slowing down, which only newer calls repeat
        self.last_good: datetime | None = None
        self.turn: deque[int] = deque()  # the jobs, the next one first
        self._step = 0
        self._good = 0

    def set_most(self, most: int) -> None:
        if most != self.most:
            self.most = self.limit = most

    def went_well(self, generation: int, now: datetime) -> None:
        self.last_good = now
        if generation != self.generation:
            return
        self._step = 0
        self._good += 1
        if self._good >= _GOOD_ONES:
            self._good, self.limit = 0, min(self.limit + 1, self.most)

    def slow_down(self, generation: int, retry_after: float | None, now: datetime) -> None:
        """After a 429. The others that were in the air tell nothing new, but a longer wait."""
        wait = retry_after or 0.0
        if generation == self.generation:
            if retry_after is None:
                wait = min(_FIRST_REST * 2.0**self._step, _LONGEST_REST)
            self._step += 1
            self._good = 0
            self.limit = max(self.limit // 2, 1)
            self.generation += 1
        until = now + timedelta(seconds=wait)
        self.rests_until = max(self.rests_until or until, until)

    def free_at(self, now: datetime) -> datetime | None:
        """When the next call may begin; None: when another one is over."""
        if self.open >= self.limit:
            return None
        return max(now, self.rests_until or now, self.next_at or now)

    def began(self, now: datetime, per_minute: int | None) -> None:
        self.open += 1
        self.next_at = None if per_minute is None else now + timedelta(seconds=60 / per_minute)


@dataclass
class _Line:
    """A client, and the calls that still use it. A changed profile gets another one."""

    profile: Profile
    client: LlmClient
    open: int = 0
    is_old: bool = False


@dataclass
class _Topic:
    """What has become of a question at an endpoint. Its first call goes alone, so that the
    others find its constant part in the cache."""

    open: int = 0
    good_at: datetime | None = None


@dataclass(frozen=True)
class _Call:
    """A planned call."""

    job_id: int
    record_id: int
    content_hash: str
    recipe: Recipe
    ask: Ask
    planned_at: datetime
    attempts: int
    limited: int
    was_refused: bool = False  # before, by the endpoint
    # What the model has answered to it, if nobody could read that.
    repairs: tuple[str, tuple[str, ...]] | None = None
    wish: str | None = None  # it also asks whether the page fits this

    @property
    def messages(self) -> list[dict[str, Any]]:
        if self.repairs is None:
            return self.ask.messages
        text, problems = self.repairs
        said = {"role": "assistant", "content": text}
        return [*self.ask.messages, said, repair_message(list(problems))]


@dataclass
class _Job:
    """An active job; it stays here until its last answer is stored."""

    id: int
    source_id: int
    profile_id: int
    only: Only
    cap: Decimal | None
    cost: Decimal | None  # with what is not stored yet
    calls: int
    is_active: bool = True
    ready: deque[_Call] = field(default_factory=deque)
    reserved: dict[int, Decimal] = field(default_factory=dict)  # by the record of an open call
    unsettled: int = 0  # calls that are over, but not stored
    looks_at: datetime | None = None  # nothing was left to plan; try again then
    portion: int = 0  # records to look at with the next plan, if that is more than there is room
    has_good: bool = False  # the endpoint has taken a request of this job
    refused: set[int] = field(default_factory=set)  # records in a row that it did not take
    useless: int = 0  # answers in a row
    is_proven: bool = False  # the last answer was of use
    is_stuck: bool = False  # it has a record about which nothing can be stored

    def expects(self, call: _Call, profile: Profile) -> Decimal:
        """What the call will cost."""
        if self.cost and self.calls:
            return self.cost / self.calls
        return cost(call.ask.expected, profile) or Decimal(0)

    def may_be_useless(self, at_once: int) -> bool:
        """Whether so many answers may be of no use that another call has to wait for them."""
        coming = len(self.reserved) + self.unsettled
        return not self.is_proven and self.useless + coming >= USELESS + at_once

    def would_pass_the_cap(self, expected: Decimal) -> bool:
        """With one more call. Without prices nobody can tell, and the cap counts nothing."""
        if self.cap is None or self.cost is None:
            return False
        return self.cost + sum(self.reserved.values()) + expected > self.cap


@dataclass(frozen=True)
class _Result:
    """What has come of a call, or, without one, why a job has to pause."""

    job_id: int
    call: _Call | None = None
    usage: Usage | None = None  # if it was paid
    cost: Decimal | None = None
    completion: Completion | None = None
    profile_id: int | None = None
    fails: str | None = None  # the record gets no more calls
    again_at: datetime | None = None
    attempts: int = 0
    limited: int = 0
    pause: PauseReason | None = None
    is_refused: bool = False  # the record goes behind the others, if there are any
    # With ``pause``: only if other records wait, too, since then it is not the fault of this one.
    unless_alone: bool = False
    cap: Decimal | None = None  # with the pause for it: the one that was reached


@dataclass(frozen=True)
class _Checked:
    """A result whose answer has been read; that takes a while and needs no transaction."""

    result: _Result
    fields: dict[str, dict[str, Any]] | None = None
    fails: str | None = None
    repairs: tuple[str, tuple[str, ...]] | None = None
    fit: Fit | None = None


@dataclass(frozen=True)
class _Seen:
    """The jobs to work on, and the profiles that they use."""

    jobs: list[LlmJob]
    profiles: dict[int, Profile]


class LlmRunner:
    def __init__(
        self,
        database: Database,
        profiles: ProfileService,
        metadata_runner: MetadataRunner,
        *,
        now: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        client_factory: Callable[[Profile], LlmClient] = LlmClient,
        has_room: disk.HasRoom = lambda: True,
    ) -> None:
        self._database = database
        self._has_room = has_room
        self._profiles = profiles
        self._computing = metadata_runner
        self._now = now
        self._client_factory = client_factory
        self._alarm = Alarm(now, sleep)
        self._sleep = sleep
        self._planner = Planner()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._settler: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._calls: set[asyncio.Task[None]] = set()
        self._goodbyes: set[asyncio.Task[None]] = set()  # clients that are being closed
        self._jobs: dict[int, _Job] = {}
        self._lanes: dict[int, Lane] = {}  # by profile, as the next one
        self._lines: dict[int, _Line] = {}
        self._topics: dict[tuple[int, str], _Topic] = {}
        self._busy: set[int] = set()  # records with a call that is planned, open or not stored
        self._trouble: dict[int, datetime] = {}  # records, and when their first attempt failed
        # Records with an answer that nobody could read, by the hash of the request: it is paid, so
        # after a pause only the repair is asked for.
        self._repairs: dict[int, tuple[str, tuple[str, tuple[str, ...]]]] = {}
        self._stuck: set[int] = set()  # records about which nothing can be stored
        self._unsettled: list[_Result] = []
        self._settling: list[_Result] = []
        self._come = asyncio.Event()  # something is unsettled
        self._all_stored = asyncio.Event()
        self._all_stored.set()
        self._looked_at: datetime | None = None
        self._is_asked = False  # to look at the jobs at once
        self._can_store = True
        self._has_space = True  # on the disk
        self._went_well = False

    # For the server

    @property
    def healthy(self) -> bool:
        """Whether it runs and its last round went well."""
        runs = self._main is not None and not self._main.done()
        return runs and self._went_well and self._can_store

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the language models have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm")
        self._main = asyncio.create_task(self._supervise(self._now()), name="llm")
        self._settler = asyncio.create_task(self._store_all(), name="llm-answers")

    async def stop(self) -> None:
        """Break off the open calls and store the answers that have come. At most some 4 s."""
        main, self._main = self._main, None
        if main is None or self._settler is None or self._executor is None:
            return
        tasks = [main, *self._calls]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # What has been paid is stored, unless the database is held up.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_STOP_SECONDS):
                await self._all_stored.wait()
        if self._unsettled or self._settling:
            lost = len(self._unsettled) + len(self._settling)
            _log.warning("llm_answers_not_stored", answers=lost)
        self._settler.cancel()
        await asyncio.wait([self._settler])
        self._executor.shutdown(wait=False, cancel_futures=True)
        for line in self._lines.values():
            self._close(line)
        if self._goodbyes:
            _, open_ = await asyncio.wait(self._goodbyes, timeout=1)
            for task in open_:
                task.cancel()

    def wake(self) -> None:
        """Look at the jobs now and not only in a second. From any thread."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._look_soon)

    def _look_soon(self) -> None:
        self._is_asked = True
        self._alarm.ring()

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, partial(function, *args, **kwargs)
        )

    # The rounds

    async def _supervise(self, began: datetime) -> None:
        is_tidy = False
        while True:
            try:
                if not is_tidy:
                    await self._in_thread(drop_unfilled, self._database, began)
                    is_tidy = True
                until = await self._round()
                self._went_well = True
            except Exception:  # such as a lock of the database
                _log.exception("llm_failed", again_in_seconds=_TRY_AGAIN.total_seconds())
                self._went_well = False
                until = self._now() + _TRY_AGAIN
            await self._alarm.wait_until(until)

    async def _round(self) -> datetime:
        """Look, plan and begin; returns when the next round is needed without an event."""
        now = self._now()
        if self._is_asked or self._looked_at is None or now >= self._looked_at + _LOOK_EVERY:
            self._is_asked, self._looked_at = False, now
            self._take_over(await self._in_thread(self._look))
        await self._look_at_the_disk()
        goes_on = False
        for job in list(self._jobs.values()):
            if self._can_store and self._has_space and (room := self._room(job)):
                goes_on |= await self._plan_more(job, room)
        self._begin_some()
        now = self._now()
        if goes_on:
            return now
        moments = [self._looked_at + _LOOK_EVERY]
        for lane in self._lanes.values():
            free_at = lane.free_at(now)
            if free_at is not None and free_at > now:
                moments.append(free_at)
        return min(moments)

    async def _look_at_the_disk(self) -> None:
        """Without room for the answers nothing is asked, for they are paid."""
        before, self._has_space = self._has_space, await self._in_thread(self._has_room)
        if before and not self._has_space:
            _log.warning("llm_disk_full")

    def _room(self, job: _Job) -> int:
        """For how many more calls of the job a plan is needed now."""
        lane, now = self._lanes[job.profile_id], self._now()
        if not job.is_active or len(job.ready) >= 2 * lane.limit:
            return 0
        if job.looks_at is not None and now < job.looks_at:
            return 0
        if lane.rests_until is not None and lane.rests_until > now + _LOOK_EVERY:
            return 0  # until then the records may change
        return 4 * lane.limit - len(job.ready)

    # Looking at the jobs

    def _look(self) -> _Seen:
        """The active jobs with something to do. Those that are done are closed, and those whose
        profile cannot be used are paused."""
        over: list[int] = []
        paused: dict[int, PauseReason] = {}
        jobs: list[LlmJob] = []
        profiles: dict[int, Profile | PauseReason] = {}
        with self._database.read() as session:
            query = select(LlmJob, Source.llm_enabled).join(Source, Source.id == LlmJob.source_id)
            query = query.where(LlmJob.state == "active", Source.removing_at.is_(None))
            for job, is_on in session.execute(query.order_by(LlmJob.id)).all():
                if not session.scalar(select(_waits_in(job.id))):
                    if not _run_goes_on(session, job):
                        over.append(job.id)
                    continue
                if not is_on:
                    paused[job.id] = "source_off"
                    continue
                key = job.profile_id
                if key is None:
                    paused[job.id] = "no_profile"
                    continue
                if key not in profiles:
                    profiles[key] = self._profile(session, key)
                found = profiles[key]
                if isinstance(found, Profile):
                    jobs.append(job)
                else:
                    paused[job.id] = found
        if over or paused:
            with self._database.write() as session:
                for job_id in over:
                    row = session.get(LlmJob, job_id)
                    # A run may have added a record meanwhile.
                    if (
                        row is not None
                        and row.state == "active"
                        and not session.scalar(select(_waits_in(job_id)))
                    ):
                        close(session, row, "done", self._now())
                for job_id, reason in paused.items():
                    _pause(session, job_id, reason)
        usable = {key: one for key, one in profiles.items() if isinstance(one, Profile)}
        return _Seen(jobs, usable)

    def _profile(self, session: Session, profile_id: int) -> Profile | PauseReason:
        row = session.get(LlmProfile, profile_id)
        if row is None:
            return "no_profile"
        if not row.enabled:
            return "profile_off"
        try:
            return self._profiles.get(profile_id)
        except LlmInputError:
            return "no_key"
        except SecretUnreadableError:
            return "key_unreadable"
        except ProfileNotFoundError:  # it has just been removed
            return "no_profile"
        except OperationalError:
            raise
        except Exception:
            _log.exception("llm_profile_failed", profile_id=profile_id)
            return "internal_error"

    def _take_over(self, seen: _Seen) -> None:
        """Bring what is known here in line with the database."""
        for key, profile in seen.profiles.items():
            lane = self._lanes.setdefault(key, Lane(profile.calls_at_once))
            lane.set_most(profile.calls_at_once)
            line = self._lines.get(key)
            if line is not None and line.profile != profile:
                line.is_old = True
                if line.open == 0:
                    self._close(line)
                line = None
                for job in self._jobs.values():
                    if job.profile_id == key:
                        self._drop(job)  # the calls are planned for the old one
                self._topics = {one: is_ for one, is_ in self._topics.items() if one[0] != key}
            if line is None:
                try:
                    self._lines[key] = _Line(profile, self._client_factory(profile))
                except Exception:  # its jobs pause, see `_plan_more`
                    _log.exception("llm_client_failed", profile_id=key)
                    self._lines.pop(key, None)
        active = set()
        for row in seen.jobs:
            assert row.profile_id is not None  # noqa: S101 - `_look` has paused the others
            active.add(row.id)
            if row.id not in self._jobs:
                values = (row.profile_id, cast(Only, row.only), row.cap, row.cost, row.calls)
                self._jobs[row.id] = _Job(row.id, row.source_id, *values, has_good=row.done > 0)
            job = self._jobs[row.id]
            if not job.is_active and not job.unsettled and not job.reserved:
                job.cost, job.calls = row.cost, row.calls  # as it has them after a pause
            if job.profile_id != row.profile_id:  # only before its first call
                self._drop(job)
                job.profile_id, job.cost = row.profile_id, row.cost
            job.cap = row.cap
            job.is_active = not any(
                one.job_id == job.id and one.pause and not one.unless_alone
                for one in (*self._unsettled, *self._settling)
            )
            job.looks_at = None
            turn = self._lanes[job.profile_id].turn
            if job.id not in turn:
                turn.append(job.id)
        for job in list(self._jobs.values()):
            if job.id not in active:
                job.is_active = False
                self._drop(job)
                if not job.reserved and not job.unsettled:
                    del self._jobs[job.id]
        for key, lane in self._lanes.items():
            here = {job.id for job in self._jobs.values() if job.profile_id == key}
            for job_id in set(lane.turn) - here:
                lane.turn.remove(job_id)
        if not self._jobs:
            self._trouble.clear()

    def _drop(self, job: _Job) -> None:
        """Forget the planned calls."""
        self._busy -= {one.record_id for one in job.ready}
        job.ready.clear()

    def _close(self, line: _Line) -> None:
        task = asyncio.create_task(line.client.aclose())
        self._goodbyes.add(task)
        task.add_done_callback(self._goodbyes.discard)

    # Planning

    async def _plan_more(self, job: _Job, room: int) -> bool:
        """Whether to go on at once, since records were done without a call."""
        if (line := self._lines.get(job.profile_id)) is None:
            self._pause_soon(_Result(job.id, pause="internal_error"))
            return False
        profile = line.profile
        busy = self._busy | self._stuck
        try:
            planned = await self._in_thread(self._plan, job, profile, room, busy)
        except OperationalError:
            raise
        except Exception:  # it must not hold up the others
            _log.exception("llm_plan_failed", job_id=job.id, source_id=job.source_id)
            if self._jobs.get(job.id) is job and job.is_active:
                self._pause_soon(_Result(job.id, pause="internal_error"))
            return False
        calls, settled, is_all = planned
        if is_all:
            job.looks_at = self._now() + _LOOK_EVERY
        is_full = len(calls) >= room
        job.portion = 0 if is_full else min(max(job.portion, room) * 4, _PORTION)
        if self._jobs.get(job.id) is not job or not job.is_active:
            return False
        if job.is_stuck and is_all and not (calls or job.ready or job.reserved or job.unsettled):
            self._pause_soon(_Result(job.id, pause="internal_error"))
            return False
        for call in calls:
            if call.record_id not in self._busy:
                self._busy.add(call.record_id)
                hash_, repairs = self._repairs.get(call.record_id, ("", None))
                if hash_ == call.ask.request_hash:
                    call = replace(call, repairs=repairs)
                job.ready.append(call)
        return settled > 0 and not is_all and not is_full

    def _plan(
        self, job: _Job, profile: Profile, room: int, busy: set[int]
    ) -> tuple[list[_Call], int, bool]:
        """The next calls of a job, how many records were done since they need none, and whether
        nothing else can be planned for now."""
        now = self._now()
        most = max(job.portion, room)
        with self._database.read() as session:
            source = session.get(Source, job.source_id)
            if source is None:
                return [], 0, True
            wish = source.wish if source.check_fit else None
            recipe = self._computing.metadata.recipe(session, source)
            due_ones = (
                select(LlmTask)
                .join(RecordMetadata, RecordMetadata.record_id == LlmTask.record_id)
                .where(LlmTask.job_id == job.id, LlmTask.state == "waiting")
                .where(LlmTask.record_id.not_in(busy))
                .where(or_(LlmTask.next_attempt.is_(None), LlmTask.next_attempt <= now))
                # What the page itself says comes first, and what an answer has changed.
                .where(RecordMetadata.state == "done")
            )
            fresh = due_ones.where(LlmTask.error.is_(None)).order_by(LlmTask.record_id)
            tasks = {one.record_id: one for one in session.scalars(fresh.limit(most))}
            if len(tasks) < most:
                refused = due_ones.where(LlmTask.error.is_not(None))
                refused = refused.order_by(LlmTask.next_attempt, LlmTask.record_id)
                rest = session.scalars(refused.limit(most - len(tasks)))
                tasks |= {one.record_id: one for one in rest}
            created_at = session.scalar(select(LlmJob.created_at).where(LlmJob.id == job.id))
            readings, broken = _read_all(session, recipe, list(tasks))
        readings.sort(key=lambda one: (tasks[one.record_id].error is not None, one.record_id))
        is_all = len(tasks) < most
        calls: list[_Call] = []
        settled: list[tuple[int, str, str | None]] = []
        settled += [(one, "failed", "internal_error") for one in broken]
        renewed: list[tuple[int, str, str]] = []
        due: list[int] = []
        for reading in readings:
            if len(calls) >= room:
                is_all = False
                break
            record_id = reading.record_id
            try:
                step = self._planner.plan(reading, recipe, profile, job.only, wish)
            except Exception:  # it must not hold up the others
                _log.exception("llm_question_failed", record_id=record_id)
                settled.append((record_id, "failed", "internal_error"))
                continue
            if isinstance(step, Settled):
                is_ours = any(created_at is not None and at >= created_at for at in step.answered)
                settled.append((record_id, "done" if is_ours else "skipped", None))
                renewed += [(record_id, stage, reading.content_hash) for stage in step.renewed]
                if step.renewed or reading.fingerprint != recipe.fingerprint:
                    due.append(record_id)
                continue
            task = tasks[record_id]
            calls.append(
                _Call(
                    *(job.id, record_id, reading.content_hash, recipe, step, now),
                    *(task.attempts, task.limited, task.error is not None),
                    wish=wish,
                )
            )
        if settled:
            with self._database.write() as session:
                self._settle_without_call(session, job.id, settled, renewed, due)
            if due:
                self._computing.wake()
        return calls, len(settled), is_all

    def _settle_without_call(
        self,
        session: Session,
        job_id: int,
        settled: list[tuple[int, str, str | None]],
        renewed: list[tuple[int, str, str]],
        due: list[int],
    ) -> None:
        for record_id, stage, content_hash in renewed:
            session.execute(
                update(LlmAnswer)
                .where(LlmAnswer.record_id == record_id, LlmAnswer.stage == stage)
                .where(_still(record_id, content_hash))
                .values(content_hash=content_hash)
            )
        groups: dict[tuple[str, str | None], list[int]] = {}
        for record_id, state, error in settled:
            groups.setdefault((state, error), []).append(record_id)
        for (state, error), record_ids in groups.items():
            _finish(session, job_id, record_ids, state, error)
        if due:
            _mark_due(session, job_id, due)

    # Beginning calls

    def _begin_some(self) -> None:
        """As many as the profiles allow, of their jobs in turn."""
        if self._main is None:  # it stops
            return
        for key, lane in self._lanes.items():
            while self._can_store and self._has_space:
                now = self._now()
                free_at = lane.free_at(now)
                if free_at is None or free_at > now or not self._begin_one(key, lane, now):
                    break

    def _begin_one(self, key: int, lane: Lane, now: datetime) -> bool:
        line = self._lines.get(key)
        if line is None:
            return False
        for job_id in list(lane.turn):
            job = self._jobs[job_id]
            waits = not job.is_active or job.may_be_useless(lane.limit)
            call = None if waits else self._next_call(job, now)
            if call is None:
                continue
            expected = job.expects(call, line.profile)
            if job.would_pass_the_cap(expected):
                # The open ones may cost less than expected.
                if not job.reserved and not job.unsettled:
                    self._pause_soon(_Result(job.id, pause="cap", cap=job.cap))
                continue
            job.ready.remove(call)
            job.reserved[call.record_id] = expected
            lane.turn.remove(job_id)
            lane.turn.append(job_id)
            lane.began(now, line.profile.requests_per_minute)
            topic = self._topic(key, call)
            topic.open += 1
            line.open += 1
            task = asyncio.create_task(
                self._make(job, call, lane, line, topic, lane.generation),
                name=f"llm-{job.id}-{call.record_id}",
            )
            self._calls.add(task)
            task.add_done_callback(self._calls.discard)
            return True
        return False

    def _next_call(self, job: _Job, now: datetime) -> _Call | None:
        """The first one that may begin now."""
        old = [one for one in job.ready if one.planned_at + _FRESH < now and not one.repairs]
        for call in old:
            job.ready.remove(call)
            self._busy.discard(call.record_id)
        return next((one for one in job.ready if self._may_begin(job, one, now)), None)

    def _may_begin(self, job: _Job, call: _Call, now: datetime) -> bool:
        topic = self._topic(job.profile_id, call)
        is_cached = topic.good_at is not None and now < topic.good_at + _CACHED_FOR
        return is_cached or topic.open == 0

    def _topic(self, profile_id: int, call: _Call) -> _Topic:
        return self._topics.setdefault((profile_id, call.ask.known.question_hash), _Topic())

    def _pause_soon(self, result: _Result) -> None:
        job = self._jobs[result.job_id]
        job.is_active = False
        job.unsettled += 1
        self._drop(job)
        self._hand_over(result)

    def _hand_over(self, result: _Result) -> None:
        self._unsettled.append(result)
        self._all_stored.clear()
        self._come.set()

    # One call. After its answer nothing waits any more, so no paid answer is lost by a stop.

    async def _make(
        self, job: _Job, call: _Call, lane: Lane, line: _Line, topic: _Topic, generation: int
    ) -> None:
        profile, began = line.profile, self._now()
        thinks = profile.reasoning_effort not in ("none", "minimal")
        most = _THINKING_TOKENS if thinks else _ANSWER_TOKENS
        completion: Completion | None = None
        error: LlmError | None = None
        is_over = False
        try:
            question = call.ask.known.question
            completion = await line.client.complete(call.messages, question.schema, max_tokens=most)
            is_over = True
        except LlmError as raised:
            error, is_over = raised, True
        except Exception:  # a mistake here must not repeat itself for ever
            _log.exception("llm_call_failed", record_id=call.record_id)
            error, is_over = LlmError("server"), True
        finally:
            lane.open -= 1
            line.open -= 1
            topic.open -= 1
            del job.reserved[call.record_id]
            if line.is_old and line.open == 0:
                self._close(line)
            if not is_over:  # broken off
                self._busy.discard(call.record_id)
        now = self._now()
        done = completion or error
        usage = (
            paid_for(done, call.messages, call.ask.known.question.schema, most) if done else None
        )
        price = None if usage is None else cost(usage, profile)
        if usage is not None:
            job.calls += 1
            if price is not None:
                job.cost = (job.cost or Decimal(0)) + price
        count_call(error.kind if error else "done", usage, price)
        given = _Result(job.id, call, usage, price, completion, profile.id)
        if error is None:
            lane.went_well(generation, now)
            topic.good_at = now
            self._trouble.pop(call.record_id, None)
            job.has_good = True
            job.refused.clear()
        else:
            given = self._after_error(given, job, call, lane, topic, error, generation, began)
            _log.info(
                "llm_call_not_answered",
                **{"job_id": job.id, "record_id": call.record_id, "kind": error.kind},
                status=error.status,
            )
        job.unsettled += 1
        if given.pause and not given.unless_alone:
            job.is_active = False
            self._drop(job)
        self._hand_over(given)
        # At once, with what is planned already.
        self._begin_some()
        self._alarm.ring()

    def _after_error(
        self,
        given: _Result,
        job: _Job,
        call: _Call,
        lane: Lane,
        topic: _Topic,
        error: LlmError,
        generation: int,
        began: datetime,
    ) -> _Result:
        now, kind = self._now(), error.kind
        given = replace(given, attempts=call.attempts, limited=call.limited)
        if kind in ("refused", "cut_off"):  # by an answer
            lane.went_well(generation, now)
            topic.good_at = now
            job.has_good = True
            job.refused.clear()
            return replace(given, fails=kind)
        if kind in ("auth", "quota", "not_found"):
            return replace(given, pause=kind)
        if kind == "bad_request":
            if error.too_large:
                return replace(given, fails="too_large")
            # The first question went well, or the endpoint has taken it for other pages since
            # this one was refused: it is this page.
            if call.ask.stage == "extension" or (call.was_refused and job.has_good):
                return replace(given, fails=kind)
            job.refused.add(call.record_id)
            given = replace(given, is_refused=True, again_at=now + _LET_OTHERS_GO)
            if len(job.refused) < REFUSALS:
                return given
            job.refused.clear()
            return replace(given, pause=kind)
        first = self._trouble.setdefault(call.record_id, began)
        if kind == "rate_limit":
            lane.slow_down(generation, error.retry_after, now)
            limited = call.limited + 1
            wait = (lane.rests_until or now) + _LET_OTHERS_GO
            given = replace(given, limited=limited, again_at=wait)
            is_last = limited >= LIMITED_ATTEMPTS
        else:  # "server", "timeout" or "unreachable"
            attempts = call.attempts + 1
            is_last = attempts >= ATTEMPTS
            seconds = _WAITS[min(attempts, len(_WAITS)) - 1]
            again_at = now + timedelta(seconds=seconds)
            given = replace(given, attempts=attempts, again_at=again_at)
        if not is_last:
            return given
        self._trouble.pop(call.record_id, None)
        if lane.last_good is not None and lane.last_good >= first:
            return replace(given, fails=kind)
        # Nothing at all has come from the endpoint since.
        return replace(given, pause=cast(PauseReason, kind), unless_alone=True)

    # Storing

    async def _store_all(self) -> None:
        while True:
            await self._come.wait()
            self._come.clear()
            self._settling, self._unsettled = self._unsettled, []
            if not self._settling:
                continue
            try:
                checked = await self._stored(self._settling)
            except Exception:  # one of them cannot be stored at all
                _log.exception("llm_answers_not_stored_together", answers=len(self._settling))
                checked = [await self._stored_alone(one) for one in self._settling]
            for one in checked:
                try:
                    self._after_storing(one)
                except Exception:  # without this task nothing would go on
                    _log.exception("llm_answer_failed", job_id=one.result.job_id)
                if one.result.pause is not None:
                    self._is_asked = True
            self._settling = []
            if not self._unsettled:
                self._all_stored.set()
            self._begin_some()
            self._look_when_empty()
            self._alarm.ring()
            await self._sleep(_GATHER_SECONDS)

    async def _stored(self, results: Sequence[_Result]) -> list[_Checked]:
        """Store them; a locked database or a full disk is waited for, since they are paid."""
        while True:
            try:
                checked = await self._in_thread(self._settle, results)
                self._can_store = True
                return checked
            except OperationalError as error:
                # Without the trace: a disk may stay full for days, and the log is on it, too.
                full = disk.is_full_error(error)
                pause = _TRY_AGAIN.total_seconds()
                _log.error(
                    "llm_answers_wait", disk_full=full, again_in_seconds=pause, exc_info=not full
                )
                self._can_store = False
                await self._sleep(_TRY_AGAIN.total_seconds())

    async def _stored_alone(self, result: _Result) -> _Checked:
        """If that does not go, the record fails; if not even that goes, it is not asked about
        again while this process runs."""
        failed = replace(result, completion=None, fails="internal_error", pause=None)
        for one in (result, failed, replace(failed, usage=None)):
            try:
                return (await self._stored([one]))[0]
            except Exception:
                _log.exception("llm_answer_not_stored", job_id=result.job_id)
        if result.call is not None:
            self._stuck.add(result.call.record_id)
        return _Checked(result, fails="internal_error")

    def _look_when_empty(self) -> None:
        """A job that seems to be done is closed now and not only in a second. While it goes on,
        the values are computed every second: after each answer that would only compete for the
        lock of the database."""
        if any(not (one.ready or one.reserved or one.unsettled) for one in self._jobs.values()):
            self._is_asked = True
            self._computing.wake()

    def _after_storing(self, one: _Checked) -> None:
        job = self._jobs[one.result.job_id]
        job.unsettled -= 1
        call = one.result.call
        if call is None:
            return
        if one.repairs is not None or one.fails in _USELESS:
            job.useless, job.is_proven = job.useless + 1, False
        elif one.fields is not None:
            job.useless, job.is_proven = 0, True
        if one.repairs is not None:
            while len(self._repairs) >= _KEPT_REPAIRS:
                del self._repairs[next(iter(self._repairs))]
            self._repairs[call.record_id] = call.ask.request_hash, one.repairs
        elif one.fields is not None or one.fails is not None:
            self._repairs.pop(call.record_id, None)
        job.is_stuck |= call.record_id in self._stuck
        is_too_much = job.useless >= USELESS and job.is_active
        if one.repairs is not None and job.is_active and not is_too_much:
            job.ready.appendleft(replace(call, repairs=one.repairs, planned_at=self._now()))
            return
        self._busy.discard(call.record_id)
        if is_too_much:
            job.useless = 0
            self._pause_soon(_Result(job.id, pause="useless"))
        # It may need the second question, or the first one for a newer text.
        job.looks_at = None

    def _settle(self, results: Sequence[_Result]) -> list[_Checked]:
        checked = [_check(one) for one in results]
        with self._database.write() as session:
            due: dict[int, list[int]] = {}
            for one in checked:
                due.setdefault(one.result.job_id, []).extend(self._store(session, one))
            for job_id, record_ids in due.items():
                if record_ids:
                    _mark_due(session, job_id, record_ids)
        return checked

    def _store(self, session: Session, one: _Checked) -> Iterator[int]:
        """Yields the record if its values have to be computed again."""
        result, call = one.result, one.result.call
        if result.usage is not None:
            _book(session, result.job_id, result.usage, result.cost)
        if call is None:
            # Without a record that waits the job is over.
            if result.pause and session.scalar(select(_waits_in(result.job_id))):
                _pause(session, result.job_id, result.pause, cap=result.cap)
            return
        if one.fields is not None and self._keep(session, one, call):
            yield call.record_id
            if not _may_ask_more(call):
                _finish(session, call.job_id, [call.record_id], "done", None)
            return
        if one.fails is not None:
            # The answer to the first question is there all the same.
            is_second = call.ask.stage == "extension" and one.fails in (*_USELESS, *_REFUSED)
            state = "done" if is_second else "failed"
            _finish(session, call.job_id, [call.record_id], state, one.fails)
            return
        if result.is_refused and result.pause is None:
            others = _waits_in(call.job_id, but=call.record_id).where(LlmTask.error.is_(None))
            if not session.scalar(select(others)):
                job = session.get(LlmJob, call.job_id)
                if job is not None and job.done:
                    _finish(session, call.job_id, [call.record_id], "failed", "bad_request")
                    return
                _pause(session, call.job_id, "bad_request")  # all of them were refused
        if result.pause is not None:
            others = _waits_in(call.job_id, but=call.record_id)
            if result.unless_alone and not session.scalar(select(others)):
                _finish(session, call.job_id, [call.record_id], "failed", result.pause)
                return
            _pause(session, call.job_id, result.pause)
        session.execute(
            update(LlmTask)
            .where(LlmTask.job_id == call.job_id, LlmTask.record_id == call.record_id)
            .where(LlmTask.state == "waiting")
            .values(
                attempts=result.attempts,
                limited=result.limited,
                next_attempt=result.again_at,
                error="bad_request" if result.is_refused else None,
            )
        )

    def _keep(self, session: Session, one: _Checked, call: _Call) -> bool:
        """Store an answer, unless the record is gone or has another text now."""
        result = one.result
        completion, usage = result.completion, result.usage
        if completion is None or usage is None:
            return False
        if not session.scalar(select(_still(call.record_id, call.content_hash))):
            return False
        has_profile = session.get(LlmProfile, result.profile_id) is not None
        values: dict[str, Any] = {
            "request_hash": call.ask.request_hash,
            "question_hash": call.ask.known.question_hash,
            "content_hash": call.content_hash,
            "answer": one.fields,
            "model": completion.model,
            "profile_id": result.profile_id if has_profile else None,
            "set_id": call.recipe.set_id,
            "set_version": call.recipe.set_version,
            "tokens_input": usage.input,
            "tokens_cached": usage.cached,
            "tokens_output": usage.output,
            "cost": result.cost,
            "at": self._now(),
        }
        new = insert(LlmAnswer).values(record_id=call.record_id, stage=call.ask.stage, **values)
        values["first_at"] = func.coalesce(LlmAnswer.first_at, LlmAnswer.at)
        session.execute(
            new.on_conflict_do_update(index_elements=["record_id", "stage"], set_=values)
        )
        if one.fit is not None and one.fit.fits is not None:
            self._note_fit(session, call, one.fit)
        return True

    def _note_fit(self, session: Session, call: _Call, fit: Fit) -> None:
        """Unless the user wants other pages by now, or no such look any more."""
        page_id, source_id = session.execute(
            select(Record.page_id, Record.source_id).where(Record.id == call.record_id)
        ).one()
        source = session.get(Source, source_id)
        if source is not None and source.check_fit and source.wish == call.wish:
            note_fit(session, source_id, {page_id: None if fit.fits else fit.reason}, self._now())


def _check(result: _Result) -> _Checked:
    """Read an answer, if there is one."""
    call, completion = result.call, result.completion
    if call is None or completion is None:
        return _Checked(result, fails=result.fails)
    try:
        answer = read(call.ask.known.question, completion.text, call.ask.page)
    except Exception:
        _log.exception("llm_answer_failed", record_id=call.record_id)
        return _Checked(result, fails="internal_error")
    if answer.problems:
        _log.info("llm_answer_unreadable", record_id=call.record_id, again=call.repairs is None)
        if call.repairs is not None:
            return _Checked(result, fails="no_json")
        return _Checked(result, repairs=(completion.text, tuple(answer.problems)))
    fields = {key: one | {"model": completion.model} for key, one in answer.fields.items()}
    return _Checked(result, fields, fit=answer.fit)


# Rows


def _read_all(
    session: Session, recipe: Recipe, record_ids: Sequence[int]
) -> tuple[list[Reading], list[int]]:
    """The records, and those of them that cannot be read."""
    try:
        return read_records(session, recipe, record_ids), []
    except OperationalError:
        raise
    except Exception:
        if len(record_ids) == 1:
            _log.exception("llm_record_unreadable", record_id=record_ids[0])
            return [], list(record_ids)
    middle = len(record_ids) // 2
    halves = record_ids[:middle], record_ids[middle:]
    (first, bad), (second, more) = (_read_all(session, recipe, one) for one in halves)
    return first + second, bad + more


def _waits_in(job_id: int, but: int | None = None) -> Any:
    waits = exists().where(LlmTask.job_id == job_id, LlmTask.state == "waiting")
    return waits if but is None else waits.where(LlmTask.record_id != but)


def _still(record_id: int, content_hash: str) -> Any:
    return exists().where(Record.id == record_id, Record.content_hash == content_hash)


def _run_goes_on(session: Session, job: LlmJob) -> bool:
    if job.run_id is None:
        return False
    state = session.scalar(select(Run.state).where(Run.id == job.run_id))
    return state in ("active", "paused")


def _may_ask_more(call: _Call) -> bool:
    """Whether the answer may name a type that has fields of its own."""
    if call.ask.stage == "extension" or call.recipe.extension is not None:
        return False
    return bool(call.recipe.tools.definition.extensions)


def _mark_due(session: Session, job_id: int, record_ids: Sequence[int]) -> None:
    """What the model says about a page that a run has read anew belongs to that reading; an answer
    to a job that a user has begun says nothing about the page."""
    run_id = session.scalar(select(LlmJob.run_id).where(LlmJob.id == job_id))
    mark_due(session, select(Record.id).where(Record.id.in_(record_ids)), run_id=run_id)


def _pause(session: Session, job_id: int, reason: PauseReason, cap: Decimal | None = None) -> None:
    """Unless a user was faster, also with another cap."""
    job = session.get(LlmJob, job_id)
    if job is None or job.state != "active" or (reason == "cap" and job.cap != cap):
        return
    job.state, job.reason = "paused", reason
    session.flush()
    _log.warning("llm_job_paused", job_id=job_id, reason=reason)


def _book(session: Session, job_id: int, usage: Usage, price: Decimal | None) -> None:
    job = session.get(LlmJob, job_id)
    if job is None:  # gone with its source
        return
    job.calls += 1
    job.tokens_input += usage.input
    job.tokens_cached += usage.cached
    job.tokens_output += usage.output
    if price is not None:
        job.cost = (job.cost or Decimal(0)) + price


def _finish(
    session: Session, job_id: int, record_ids: Sequence[int], state: str, error: str | None
) -> None:
    """Those of the records that still wait."""
    ended = session.execute(
        update(LlmTask)
        .where(LlmTask.job_id == job_id, LlmTask.record_id.in_(record_ids))
        .where(LlmTask.state == "waiting")
        .values(state=state, error=error, next_attempt=None)
        .returning(LlmTask.record_id)
    )
    if number := len(ended.all()):
        job = session.get_one(LlmJob, job_id)
        setattr(job, state, getattr(job, state) + number)

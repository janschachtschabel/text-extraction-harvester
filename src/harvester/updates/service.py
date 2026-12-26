"""Updates of the sources, by a button or on a schedule.

    service = UpdateService(database, sources, discoveries, llm_jobs, now, zone)
    service.start()                 # in the event loop, after the discoveries
    service.begin(source_id, by)    # from any thread, as are all methods for the pages
    await service.stop()            # before the discoveries are stopped

An update is a row that is led through its steps: it waits until the source is free, looks for
pages (``finding``; a list has them already), has them read (``reading``) and waits for the
language model, if the source has one (``describing``). A search order may take only the hits that
the language model finds to fit; then ``finding`` ends with a judgement. Each step is a discovery,
a judgement, a run and a job of their own, which survive a restart by themselves. This service only
looks how far they are and begins the next one, in the transaction that also moves the update on.
So a restart finds every update where it was, and no step begins twice.

A source has one update at a time that is not over. A schedule leaves one out while another one
is open, and makes up what a stopped server has missed once.
"""

import asyncio
import contextlib
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Final, Literal, Protocol, cast
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import (
    ColumnElement,
    and_,
    bindparam,
    delete,
    exists,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from harvester import disk
from harvester.accounts.models import User
from harvester.db import Database
from harvester.llm.errors import JobNotFoundError, PauseReason
from harvester.llm.jobs import JobService, gather_paused
from harvester.llm.models import LlmJob
from harvester.queue.models import Run
from harvester.queue.store import RunNotFoundError
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.selection.models import Judgement
from harvester.sources.discovery import DiscoveryService
from harvester.sources.errors import (
    AdminNeededError,
    OneTimeError,
    SourceBusyError,
    SourceNotFoundError,
)
from harvester.sources.models import Discovery, Source
from harvester.sources.service import Purpose, SourceService, is_running
from harvester.updates.cleaning import clean_some
from harvester.updates.models import Change, Update
from harvester.updates.report import Figures, figures
from harvester.updates.schedule import Every, Schedule, next_after

type Trigger = Literal["user", "schedule"]
type UpdateState = Literal[
    "waiting", "finding", "reading", "describing", "done", "failed", "cancelled"
]
# Why an update has not begun: the source is being read, searched or changed, or many others are.
type UpdateWait = Literal["source_busy", "other_updates"]
type AiNote = PauseReason | Literal["stopped"]

OPEN: Final = ("waiting", "finding", "reading", "describing")
PAGE_SIZE: Final = 25
INTERNAL_ERROR: Final = "internal_error"
MADE_UP_WITHIN: Final = timedelta(minutes=10)  # after a start, what was missed until then
_SOON: Final = timedelta(hours=1)  # so near is the next regular time that nothing is made up
AT_ONCE: Final = 50  # scheduled updates that look for pages or read them
_HOLDS: Final = timedelta(hours=1)  # so long one of them counts, or a few could hold up all
_LOOK_EVERY: Final = timedelta(seconds=2)  # while an update is open
_LOOK_AT_LEAST: Final = timedelta(minutes=1)
_TRY_AGAIN: Final = timedelta(seconds=5)  # after an error, such as a locked database
_CRASHES: Final = 3  # of one update, until it fails
_CHUNK: Final = 500  # sources in one transaction
_FIRST_CLEANING: Final = 600.0  # seconds after a start
_CLEAN_EVERY: Final = 86_400.0
_PAUSE: Final = 0.1  # between two portions, so that others can write
_DROPPED: Final = 5000  # changes in one transaction
_AI: Final = "ai:"  # begins the note of an update that is done

_log = structlog.get_logger(__name__)


class UpdateOpenError(Exception):
    """An update of the source is not over; ``update_id`` says which one."""

    def __init__(self, update_id: int) -> None:
        super().__init__("an update of the source is not over")
        self.update_id = update_id


class UpdateNotFoundError(Exception):
    """There is no such update."""

    def __init__(self) -> None:
        super().__init__("no such update")


@dataclass(frozen=True)
class UpdateView:
    id: int
    source_id: int
    source_name: str
    trigger: Trigger
    read_all: bool
    state: UpdateState
    waits: UpdateWait | None  # only while ``state`` is "waiting"
    error_code: str | None  # why it has failed, as of a page or a discovery
    ai_note: AiNote | None  # it is done, but the language model has not finished
    # Not all new hits were judged: why, as of a judgement, or "no_answer" or "cancelled"; those
    # are still open.
    hits_note: str | None
    is_judging: bool  # which of the new hits fit
    figures: Figures  # at the end; before that only what is known already
    discovery_id: int | None
    run_id: int | None
    llm_job_id: int | None
    created_by: int | None  # of a schedule, who has set it
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class ChangeView:
    """An entry in the history of a record; see `Change` for the two sides."""

    id: int
    key: str
    old: Any
    new: Any
    at: datetime
    update_id: int | None
    run_id: int | None


@dataclass(frozen=True)
class ChangePage:
    items: Sequence[ChangeView]
    total: int
    page: int  # from 1
    pages: int  # at least 1


class _OverError(Exception):
    """The update is not where it was: it has been cancelled, or removed with its source."""


class Judges(Protocol):
    """Decides which new hits of a search order fit: `selection.service.SelectionService`."""

    def begin_automatic(self, session: Session, source_id: int, by: int | None) -> int | None: ...
    def cancel(self, judgement_id: int) -> None: ...
    def wake(self) -> None: ...


class UpdateService:
    def __init__(
        self,
        database: Database,
        sources: SourceService,
        discovery: DiscoveryService,
        llm_jobs: JobService,
        now: Clock,
        zone: ZoneInfo,
        *,
        sleep: Sleep = asyncio.sleep,
        keep_tasks: timedelta | None = timedelta(days=90),
        keep_changes: timedelta | None = timedelta(days=365),
        on_run: Callable[[], object] = lambda: None,
        has_room: disk.HasRoom = lambda: True,
    ) -> None:
        """``keep_tasks`` and ``keep_changes``: None is for ever. ``on_run`` has the dispatcher
        look at a new run at once."""
        self._database = database
        self._sources = sources
        self._discovery = discovery
        self._llm_jobs = llm_jobs
        self._now = now
        self._zone = zone
        self._sleep = sleep
        self._keep_tasks = keep_tasks
        self._keep_changes = keep_changes
        self._on_run = on_run
        self._has_room = has_room
        self.judges: Judges | None = None  # without it all new hits wait for a user
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._executor: ThreadPoolExecutor | None = None
        # The sources whose update was missed, and when it is made up. Only here: after another
        # start they are overdue as before.
        self._made_up: dict[int, datetime] = {}
        self._looked_at = now()  # for what is due
        self._crashes: Counter[int] = Counter()

    # For the server

    def start(self) -> None:
        if self._tasks:
            raise RuntimeError("the updates have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="updates")
        self._tasks = [
            asyncio.create_task(self._supervise(), name="updates"),
            asyncio.create_task(self._clean(), name="updates-cleaning"),
        ]

    async def stop(self) -> None:
        """End at once. Open updates go on after the next start."""
        tasks, self._tasks = self._tasks, []
        if not tasks or self._executor is None:
            return
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # A transaction that has begun is finished, and nothing new begins.
        await self._in_thread(lambda: None)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        """Look at once at what there is to do."""
        if self._loop is not None and self._tasks:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    # For the pages; these block

    def begin(self, source_id: int, by: int, *, read_all: bool = False) -> int:
        """Update a source now, or as soon as nothing else is done with it. ``read_all``: also the
        pages that say that they have not changed. `UpdateOpenError` while another one is open,
        `SourceBusyError` while the source is being removed, and `OneTimeError` for an order."""
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            if source.purpose == "once":
                raise OneTimeError
            if source.removing_at is not None:
                raise SourceBusyError
            is_open = select(Update.id).where(Update.source_id == source_id, _IS_OPEN)
            if (known := session.scalar(is_open.limit(1))) is not None:
                raise UpdateOpenError(known)
            row = Update(
                source_id=source_id,
                trigger="user",
                read_all=read_all,
                state="waiting",
                counts={},
                created_by=by,
                created_at=self._now(),
            )
            session.add(row)
        _log.info("update_begun", update_id=row.id, source_id=source_id, trigger="user")
        self.wake()
        return row.id

    def cancel(self, update_id: int) -> None:
        """End an update that is not over, with the step that it is at. What has been read and
        described stays."""
        while True:
            with self._database.read() as session:
                before = self._row(session, update_id)
                if before.state not in OPEN:
                    return
                steps = _steps(before)
            # First the steps: if the process ends here, the update follows them.
            if before.run_id is not None:
                with contextlib.suppress(RunNotFoundError):
                    self._sources.queue.cancel(before.run_id)
                self._on_run()
                with self._database.read() as session:
                    job_id = _job_of(session, before.run_id)
                if job_id is not None:
                    with contextlib.suppress(JobNotFoundError):
                        self._llm_jobs.stop(job_id)
            if before.discovery_id is not None:
                self._discovery.cancel(before.discovery_id)
            if before.judgement_id is not None and self.judges is not None:
                self.judges.cancel(before.judgement_id)
            counts = None
            if before.state in ("finding", "reading"):  # later it has them already
                with contextlib.suppress(_OverError):
                    counts = self._figures(update_id)
            with self._database.write() as session:
                row = self._row(session, update_id)
                # It may have gone on to its next step meanwhile.
                if row.state not in OPEN or _steps(row) == steps:
                    if row.state in OPEN:
                        row.counts = counts or row.counts
                        _end(session, row, "cancelled", None, self._now())
                    break
        self.wake()

    def set_schedule(
        self,
        source_id: int,
        schedule: Every,
        at: str | None,
        day: int | None,
        by: int,
        *,
        month: int | None = None,
        purpose: Purpose | None = None,
    ) -> None:
        """When the source is updated by itself: ``at`` as "HH:MM", ``day`` 0 (Monday) to 6 or 1
        to 31, ``month`` 1 to 12. ``purpose``: "keep" makes a source of an order, "once" an order of
        a source, which has no schedule. `ScheduleInputError`; `AdminNeededError` for a source with
        contract mode, `SourceBusyError` while it is being removed, or updated when it is to become
        an order, and `OneTimeError` for the schedule of an order."""
        wanted = Schedule.checked(schedule, at, day, month)
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            self.change_schedule(session, source, wanted, by, purpose=purpose)
        _log.info(
            "source_schedule_changed",
            **{"source_id": source_id, "schedule": wanted.every, "purpose": purpose},
        )
        self.wake()

    def change_schedule(
        self,
        session: Session,
        source: Source,
        wanted: Schedule,
        by: int,
        *,
        purpose: Purpose | None = None,
    ) -> None:
        """The same in the transaction of the caller, who calls ``wake`` after it."""
        if source.removing_at is not None:
            raise SourceBusyError
        if source.contract:
            user = session.get(User, by)
            if user is None or user.role != "admin":
                raise AdminNeededError
        purpose = purpose or cast(Purpose, source.purpose)
        if purpose == "once" and wanted.every != "never":
            raise OneTimeError
        if purpose != source.purpose:
            is_open = exists().where(Update.source_id == source.id, _IS_OPEN)
            if purpose == "once" and session.scalar(select(is_open)):
                raise SourceBusyError
            source.purpose, source.updated_at = purpose, self._now()
        source.schedule, source.schedule_at = wanted.every, wanted.at
        source.schedule_day, source.schedule_month = wanted.day, wanted.month
        source.next_update_at = next_after(wanted, self._now(), self._zone)
        source.schedule_by = None if wanted.every == "never" else by

    def next_after(self, schedule: Schedule) -> datetime | None:
        """When an update with this schedule would come next, to show it before it is saved."""
        return next_after(schedule, self._now(), self._zone)

    def get(self, update_id: int) -> UpdateView:
        with self._database.read() as session:
            found = session.execute(_VIEW.where(Update.id == update_id)).one_or_none()
            if found is None:
                raise UpdateNotFoundError
            return _view(*found)

    def count(self, source_id: int | None = None) -> int:
        """All updates of a source, or of all."""
        query = select(func.count()).select_from(Update)
        if source_id is not None:
            query = query.where(Update.source_id == source_id)
        with self._database.read() as session:
            return session.scalar(query) or 0

    def newest(self, *, is_open: bool) -> dict[int, UpdateView]:
        """By source: the open update, or the last one that is over."""
        wanted = _IS_OPEN if is_open else ~_IS_OPEN
        ids = select(func.max(Update.id)).where(wanted).group_by(Update.source_id)
        with self._database.read() as session:
            found = session.execute(_VIEW.where(Update.id.in_(ids)))
            return {row[0].source_id: _view(*row) for row in found}

    def history(self, record_id: int, page: int = 1, size: int = PAGE_SIZE) -> ChangePage:
        """What readings have changed about a record, the newest first. A ``page`` beyond the last
        one is the last."""
        with self._database.read() as session:
            count = select(func.count()).select_from(Change).where(Change.record_id == record_id)
            total = session.scalar(count) or 0
            pages = max((total + size - 1) // size, 1)
            page = min(max(page, 1), pages)
            query = (
                select(*(getattr(Change, name) for name in ChangeView.__dataclass_fields__))
                .where(Change.record_id == record_id)
                .order_by(Change.at.desc(), Change.id.desc())
                .limit(size)
                .offset((page - 1) * size)
            )
            items = [ChangeView(*row) for row in session.execute(query)]
        return ChangePage(items, total, page, pages)

    # Moving on

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, partial(function, *args, **kwargs)
        )

    async def _supervise(self) -> None:
        has_looked_back = False
        while True:
            try:
                if not has_looked_back:
                    await self._in_thread(self._look_back)
                    has_looked_back = True
                until = await self._round()
            except Exception:  # such as a lock of the database
                _log.exception("updates_failed", again_in_seconds=_TRY_AGAIN.total_seconds())
                until = self._now() + _TRY_AGAIN
            await self._alarm.wait_until(until)

    async def _round(self) -> datetime:
        """Begin what is due and move on what can; returns when to look again. While the disk is
        full, all of it waits."""
        if not await self._in_thread(self._has_room):
            return self._now() + _TRY_AGAIN
        while await self._in_thread(self._begin_due):
            await self._sleep(_PAUSE)
        for update_id in await self._in_thread(self._ready):
            await self._in_thread(self._step_safely, update_id)
        return await self._in_thread(self._next_look)

    def _look_back(self) -> None:
        """After a start: what was due while the server was off is made up once, spread over some
        minutes. The other times are computed again, since the time zone may be another one."""
        now = self._now()
        missed: list[int] = []
        changes: list[dict[str, Any]] = []
        with self._database.write() as session:
            for source_id, schedule, due in _scheduled(session):
                following = next_after(schedule, now, self._zone)
                is_missed = due is not None and due <= now
                if is_missed and following is not None and following - now > _SOON:
                    missed.append(source_id)
                elif following != due:
                    changes.append({"source": source_id, "due": following})
            if changes:
                session.connection().execute(_SET_NEXT, changes)
        self._made_up = {
            source_id: now + MADE_UP_WITHIN * number / len(missed)
            for number, source_id in enumerate(missed)
        }
        if missed:
            _log.info("updates_missed", sources=len(missed))

    def _begin_due(self) -> bool:
        """Write down some of the updates that are due; whether there may be more."""
        now = self._now()
        is_due = and_(Source.next_update_at <= now, Source.removing_at.is_(None))
        with self._database.read() as session:
            ids = session.scalars(select(Source.id).where(is_due).order_by(Source.id)).all()
        ids = [one for one in ids if self._made_up.get(one, now) <= now]
        self._made_up = {one: moment for one, moment in self._made_up.items() if moment > now}
        self._looked_at = now
        some = ids[:_CHUNK]
        if not some:
            return False
        with self._database.write() as session:
            open_ = select(Update.source_id).where(Update.source_id.in_(some), _IS_OPEN)
            has_open = set(session.scalars(open_))
            rows = session.execute(
                select(Source.id, Source.schedule_by, *_SCHEDULE).where(Source.id.in_(some), is_due)
            ).all()
            new = [
                {"source_id": one.id, "created_by": one.schedule_by}
                for one in rows
                if one.id not in has_open
            ]
            if new:
                known = {"trigger": "schedule", "read_all": False, "state": "waiting"}
                known |= {"counts": {}, "created_at": now}
                session.execute(insert(Update), [known | one for one in new])
            if rows:
                changes = [
                    {
                        "source": one.id,
                        "due": next_after(_schedule(*one[2:]), now, self._zone),
                    }
                    for one in rows
                ]
                session.connection().execute(_SET_NEXT, changes)
        _log.info("updates_due", begun=len(new), left_out=len(rows) - len(new))
        return len(ids) > len(some)

    def _ready(self) -> list[int]:
        """The updates whose step is over, and those that wait and can begin now: those of users
        first, and of the others only some at once."""
        with self._database.read() as session:
            going_on = session.scalars(
                select(Update.id)
                .outerjoin(Discovery, Discovery.id == Update.discovery_id)
                .outerjoin(Judgement, Judgement.id == Update.judgement_id)
                .outerjoin(Run, Run.id == Update.run_id)
                .outerjoin(LlmJob, LlmJob.id == Update.llm_job_id)
                .where(
                    or_(
                        and_(
                            Update.state == "finding",
                            func.coalesce(Discovery.state, "").not_in(("waiting", "running")),
                            func.coalesce(Judgement.state, "").not_in(("waiting", "judging")),
                        ),
                        and_(
                            Update.state == "reading",
                            func.coalesce(Run.state, "").not_in(("active", "paused")),
                        ),
                        and_(
                            Update.state == "describing",
                            func.coalesce(LlmJob.state, "") != "active",
                        ),
                    )
                )
                .order_by(Update.id)
            ).all()
            can_begin = (
                select(Update.id)
                .join(Source, Source.id == Update.source_id)
                .where(Update.state == "waiting", Source.removing_at.is_(None))
                .where(~is_running(Update.source_id))
                .order_by(Update.id)
            )
            by_users = session.scalars(can_begin.where(Update.trigger == "user")).all()
            room = AT_ONCE - (session.scalar(self._in_work()) or 0)
            scheduled: Sequence[int] = ()
            if room > 0:
                query = can_begin.where(Update.trigger == "schedule").limit(room)
                scheduled = session.scalars(query).all()
        return [*going_on, *by_users, *scheduled]

    def _in_work(self) -> Any:
        return select(func.count()).where(
            Update.state.in_(("finding", "reading")),
            Update.trigger == "schedule",
            Update.started_at > self._now() - _HOLDS,
        )

    def _next_look(self) -> datetime:
        now = self._now()
        with self._database.read() as session:
            if session.scalar(select(exists().where(_IS_OPEN))):
                return now + _LOOK_EVERY
            due = session.scalar(
                select(func.min(Source.next_update_at)).where(
                    Source.next_update_at > self._looked_at, Source.removing_at.is_(None)
                )
            )
        moments = [now + _LOOK_AT_LEAST, *self._made_up.values()]
        return max(min(moments if due is None else [*moments, due]), now)

    def _step_safely(self, update_id: int) -> None:
        """An update with an error must not hold up the others, nor itself for ever."""
        try:
            self._step(update_id)
            self._crashes.pop(update_id, None)
        except (SourceBusyError, _OverError):
            pass  # it waits on, or it is over
        except SourceNotFoundError:
            pass  # and the update went with it
        except OperationalError:
            raise
        except Exception:
            self._crashes[update_id] += 1
            _log.exception("update_crashed", update_id=update_id)
            if self._crashes[update_id] >= _CRASHES:
                del self._crashes[update_id]
                with contextlib.suppress(_OverError), self._database.write() as session:
                    row = _still(session, update_id, OPEN)  # its figures may be what fails
                    _end(session, row, "failed", INTERNAL_ERROR, self._now())

    def _step(self, update_id: int) -> None:
        with self._database.read() as session:
            row = session.get(Update, update_id)
            if row is None:
                return
            kind = session.scalars(select(Source.kind).where(Source.id == row.source_id)).one()
        if row.state == "waiting":
            if kind == "list":
                self._read(row, None)
            else:
                self._find(row)
        elif row.state == "finding":
            self._after_finding(row)
        elif row.state == "reading":
            self._after_reading(row)
        elif row.state == "describing":
            self._after_describing(row)

    def _find(self, row: Update) -> None:
        def begun(session: Session, discovery_id: int) -> None:
            fresh = _still(session, row.id, ("waiting",))
            fresh.state, fresh.discovery_id = "finding", discovery_id
            fresh.started_at = self._now()

        self._discovery.begin(row.source_id, row.created_by, on_begun=begun)

    def _after_finding(self, row: Update) -> None:
        with self._database.read() as session:
            found = session.get(Discovery, row.discovery_id or 0)
        if found is None:
            self._finish(row.id, ("finding",), "failed", INTERNAL_ERROR)
        elif found.state == "finished":
            if row.judgement_id is not None or not self._judge(row):
                self._read(row, found)
        elif found.state == "cancelled":
            self._finish(row.id, ("finding",), "cancelled")
        elif found.state == "failed":
            # Nothing was found, as when the website is down: a reading would only fail as well.
            self._finish(row.id, ("finding",), "failed", found.error_code or INTERNAL_ERROR)

    def _judge(self, row: Update) -> bool:
        """Have the new hits judged, if the source wants it and there are any."""
        if self.judges is None:
            return False
        with self._database.write() as session:
            fresh = _still(session, row.id, ("finding",))
            judgement_id = self.judges.begin_automatic(session, row.source_id, row.created_by)
            fresh.judgement_id = judgement_id
        self.judges.wake()
        return judgement_id is not None

    def _read(self, row: Update, found: Discovery | None) -> None:
        def begin(session: Session, left_out: int) -> Update:
            fresh = _still(session, row.id, ("waiting", "finding"))
            fresh.counts = {"unchanged": left_out}
            fresh.started_at = fresh.started_at or self._now()
            return fresh

        def created(session: Session, run_id: int, left_out: int) -> None:
            fresh = begin(session, left_out)
            fresh.state, fresh.run_id = "reading", run_id

        left_out = self._sources.start_update(
            row.source_id,
            row.created_by,
            since=None if found is None else found.created_at,
            is_complete=found is not None and bool(found.stage.get("complete")),
            read_all=row.read_all,
            on_created=created,
        )
        if left_out is None:
            self._on_run()
            return
        with self._database.write() as session:
            begin(session, left_out)
        self._finish(row.id, ("waiting", "finding"), "done")

    def _after_reading(self, row: Update) -> None:
        with self._database.read() as session:
            run = None if row.run_id is None else session.get(Run, row.run_id)
            job = session.get(LlmJob, _job_of(session, row.run_id) or 0)
        if run is None:
            self._finish(row.id, ("reading",), "failed", INTERNAL_ERROR)
        elif run.state == "cancelled":
            self._finish(row.id, ("reading",), "cancelled")
        elif job is None:
            self._finish(row.id, ("reading",), "done")
        else:
            counts = self._figures(row.id)
            with self._database.write() as session:
                fresh = _still(session, row.id, ("reading",))
                fresh.state, fresh.llm_job_id, fresh.counts = "describing", job.id, counts

    def _after_describing(self, row: Update) -> None:
        """A paused job may wait for a user for ever, so the update does not wait for it. It says
        so in its note, and the next one begins with a job, and a limit, of its own."""
        with self._database.write() as session:
            fresh = _still(session, row.id, ("describing",))
            job = None if fresh.llm_job_id is None else session.get(LlmJob, fresh.llm_job_id)
            if job is not None and job.state == "active":
                return
            note = None
            if job is not None:
                gather_paused(session, job, self._now())
                if job.state != "done":
                    note = f"{_AI}{job.reason or 'stopped'}"
            _end(session, fresh, "done", note, self._now())

    def _figures(self, update_id: int) -> dict[str, int]:
        """This takes a while for a large source, so it is no part of a transaction."""
        with self._database.read() as session:
            row = session.get(Update, update_id)
            if row is None:
                raise _OverError
            return asdict(figures(session, row))

    def _finish(
        self,
        update_id: int,
        before: Collection[str],
        state: UpdateState,
        reason: str | None = None,
    ) -> None:
        counts = self._figures(update_id)
        with self._database.write() as session:
            row = _still(session, update_id, before)
            row.counts = counts
            _end(session, row, state, reason, self._now())

    def _row(self, session: Session, update_id: int) -> Update:
        row = session.get(Update, update_id)
        if row is None:
            raise UpdateNotFoundError
        return row

    # Cleaning up

    async def _clean(self) -> None:
        """Once a day, in portions between which others can write."""
        await self._sleep(_FIRST_CLEANING)
        while True:
            try:
                while await self._in_thread(self._clean_some):
                    await self._sleep(_PAUSE)
            except Exception:  # such as a lock of the database; tomorrow is soon enough
                _log.exception("updates_not_cleaned_up")
            await self._sleep(_CLEAN_EVERY)

    def _clean_some(self) -> bool:
        """The tasks of old runs, whose figures stay, old changes, and what `cleaning` names.
        False: nothing is left. Updates are single rows, which stay."""
        now = self._now()
        ended_before = None if self._keep_tasks is None else now - self._keep_tasks
        if ended_before is not None and self._sources.queue.drop_tasks(ended_before):
            return True
        if clean_some(self._database, now, ended_before):
            return True
        if self._keep_changes is None:
            return False
        old = select(Change.id).where(Change.at < now - self._keep_changes).limit(_DROPPED)
        with self._database.read() as session:
            if session.scalar(old.limit(1)) is None:
                return False
        with self._database.write() as session:
            session.execute(
                delete(Change).where(Change.id.in_(old)),
                execution_options={"synchronize_session": False},
            )
        return True

    # The last method: inside of the class its name hides the type.
    def list(
        self,
        source_id: int | None = None,
        *,
        is_open: bool | None = None,
        limit: int = PAGE_SIZE,
        offset: int = 0,
    ) -> Sequence[UpdateView]:
        """The updates of a source, or of all, the newest first. ``is_open`` False: only those
        that are over."""
        query = _VIEW.order_by(Update.id.desc()).limit(limit).offset(offset)
        if source_id is not None:
            query = query.where(Update.source_id == source_id)
        if is_open is not None:
            query = query.where(_IS_OPEN if is_open else ~_IS_OPEN)
        with self._database.read() as session:
            return [_view(*row) for row in session.execute(query)]


_IS_OPEN: Final[ColumnElement[bool]] = Update.state.in_(OPEN)
_IS_BUSY: Final = and_(
    Update.state == "waiting",
    or_(
        exists().where(Run.source_id == Update.source_id, Run.state.in_(("active", "paused"))),
        exists().where(
            Discovery.source_id == Update.source_id, Discovery.state.in_(("waiting", "running"))
        ),
    ),
)
_VIEW: Final = (
    select(
        *(Update, Source.name, _IS_BUSY, Judgement.state, Judgement.reason),
        func.json_extract(Judgement.progress, "$.is_limited"),
        func.json_extract(Judgement.progress, "$.has_gaps"),
    )
    .join(Source, Source.id == Update.source_id)
    .outerjoin(Judgement, Judgement.id == Update.judgement_id)
)
_SCHEDULE: Final = (
    *(Source.schedule, Source.schedule_at),
    *(Source.schedule_day, Source.schedule_month),
)
_TABLE: Final = Source.__table__.c
_SET_NEXT: Final = (
    update(Source)
    .where(_TABLE.id == bindparam("source"))
    .values(next_update_at=bindparam("due", type_=_TABLE.next_update_at.type))
)


def _schedule(every: str, at: str | None, day: int | None, month: int | None) -> Schedule:
    return Schedule(cast(Every, every), at, day, month)


def _scheduled(session: Session) -> list[tuple[int, Schedule, datetime | None]]:
    query = select(Source.id, Source.next_update_at, *_SCHEDULE)
    query = query.where(Source.schedule != "never", Source.removing_at.is_(None))
    return [
        (source_id, _schedule(every, at, day, month), due)
        for source_id, due, every, at, day, month in session.execute(query.order_by(Source.id))
    ]


def _still(session: Session, update_id: int, states: Collection[str]) -> Update:
    row = session.get(Update, update_id)
    if row is None or row.state not in states:
        raise _OverError
    return row


def _steps(row: Update) -> tuple[int | None, ...]:
    return row.discovery_id, row.judgement_id, row.run_id, row.llm_job_id


def _job_of(session: Session, run_id: int | None) -> int | None:
    """The job for the language model that the run has made."""
    if run_id is None:
        return None
    query = select(LlmJob.id).where(LlmJob.run_id == run_id, LlmJob.kind == "run")
    return session.scalar(query.limit(1))


def _end(
    session: Session, row: Update, state: UpdateState, reason: str | None, now: datetime
) -> None:
    row.state, row.reason, row.finished_at = state, reason, now
    _log.info("update_over", update_id=row.id, state=state, reason=reason, **row.counts)


def _view(
    row: Update,
    source_name: str,
    is_busy: bool,
    judged: str | None,
    why_not: str | None,
    is_limited: bool | None,
    has_gaps: bool | None,
) -> UpdateView:
    reason = row.reason
    if judged == "done":
        why_not = "cap" if is_limited else "no_answer" if has_gaps else None
    elif judged == "cancelled" and row.state != "cancelled":
        why_not = "cancelled"
    waits: UpdateWait | None = None
    if row.state == "waiting":
        waits = "source_busy" if is_busy else "other_updates"
    is_note = reason is not None and reason.startswith(_AI)
    return UpdateView(
        id=row.id,
        source_id=row.source_id,
        source_name=source_name,
        trigger=cast(Trigger, row.trigger),
        read_all=row.read_all,
        state=cast(UpdateState, row.state),
        waits=waits,
        error_code=None if is_note else reason,
        ai_note=cast(AiNote, reason.removeprefix(_AI)) if reason and is_note else None,
        hits_note=why_not,
        is_judging=row.state == "finding" and judged in ("waiting", "judging"),
        figures=Figures(**row.counts),
        discovery_id=row.discovery_id,
        run_id=row.run_id,
        llm_job_id=row.llm_job_id,
        created_by=row.created_by,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )

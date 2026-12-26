"""One list of all jobs, whatever they do, and the buttons for them.

    jobs = JobsService(database, queue, discoveries, updates, judgements, llm_jobs)
    jobs.list(is_open=True).items
    jobs.stop("reading", run_id)

There is no table of jobs: each kind has its own, with a service that knows what stopping means
there. What belongs to an update is a part of the update's job and no second one, unless it goes on
after the update is over: a language model that is paused, or a reading of which somebody has asked
for the failed pages again.

All methods use the database and block, so async code calls them in a thread.
"""

import contextlib
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import structlog
from sqlalchemy import (
    ColumnElement,
    CompoundSelect,
    Select,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    union_all,
    update,
)
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.jobs import views
from harvester.jobs.kinds import JobKind
from harvester.jobs.views import Job, JobPage, Judging
from harvester.llm.errors import CapTooLowError, JobNotFoundError, NoProfileError
from harvester.llm.jobs import JobService as LlmJobs
from harvester.llm.models import LlmJob
from harvester.queue.models import Run, Task
from harvester.queue.store import QueueStore, RunNotFoundError, RunView
from harvester.selection.errors import JudgementNotFoundError
from harvester.selection.models import Judgement
from harvester.selection.service import SelectionService
from harvester.sources.discovery import DiscoveryService
from harvester.sources.models import Discovery, Source
from harvester.updates.models import Update
from harvester.updates.service import UpdateNotFoundError, UpdateService

PAGE_SIZE: Final = 25
_ROUNDS: Final = 3  # until everything is stopped: something may have begun meanwhile

type _Key = tuple[JobKind, int]


@dataclass(frozen=True)
class _Table:
    """Where the jobs of a kind are."""

    model: type[Any]
    open: tuple[str, ...]  # the states of those that are not over
    of_update: ColumnElement[bool] | None = None  # which update has it as a part


# In the order in which they are stopped: an update would begin its next step.
_TABLES: Final[Mapping[JobKind, _Table]] = {
    "update": _Table(Update, ("waiting", "finding", "reading", "describing")),
    "choosing": _Table(Judgement, ("waiting", "judging"), Update.judgement_id == Judgement.id),
    "search": _Table(Discovery, ("waiting", "running"), Update.discovery_id == Discovery.id),
    "reading": _Table(Run, ("active", "paused"), Update.run_id == Run.id),
    # By the run: the update learns of this job only when the reading is over.
    "describing": _Table(LlmJob, ("active", "paused"), Update.run_id == LlmJob.run_id),
}
_IS_PAUSED: Final = Run.state == "paused"
_IS_OPEN_UPDATE: Final = Update.state.in_(_TABLES["update"].open)

_log = structlog.get_logger(__name__)


class JobsService:
    """Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        queue: QueueStore,
        discoveries: DiscoveryService,
        updates: UpdateService,
        judgements: SelectionService,
        llm_jobs: LlmJobs,
        *,
        on_runs: Callable[[], object] = lambda: None,
    ) -> None:
        """``on_runs`` has the dispatcher look at the runs at once."""
        self._database = database
        self._queue = queue
        self._discoveries = discoveries
        self._updates = updates
        self._judgements = judgements
        self._llm_jobs = llm_jobs
        self._on_runs = on_runs

    # Steering. Every signed-in user may do this. What is over already, or gone with its source,
    # stays as it is, and that is no error.

    def pause(self, kind: JobKind, id: int) -> None:
        """Begin nothing more for now. Only a reading, also that of an update, and the work of a
        language model can pause; the others go on. With a reading pauses the language model that
        is asked about its pages, and with it that goes on again."""
        if kind == "describing":
            with contextlib.suppress(JobNotFoundError):
                self._llm_jobs.pause(id)
        elif (run_id := self._run_of(kind, id)) is not None:
            with contextlib.suppress(RunNotFoundError):
                self._queue.pause(run_id)
            if (ai_job := self._ai_of(run_id, _IS_PAUSED, LlmJob.state == "active")) is not None:
                self.pause("describing", ai_job)
            self._on_runs()

    def resume(self, kind: JobKind, id: int) -> None:
        """Go on with what is paused. For the language model as `llm.jobs.JobService.resume`:
        `NoProfileError` while there is still none, and `CapTooLowError` if its limit is reached,
        which is raised at the source."""
        if kind == "describing":
            with contextlib.suppress(JobNotFoundError):
                self._llm_jobs.resume(id)
        elif (run_id := self._run_of(kind, id)) is not None:
            if (ai_job := self._ai_of(run_id, _IS_PAUSED, LlmJob.reason == "user")) is not None:
                # Its row says then what it lacks; the pages can be read without it.
                with contextlib.suppress(NoProfileError, CapTooLowError):
                    self.resume("describing", ai_job)
            with contextlib.suppress(RunNotFoundError):
                self._queue.resume(run_id)
            self._on_runs()

    def stop(self, kind: JobKind, id: int) -> None:
        """End a job for good; what it has got stays. With an open part of an update the whole
        update ends, so that it does not begin its next step."""
        self._stop(kind, id)
        self._on_runs()

    def stop_source(self, source_id: int) -> int:
        """Stop everything that is open of a source, and return how many jobs that were."""
        return self._stop_all(source_id)

    def stop_all(self) -> int:
        """The same for all sources."""
        return self._stop_all(None)

    def _stop_all(self, source_id: int | None) -> int:
        count = 0
        for number in range(_ROUNDS):
            with self._database.read() as session:
                found = session.execute(union_all(*_rows(source_id, is_open=True))).all()
            if not found:
                break
            if number == 0:
                count = len(found)
            for kind in _TABLES:
                for row in found:
                    if row.kind == kind:
                        self._stop(kind, row.id)
            self._on_runs()
        _log.info("jobs_stopped", source_id=source_id, jobs=count)
        return count

    def _stop(self, kind: JobKind, id: int) -> None:
        if (update_id := self._update_of(kind, id)) is not None:
            kind, id = "update", update_id
        match kind:
            case "update":
                with contextlib.suppress(UpdateNotFoundError):
                    self._updates.cancel(id)
            case "search":
                self._discoveries.cancel(id)
            case "reading":
                ai_job = self._ai_of(id, Run.state.in_(_TABLES["reading"].open))
                with contextlib.suppress(RunNotFoundError):
                    self._queue.cancel(id)
                if ai_job is not None:
                    with contextlib.suppress(JobNotFoundError):
                        self._llm_jobs.stop(ai_job)
            case "choosing":
                with contextlib.suppress(JudgementNotFoundError):
                    self._judgements.cancel(id)
            case "describing":
                with contextlib.suppress(JobNotFoundError):
                    self._llm_jobs.stop(id)

    def _update_of(self, kind: JobKind, id: int) -> int | None:
        """The open update that this open job is a part of."""
        table = _TABLES[kind]
        if table.of_update is None:
            return None
        query = (
            select(Update.id)
            .join(table.model, table.of_update)
            .where(table.model.id == id, table.model.state.in_(table.open), _IS_OPEN_UPDATE)
        )
        with self._database.read() as session:
            return session.scalar(query.limit(1))

    def _run_of(self, kind: JobKind, id: int) -> int | None:
        """The run that this job is, or that an update has at its present step."""
        if kind == "reading":
            return id
        if kind != "update":
            return None
        query = select(Update.run_id).where(Update.id == id, Update.state == "reading")
        with self._database.read() as session:
            return session.scalar(query)

    def _ai_of(self, run_id: int, *wanted: ColumnElement[bool]) -> int | None:
        """The job of the language model for the pages of this run, if both are as ``wanted``."""
        query = select(LlmJob.id).join(Run, LlmJob.run_id == Run.id).where(Run.id == run_id)
        with self._database.read() as session:
            return session.scalar(query.where(*wanted).limit(1))

    # Out of the list, for everybody. The rows stay, with all that hangs on them.

    def hide(self, kind: JobKind, id: int) -> None:
        """Take a job that is over out of the list. Without effect on one that is not, or that
        has begun again, and on one that is gone."""
        with self._database.write() as session:
            table = _TABLES[kind]
            wanted = _wanted(table, None, is_open=False)
            _hide(session, table, table.model.id == id, *wanted)
            if kind == "update":
                _hide_parts(session, Update.id == id)

    def hide_ended(self, until: datetime, *, source_id: int | None = None) -> int:
        """The same for all, or for those of a source, that had ended ``until`` then. Returns how
        many entries that were."""
        with self._database.write() as session:
            count = 0
            for table in _TABLES.values():
                wanted = _wanted(table, source_id, is_open=False)
                count += _hide(session, table, table.model.finished_at <= until, *wanted)
            _hide_parts(session)
        _log.info("jobs_hidden", source_id=source_id, jobs=count)
        return count

    def ended(self, until: datetime, *, source_id: int | None = None) -> int:
        """How many entries `hide_ended` would take."""
        with self._database.read() as session:
            return _count(session, source_id, is_open=False, until=until)

    # Views

    def get(self, kind: JobKind, id: int) -> Job | None:
        """One job, also if it is a part of an update. None: there is none any more."""
        return next(iter(self._jobs([(kind, id)])), None)

    def _jobs(self, keys: Collection[_Key]) -> list[Job]:
        """In the order of the keys, without those that have gone since."""
        ids: defaultdict[JobKind, list[int]] = defaultdict(list)
        for kind, id in keys:
            ids[kind].append(id)
        updates = {}
        for id in ids["update"]:
            with contextlib.suppress(UpdateNotFoundError):
                updates[id] = self._updates.get(id)
        reading = [one.run_id for one in updates.values() if one.state == "reading"]
        ai_jobs = {}
        asking = [one.llm_job_id for one in updates.values() if one.state == "describing"]
        for id in (*ids["describing"], *(one for one in asking if one is not None)):
            with contextlib.suppress(JobNotFoundError):
                ai_jobs[id] = self._llm_jobs.get(id)
        described = [one.run_id for one in ai_jobs.values()]
        runs = self._runs(
            [one for one in (*ids["reading"], *reading, *described) if one is not None]
        )
        judging = [id for id, one in updates.items() if one.is_judging]
        with self._database.read() as session:
            judgements = _judgements(session, Judgement.id.in_(ids["choosing"]))
            of_updates = select(Update.judgement_id).where(Update.id.in_(judging))
            parts = _judgements(session, Judgement.id.in_(of_updates)) if judging else {}
            at_work = _at_work(session, [one.id for one in runs.values() if one.open])
            # An update asks only about what has changed, and takes over what others have left.
            of_updates = select(Update.run_id).where(Update.run_id.in_(described))
            updated = set(session.scalars(of_updates)) if described else set()
            sources = _sources(session, self._source_ids(session, keys))
        of_source = {one.source_id: one for one in parts.values()}

        def run(id: int | None) -> Job | None:
            view = None if id is None else runs.get(id)
            if view is None:
                return None
            source = sources.get(view.source_id or 0) or views.Source(None, view.title, None)
            return views.of_run(view, source, at_work.get(view.id, ()))

        def search(id: int | None) -> Job | None:
            view = None if id is None else self._discoveries.get(id)
            source = None if view is None else sources.get(view.source_id)
            return None if view is None or source is None else views.of_search(view, source)

        def choosing(view: Judging | None) -> Job | None:
            source = None if view is None else sources.get(view.source_id)
            return None if view is None or source is None else views.of_judgement(view, source)

        def describing(id: int | None) -> Job | None:
            view = None if id is None else ai_jobs.get(id)
            source = None if view is None else sources.get(view.source_id)
            if view is None or source is None:
                return None
            of_run = None if view.run_id in updated else runs.get(view.run_id or 0)
            if of_run is not None and of_run.state == "cancelled":  # not all of its pages came
                of_run = None
            return views.of_llm_job(view, source, of_run)

        def update(id: int) -> Job | None:
            view = updates.get(id)
            source = None if view is None else sources.get(view.source_id)
            if view is None or source is None:
                return None
            part: Job | None = None
            if view.is_judging:
                part = choosing(of_source.get(view.source_id))
            elif view.state == "finding":
                part = search(view.discovery_id)
            elif view.state == "reading":
                part = run(view.run_id)
            elif view.state == "describing":
                part = describing(view.llm_job_id)
            return views.of_update(view, source, part)

        def job(kind: JobKind, id: int) -> Job | None:
            match kind:
                case "update":
                    return update(id)
                case "reading":
                    return run(id)
                case "search":
                    return search(id)
                case "choosing":
                    return choosing(judgements.get(id))
                case "describing":
                    return describing(id)

        return [one for key in keys if (one := job(*key)) is not None]

    def _runs(self, ids: Collection[int]) -> dict[int, RunView]:
        if not ids:
            return {}
        return {one.id: one for one in self._queue.runs(run_ids=ids, limit=len(ids))}

    def _source_ids(self, session: Session, keys: Iterable[_Key]) -> set[int]:
        found: set[int] = set()
        for kind, table in _TABLES.items():
            if ids := [id for one, id in keys if one == kind]:
                query = select(table.model.source_id).where(table.model.id.in_(ids))
                found |= {one for one in session.scalars(query) if one is not None}
        return found

    def open_of(self, source_ids: Iterable[int]) -> dict[int, int]:
        """How many jobs of these sources are not over; those without one are left out."""
        with self._database.read() as session:
            counts = {id: _count(session, id, is_open=True) for id in set(source_ids)}
        return {id: count for id, count in counts.items() if count}

    # The last method: inside of the class its name hides the type.
    def list(
        self,
        *,
        source_id: int | None = None,
        is_open: bool | None = None,
        page: int = 1,
        rows: int = PAGE_SIZE,
    ) -> JobPage:
        """One page of the jobs of a source, or of all: first those that are not over, the newest
        of them first, then the others, the last that ended first. ``is_open`` True: only the
        first ones; False: only the others. A ``page`` has as many as ``rows``; one beyond the last
        is the last. What `hide` has taken out is not there."""
        with self._database.read() as session:
            counts = [
                0 if is_open is (not wanted) else _count(session, source_id, is_open=wanted)
                for wanted in (True, False)
            ]
            total = sum(counts)
            pages = max((total + rows - 1) // rows, 1)
            page = min(max(page, 1), pages)
            first = (page - 1) * rows
            ended_until = None
            if is_open is None and counts[1]:
                newest = _ordered(source_id, is_open=False).limit(1)
                ended_until = session.execute(newest).one().moment
            keys: list[_Key] = []
            if first < counts[0]:
                query = _ordered(source_id, is_open=True).limit(rows).offset(first)
                keys += [(row.kind, row.id) for row in session.execute(query)]
            room = rows - len(keys)
            if room and counts[1]:
                query = _ordered(source_id, is_open=False).limit(room)
                query = query.offset(max(first - counts[0], 0))
                keys += [(row.kind, row.id) for row in session.execute(query)]
        return JobPage(self._jobs(keys), total, page, pages, counts[0], ended_until)


def _rows(source_id: int | None, *, is_open: bool) -> list[Select[Any]]:
    """Kind, id and moment of the jobs, those of each kind in a query of its own."""
    return [
        select(
            literal(kind).label("kind"),
            table.model.id.label("id"),
            (table.model.created_at if is_open else table.model.finished_at).label("moment"),
        ).where(*_wanted(table, source_id, is_open=is_open))
        for kind, table in _TABLES.items()
    ]


def _wanted(table: _Table, source_id: int | None, *, is_open: bool) -> list[ColumnElement[bool]]:
    state = table.model.state
    wanted = [state.in_(table.open) if is_open else state.not_in(table.open)]
    if source_id is not None:
        wanted.append(table.model.source_id == source_id)
    if not is_open:
        wanted.append(_is_shown(table))
    if table.of_update is not None:
        part = exists().where(table.of_update).correlate(table.model)
        # What has ended after its update was a row of its own by then, and stays one.
        ended = or_(_IS_OPEN_UPDATE, Update.finished_at >= table.model.finished_at)
        wanted.append(~part.where(_IS_OPEN_UPDATE if is_open else ended))
    return wanted


def _is_shown(table: _Table) -> ColumnElement[bool]:
    hidden_at = table.model.hidden_at
    return or_(hidden_at.is_(None), hidden_at != table.model.finished_at)


def _hide(session: Session, table: _Table, *wanted: ColumnElement[bool]) -> int:
    """In one statement, so none of them can begin again in between."""
    query = update(table.model).where(*wanted).values(hidden_at=table.model.finished_at)
    found = session.scalars(
        query.returning(table.model.id), execution_options={"synchronize_session": False}
    )
    return len(found.all())


def _hide_parts(session: Session, *wanted: ColumnElement[bool]) -> None:
    """Those of hidden updates: a reading outlives its source, and without its update it would be
    an entry of its own."""
    for table in _TABLES.values():
        if table.of_update is None:
            continue
        gone = exists().where(
            *(table.of_update, Update.hidden_at == Update.finished_at, *wanted),
            Update.finished_at >= table.model.finished_at,
        )
        is_over = table.model.state.not_in(table.open)
        _hide(session, table, is_over, _is_shown(table), gone.correlate(table.model))


def _ordered(source_id: int | None, *, is_open: bool) -> CompoundSelect[Any]:
    # By an index of each table, so that SQLite looks only at the rows of this page and before it.
    return union_all(*_rows(source_id, is_open=is_open)).order_by(text("moment DESC, id DESC"))


def _count(
    session: Session, source_id: int | None, *, is_open: bool, until: datetime | None = None
) -> int:
    def wanted(table: _Table) -> list[ColumnElement[bool]]:
        found = _wanted(table, source_id, is_open=is_open)
        return found if until is None else [*found, table.model.finished_at <= until]

    return sum(
        session.scalar(select(func.count()).select_from(table.model).where(*wanted(table))) or 0
        for table in _TABLES.values()
    )


def _judgements(session: Session, wanted: ColumnElement[bool]) -> dict[int, Judging]:
    def progress(name: str) -> Any:
        return func.json_extract(Judgement.progress, f"$.{name}")

    query = select(
        *(Judgement.id, Judgement.source_id, Judgement.state, Judgement.reason),
        func.coalesce(progress("step"), "waiting"),  # it has not begun
        *(func.coalesce(progress("done"), 0), func.coalesce(progress("total"), 0)),
        func.coalesce(progress("waits"), 0),
        *(Judgement.created_by, Judgement.created_at, Judgement.finished_at),
    )
    return {row[0]: Judging(*row) for row in session.execute(query.where(wanted))}


def _at_work(session: Session, run_ids: Collection[int]) -> dict[int, list[int]]:
    """The workers that have pages of the runs."""
    found: defaultdict[int, list[int]] = defaultdict(list)
    if run_ids:
        query = (
            select(Task.run_id, Task.worker_id)
            .where(Task.run_id.in_(run_ids), Task.state == "sent")
            .distinct()
            .order_by(Task.worker_id)
        )
        for run_id, worker_id in session.execute(query):
            if worker_id is not None:
                found[run_id].append(worker_id)
    return found


def _sources(session: Session, ids: Collection[int]) -> dict[int, views.Source]:
    query = select(Source.id, Source.name, Source.worker_ids).where(Source.id.in_(ids))
    return {
        id: views.Source(id, name, None if chosen is None else tuple(chosen))
        for id, name, chosen in session.execute(query)
    }

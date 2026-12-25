"""The jobs for a language model: which records of a source it is asked about, and what for.

`add_for_run` belongs to the transaction that stores a result; `JobService` is for the pages. Both
only write down what is to be done, and the `LlmRunner` does it. All of it uses the database and
blocks, so async code calls it in a thread.

A record has at most one task that is over, that of its newest job: a new task takes the place of
the old ones. So the table does not grow with every run.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal, cast

import structlog
from sqlalchemy import ColumnElement, and_, case, delete, func, insert, or_, select, update
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.llm.errors import (
    CapChangedError,
    CapTooLowError,
    JobNotFoundError,
    JobOpenError,
    LlmOffError,
    NoProfileError,
    PauseReason,
)
from harvester.llm.models import LlmJob, LlmProfile, LlmTask
from harvester.queue.models import Run
from harvester.records.models import Record
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Source
from harvester.updates.models import Update

type JobKind = Literal["run", "recompute", "record"]  # the last one: for a single record
type JobState = Literal["active", "paused", "stopped", "done"]
# Of the records that have an answer to an older question: only those with an empty field, or all.
type Only = Literal["missing", "all"]

OPEN: Final = ("active", "paused")
_PORTION: Final = 2000  # records in one transaction
_SHOWN: Final = 20  # jobs of a source

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class JobView:
    id: int
    source_id: int
    run_id: int | None
    kind: JobKind
    only: Only
    state: JobState
    reason: PauseReason | None  # only while it is paused
    profile_id: int | None
    profile_name: str | None
    cap: Decimal | None  # USD, as is the cost
    records: int
    done: int  # with an answer of this job
    skipped: int  # they needed no call
    failed: int
    error: str | None  # why, mostly; a `RecordError`
    calls: int
    tokens_input: int  # with the cached ones
    tokens_cached: int
    tokens_output: int
    cost: Decimal | None  # None: the profile has no prices
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None

    @property
    def waiting(self) -> int:
        """In a stopped job those that nobody asks about any more."""
        return max(self.records - self.done - self.skipped - self.failed, 0)

    @property
    def cap_mark(self) -> str:
        """Another one as soon as the job waits for no other cap, or for one above another."""
        return _cap_mark(self)


def _cap_mark(job: LlmJob | JobView) -> str:
    if job.state != "paused" or job.reason != "cap" or job.cap is None:
        return ""
    return f"{job.cap.normalize():f}"


def profile_of(session: Session, source: Source) -> LlmProfile | None:
    """The profile that the source names, else the one for metadata, if it is switched on. As
    `ProfileService.for_metadata`, but it does not open the key."""
    named = source.llm_profile_id
    wanted = LlmProfile.for_metadata if named is None else LlmProfile.id == named
    return session.scalar(select(LlmProfile).where(wanted, LlmProfile.enabled))


def add_for_run(
    session: Session, source_id: int, run_id: int, record_id: int, now: datetime
) -> None:
    """After a new or changed record was stored: have the model asked about it, in the job of this
    run, if the source wants it. Without a profile the job waits for one, and in a paused run it
    pauses with it."""
    source = session.get_one(Source, source_id)
    if not source.llm_enabled:
        return
    # One run has one job, and a user who has stopped it wants no more of it.
    job = session.scalar(select(LlmJob).where(LlmJob.run_id == run_id, LlmJob.kind == "run"))
    if job is None:
        job = _new_job(session, source, now, kind="run", run_id=run_id, cap=source.llm_cap)
        if job.state == "active" and session.get_one(Run, run_id).state == "paused":
            job.state, job.reason = "paused", "user"
        session.flush()
        _log.info("llm_job_created", job_id=job.id, source_id=source_id, run_id=run_id)
    elif job.state == "stopped":
        return
    task = session.get(LlmTask, (job.id, record_id))
    if task is not None and task.state == "waiting":
        return  # it has not been asked about, or the answer will be seen to be too old
    if task is not None:
        setattr(job, task.state, getattr(job, task.state) - 1)
        session.delete(task)
        session.flush()
    else:
        job.records += 1
    if job.state == "done":
        job.state, job.finished_at = "active", None
    _add_tasks(session, job.id, [record_id])


def _new_job(session: Session, source: Source, now: datetime, **values: Any) -> LlmJob:
    job = LlmJob(source_id=source.id, state="active", created_at=now)
    for name, value in values.items():
        setattr(job, name, value)
    # Else they are only set by the flush.
    job.records = job.done = job.skipped = job.failed = job.calls = 0
    if not _use_profile(session, job, source):
        job.state, job.reason = "paused", "no_profile"
    session.add(job)
    return job


def _use_profile(session: Session, job: LlmJob, source: Source) -> bool:
    profile = profile_of(session, source)
    job.profile_id = None if profile is None else profile.id
    # From 0 on it is a sum; without prices nobody knows it.
    has_prices = profile is not None and None not in (profile.price_input, profile.price_output)
    job.cost = Decimal(0) if has_prices else None
    return profile is not None


def _add_tasks(session: Session, job_id: int, record_ids: Sequence[int]) -> None:
    """In the place of the older ones that are over."""
    over = select(LlmJob.id).where(LlmJob.state.not_in(OPEN))
    session.execute(
        delete(LlmTask).where(
            LlmTask.record_id.in_(record_ids),
            or_(LlmTask.state != "waiting", LlmTask.job_id.in_(over)),
        ),
        execution_options={"synchronize_session": False},
    )
    session.execute(insert(LlmTask), [{"job_id": job_id, "record_id": one} for one in record_ids])


def gather_paused(session: Session, job: LlmJob, now: datetime) -> None:
    """At the end of an update with this ``job``: leave no more than one paused job of the updates
    of a source, however many of them pause. What the older ones still have to ask about goes into
    this one if it is paused, too. A job that has finished does not take it over: that would spend
    more without a user. What a user has paused stays as it is."""
    of_updates = select(Update.run_id).where(Update.source_id == job.source_id)
    older = select(LlmJob).where(
        LlmJob.source_id == job.source_id,
        LlmJob.id < job.id,
        LlmJob.kind == "run",
        LlmJob.state == "paused",
        LlmJob.reason != "user",
        LlmJob.run_id.in_(of_updates),
    )
    in_bulk = {"synchronize_session": False}
    for one in session.scalars(older.order_by(LlmJob.id)).all():
        waiting = (LlmTask.job_id == one.id, LlmTask.state == "waiting")
        # The newer job has asked about these again, or will.
        again = select(LlmTask.record_id).where(LlmTask.job_id == job.id)
        doubled = session.scalars(
            delete(LlmTask)
            .where(*waiting, LlmTask.record_id.in_(again))
            .returning(LlmTask.record_id),
            execution_options=in_bulk,
        ).all()
        one.records -= len(doubled)
        if job.state == "paused":
            moved = session.scalars(
                update(LlmTask).where(*waiting).values(job_id=job.id).returning(LlmTask.record_id),
                execution_options=in_bulk,
            ).all()
            one.records -= len(moved)
            job.records += len(moved)
        if not session.scalar(select(LlmTask.record_id).where(*waiting).limit(1)):
            close(session, one, "stopped", now)


def drop_unfilled(database: Database, before: datetime | None = None) -> None:
    """Remove the jobs whose filling has ended with the process: they have asked nothing."""
    filling = delete(LlmJob).where(LlmJob.state == "paused", LlmJob.reason == "filling")
    if before is not None:
        filling = filling.where(LlmJob.created_at < before)
    with database.write() as session:
        session.execute(filling)


def close(session: Session, job: LlmJob, state: JobState, now: datetime) -> None:
    job.state, job.reason, job.finished_at = state, None, now
    _log.info("llm_job_over", job_id=job.id, state=state, calls=job.calls)


class JobService:
    """Safe to use from several threads. ``on_change``: has the runner look at the jobs at once
    and not only in a second."""

    def __init__(
        self,
        database: Database,
        now: Callable[[], datetime],
        on_change: Callable[[], object] = lambda: None,
    ) -> None:
        self._database = database
        self._now = now
        self._on_change = on_change

    def recompute(
        self,
        source_id: int,
        by: int | None,
        *,
        cap: Decimal | None,
        only: Only,
        record_id: int | None = None,
    ) -> int:
        """A job for all records of the source, or for one. Those that need no call, since they
        have their answer to the present question or nothing is empty, are passed over by the
        runner. `LlmOffError`, `NoProfileError`, and `JobOpenError` while another one of the whole
        source is not over. An open job for a single record makes way: its record is in this one.
        """
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None or source.removing_at is not None:
                raise SourceNotFoundError
            if not source.llm_enabled:
                raise LlmOffError
            if profile_of(session, source) is None:
                raise NoProfileError
            if record_id is None:
                same = select(LlmJob.id).where(LlmJob.source_id == source_id)
                same = same.where(LlmJob.kind == "recompute", LlmJob.state.in_(OPEN))
                if (known := session.scalar(same.limit(1))) is not None:
                    raise JobOpenError(known)
            _take_over(session, source_id, record_id, self._now())
            kind = "recompute" if record_id is None else "record"
            values = {"kind": kind, "cap": cap, "only": only, "created_by": by}
            job = _new_job(session, source, self._now(), **values)
            job.state, job.reason = "paused", "filling"
        _log.info("llm_job_created", job_id=job.id, source_id=source_id, only=only)
        self._fill(job.id, source_id, record_id)
        self._on_change()
        return job.id

    def _fill(self, job_id: int, source_id: int, record_id: int | None) -> None:
        """In portions, since a source may have 200,000 records."""
        query = select(Record.id).where(Record.source_id == source_id).order_by(Record.id)
        if record_id is not None:
            query = query.where(Record.id == record_id)
        last = 0
        while True:
            with self._database.write() as session:
                job = session.get(LlmJob, job_id)
                if job is None or job.reason != "filling":  # stopped, or gone with its source
                    return
                ids = session.scalars(query.where(Record.id > last).limit(_PORTION)).all()
                if ids:
                    _add_tasks(session, job_id, ids)
                    job.records += len(ids)
                    last = ids[-1]
                elif job.records:
                    job.state, job.reason = "active", None
                    return
                else:
                    close(session, job, "done", self._now())
                    return

    def pause(self, job_id: int) -> None:
        """Begin no more calls. The answers of those that are open are kept."""
        with self._database.write() as session:
            job = _job(session, job_id)
            if job.state == "active":
                job.state, job.reason = "paused", "user"
                _log.info("llm_job_paused", job_id=job_id, reason="user")
        self._on_change()

    def resume(self, job_id: int, cap: Decimal | None = None, *, seen: str | None = None) -> None:
        """Go on, with all attempts for what is still waiting, and what the endpoint has refused
        behind the others; a ``cap`` takes the place of the one before, also while the job works.
        ``seen``: the ``cap_mark`` that the user had before them; `CapChangedError` if it is
        another one now, unless the job works with just this ``cap``. `CapTooLowError` if it has
        cost that much already, and `NoProfileError` if there still is none. A job that has made no
        call yet uses the profile that the source has now. Without a ``cap`` the job tells from then
        on what it lacks."""
        with self._database.write() as session:
            lacks = self._resume(session, job_id, cap, seen)
        self._on_change()
        if lacks is not None:
            raise lacks

    def _resume(
        self, session: Session, job_id: int, cap: Decimal | None, seen: str | None
    ) -> NoProfileError | CapTooLowError | None:
        """Returned is what the job itself notes, since raised it would undo that."""
        job = _job(session, job_id)
        if job.state not in OPEN or job.reason == "filling":
            return None
        if seen is not None and not (seen and seen == _cap_mark(job)):
            if job.state == "active" and job.cap == cap:
                return None  # the second one of two clicks
            raise CapChangedError
        new = job.cap if cap is None else cap
        if new is not None and job.cost is not None and new <= job.cost:
            if cap is None and job.state == "paused":
                job.reason = "cap"
            return CapTooLowError()
        if job.state == "paused":
            if job.calls == 0:
                source = session.get_one(Source, job.source_id)
                if not _use_profile(session, job, source):
                    job.reason = "no_profile"
                    return NoProfileError()
            session.execute(
                update(LlmTask)
                .where(LlmTask.job_id == job_id, LlmTask.state == "waiting", _was_tried())
                .values(attempts=0, limited=0, next_attempt=_KEPT_BEHIND)
            )
            job.state, job.reason = "active", None
            _log.info("llm_job_resumed", job_id=job_id)
        job.cap = new
        return None

    def stop(self, job_id: int) -> None:
        """End the job for good; what it has got stays."""
        with self._database.write() as session:
            job = _job(session, job_id)
            if job.state in OPEN:
                close(session, job, "stopped", self._now())
        self._on_change()

    def get(self, job_id: int) -> JobView:
        with self._database.read() as session:
            found = session.execute(_VIEW.where(LlmJob.id == job_id)).one_or_none()
            if found is None:
                raise JobNotFoundError
            return _view(*found)

    # The last method: inside of the class its name hides the type.
    def list(self, source_id: int | None = None) -> Sequence[JobView]:
        """The last jobs of a source, the newest one first; without a source all that are not
        over."""
        query = _VIEW.order_by(LlmJob.id.desc())
        if source_id is None:
            query = query.where(LlmJob.state.in_(OPEN))
        else:
            query = query.where(LlmJob.source_id == source_id).limit(_SHOWN)
        with self._database.read() as session:
            return [_view(*row) for row in session.execute(query)]


_ERROR: Final = (
    select(LlmTask.error)
    .where(LlmTask.job_id == LlmJob.id, LlmTask.state == "failed")
    .group_by(LlmTask.error)
    .order_by(func.count().desc(), LlmTask.error.desc())
    .limit(1)
    .correlate(LlmJob)
    .scalar_subquery()
)
_VIEW: Final = select(LlmJob, LlmProfile.name, _ERROR).outerjoin(
    LlmProfile, LlmProfile.id == LlmJob.profile_id
)


# The time of a refused one says which was refused first.
_KEPT_BEHIND: Final = case((LlmTask.error.is_(None), None), else_=LlmTask.next_attempt)


def _take_over(session: Session, source_id: int, record_id: int | None, now: datetime) -> None:
    """End the open jobs for single records of the source, or those for this one. Calls that are
    open still count, and their answers are kept."""
    singles = select(LlmJob).where(LlmJob.source_id == source_id, LlmJob.kind == "record")
    if record_id is not None:
        singles = singles.where(LlmJob.id.in_(_JOBS_OF.where(LlmTask.record_id == record_id)))
    for job in session.scalars(singles.where(LlmJob.state.in_(OPEN))).all():
        close(session, job, "stopped", now)


_JOBS_OF: Final = select(LlmTask.job_id)


def _was_tried() -> ColumnElement[bool]:
    untouched = and_(LlmTask.attempts == 0, LlmTask.limited == 0, LlmTask.next_attempt.is_(None))
    return ~untouched


def _job(session: Session, job_id: int) -> LlmJob:
    job = session.get(LlmJob, job_id)
    if job is None:
        raise JobNotFoundError
    return job


def _view(job: LlmJob, profile_name: str | None, error: str | None) -> JobView:
    own = {"profile_name", "error", "kind", "only", "state", "reason"}
    values = {name: getattr(job, name) for name in JobView.__dataclass_fields__.keys() - own}
    return JobView(
        **values,
        profile_name=profile_name,
        error=error,
        kind=cast(JobKind, job.kind),
        only=cast(Only, job.only),
        state=cast(JobState, job.state),
        reason=cast("PauseReason | None", job.reason),
    )

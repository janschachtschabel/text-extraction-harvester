"""What becomes of pages at a worker, in short transactions.

A task is ``sent`` with its row in ``worker_jobs`` and its index in the batch. Only a result for
exactly this row and index counts, so whatever comes late, twice or after a cancel is ignored.
"""

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

import structlog
from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from harvester import disk
from harvester.db import Database
from harvester.queue.metrics import PAGES
from harvester.queue.models import SitePause, Task, WorkerJob
from harvester.queue.store import UNREADABLE_ANSWER, ResultHandler, finish_idle_runs
from harvester.workers.client import PageError, PageResult, ScreenshotResult

MAX_ATTEMPTS: Final = 3
RETRY_WAITS: Final = (30, 120)  # seconds after the first and the second attempt
FIRST_PAUSE: Final = 60  # seconds for a website that names no time; doubled each time
LONGEST_PAUSE: Final = 900
_REFUSALS: Final = (429, 503)  # with these a website asks for a pause
_MAX_CAUSES: Final = 100  # addresses that a pause remembers
_NEVER_AGAIN: Final = "bot_protection"  # a refusal is respected, whatever the worker says
_MAX_MESSAGE: Final = 500
_JOBS_LAST: Final = timedelta(days=1)  # at a worker, which then drops them by itself
_LONGEST_WAIT: Final = timedelta(hours=1)  # from a start on; the clock may have been set back
_KEEP_PAUSES: Final = timedelta(days=1)  # after their end; then a website begins anew

type PageOutcome = Literal["done", "partial", "failed", "retried"]

LOST: Final = PageError(code="internal_error", message="The worker lost the page.", retryable=True)
# Of a job whose answer broke while the worker was fine. The code of the last attempt is also what
# tells the scheduler to send the page alone the next time.
UNREADABLE: Final = PageError(
    code=UNREADABLE_ANSWER,
    message="The worker's answer with the page could not be read.",
    retryable=True,
)
_NOT_STORED: Final = PageError(
    code="internal_error", message="The result could not be stored.", retryable=True
)

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class OpenJob:
    """A batch at a worker with the pages that have no result yet, by their index."""

    row_id: int
    job_id: str
    pages: dict[int, str]


@dataclass(frozen=True)
class TakenOver:
    pages: dict[int, str]  # what is still without a result; empty: the job is closed
    outcomes: list[PageOutcome]


class Ledger:
    """The dispatcher's writes. All methods block."""

    def __init__(
        self, database: Database, handler: ResultHandler, now: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._handler = handler
        self._now = now

    def recover(self, set_back: timedelta = timedelta()) -> int:
        """After a start: give back what was being sent when the process ended, and return the
        number of pages. A worker may have such a batch; nobody knows its id, and its results are
        lost. ``set_back``: so far the clock has just gone back; waits end that much earlier."""
        with self._database.write() as session:
            rows = session.scalars(
                select(WorkerJob.id).where(
                    WorkerJob.closed_at.is_(None), WorkerJob.job_id.is_(None)
                )
            ).all()
            count, _ = self._give_back(session, rows, None)
            count += self._give_back_orphans(session)
            self._bring_near(session, set_back)
        return count

    def _bring_near(self, session: Session, set_back: timedelta) -> None:
        """No wait outlasts a clock that was set back, also while the process did not run."""
        now = self._now()
        latest = now + _LONGEST_WAIT
        after = now if set_back else latest
        waiting = select(Task).where(Task.state == "queued", Task.not_before > after)
        for task in session.scalars(waiting):
            if task.not_before is not None:
                task.not_before = min(task.not_before - set_back, latest)
        for pause in session.scalars(select(SitePause).where(SitePause.until > after)):
            pause.until = min(pause.until - set_back, latest)

    def give_back_orphans(self) -> int:
        """Give back the pages whose worker has been removed; return their number."""
        with self._database.write() as session:
            return self._give_back_orphans(session)

    def _give_back_orphans(self, session: Session) -> int:
        lost = select(Task).where(
            Task.state == "sent",
            Task.job_row_id.is_(None)
            | exists().where(WorkerJob.id == Task.job_row_id, WorkerJob.closed_at.is_not(None)),
        )
        tasks = session.scalars(lost).all()
        for task in tasks:
            _queue_again(task, None)
        return len(tasks)

    def open_jobs(self, worker_id: int) -> list[OpenJob]:
        with self._database.read() as session:
            rows = session.scalars(
                select(WorkerJob).where(
                    WorkerJob.closed_at.is_(None),
                    WorkerJob.worker_id == worker_id,
                    WorkerJob.job_id.is_not(None),
                )
            ).all()
            return [
                OpenJob(row.id, row.job_id, _open_pages(_sent(session, [row.id])))
                for row in rows
                if row.job_id is not None
            ]

    def closed_jobs(self, worker_id: int) -> dict[int, str]:
        """The jobs, by their rows, that were closed lately and that the worker may still have,
        since the process ended before it could delete them."""
        with self._database.read() as session:
            rows = session.execute(
                select(WorkerJob.id, WorkerJob.job_id).where(
                    WorkerJob.closed_at > self._now() - _JOBS_LAST,
                    WorkerJob.worker_id == worker_id,
                )
            )
            return {row_id: job_id for row_id, job_id in rows if job_id is not None}

    def forget_job(self, row_id: int) -> None:
        """The worker does not have this closed job any more."""
        with self._database.write() as session:
            session.execute(update(WorkerJob).where(WorkerJob.id == row_id).values(job_id=None))

    def accepted(self, row_id: int, job_id: str) -> bool:
        """The worker has the batch. False: it is not wanted any more, since the run has been
        cancelled or the worker removed meanwhile."""
        with self._database.write() as session:
            row = session.get(WorkerJob, row_id)
            if row is None or row.closed_at is not None:
                return False
            row.job_id = job_id
            if _sent(session, [row_id]):
                return True
            row.closed_at = self._now()
            return False

    def is_wanted(self, row_id: int) -> bool:
        """Whether a batch that has not been sent yet still has pages in work."""
        with self._database.read() as session:
            return bool(_sent(session, [row_id]))

    def give_back(self, row_ids: Collection[int], error: PageError | None = None) -> int:
        """Close jobs and queue their pages again; return the number of pages. ``error``: the
        attempt counts and has ended so. Without it the worker is to blame and not the page."""
        with self._database.write() as session:
            count, outcomes = self._give_back(session, row_ids, error)
        _count(outcomes)
        return count

    def _give_back(
        self, session: Session, row_ids: Collection[int], error: PageError | None
    ) -> tuple[int, list[PageOutcome]]:
        now = self._now()
        tasks = _sent(session, row_ids)
        outcomes: list[PageOutcome] = []
        for task in tasks:
            if error is None:
                _queue_again(task, None)
            else:
                lost = PageResult(status="failed", error=error)
                outcomes.append(self._settle(session, task, lost, now))
        _close(session, row_ids, now)
        finish_idle_runs(session, {task.run_id for task in tasks}, now)
        return len(tasks), outcomes

    def take_over(
        self, row_id: int, results: Iterable[tuple[int, PageResult]], *, complete: bool
    ) -> TakenOver:
        """Finish the pages of a job that have a result, all in one transaction. ``complete``:
        the worker has no more to say, so what is still open is lost. The job is closed with its
        last page."""
        now = self._now()
        outcomes: list[PageOutcome] = []
        with self._database.write() as session:
            tasks = {task.item_index: task for task in _sent(session, [row_id])}
            runs = {task.run_id for task in tasks.values()}
            for index, result in results:
                task = tasks.pop(index, None)
                if task is not None:
                    again = task.upstream_status in _REFUSALS  # at its last attempt
                    note_site(
                        *(session, task.host, task.sent_at, result, now), url=task.url, again=again
                    )
                    outcomes.append(self._settle(session, task, result, now))
            if complete:
                lost = PageResult(status="failed", error=LOST)
                outcomes += [self._settle(session, one, lost, now) for one in tasks.values()]
                tasks.clear()
            if not tasks:
                _close(session, [row_id], now)
                finish_idle_runs(session, runs, now)
            still_open = _open_pages(tasks.values())
        _count(outcomes)
        return TakenOver(still_open, outcomes)

    def tidy(self) -> tuple[int, int]:
        """Remove closed jobs that no page refers to, and pauses that ended long ago; return the
        numbers of both."""
        with self._database.write() as session:
            jobs = session.scalars(
                delete(WorkerJob)
                .where(
                    WorkerJob.closed_at.is_not(None),
                    ~exists().where(Task.job_row_id == WorkerJob.id),
                )
                .returning(WorkerJob.id),
                execution_options={"synchronize_session": False},
            ).all()
            pauses = session.scalars(
                delete(SitePause)
                .where(SitePause.until < self._now() - _KEEP_PAUSES)
                .returning(SitePause.host),
                execution_options={"synchronize_session": False},
            ).all()
            return len(jobs), len(pauses)

    def _settle(
        self, session: Session, task: Task, result: PageResult, now: datetime
    ) -> PageOutcome:
        """Finish a page, or queue it for its next attempt."""
        if result.status == "failed":
            return self._fail(session, task, result, now)
        try:
            with session.begin_nested():
                _finish(task, "done" if result.status == "success" else "partial", result, now)
                session.flush()
                self._handler(session, task, result)
        except Exception as error:
            if disk.is_full_error(error):
                raise  # it has ended the transaction, and the result is still at the worker
            _log.exception("result_not_stored", task_id=task.id, run_id=task.run_id)
            failed = PageResult(status="failed", data=result.data, error=_NOT_STORED)
            return self._fail(session, task, failed, now, handle=False)
        if task.state == "failed":  # as the handler has decided
            return "failed"
        return "done" if result.status == "success" else "partial"

    def _fail(
        self,
        session: Session,
        task: Task,
        result: PageResult,
        now: datetime,
        *,
        handle: bool = True,
    ) -> PageOutcome:
        error = result.error or LOST
        attempt = task.attempts + 1
        if error.retryable and error.code != _NEVER_AGAIN and attempt < MAX_ATTEMPTS:
            wait = max(RETRY_WAITS[attempt - 1], error.wait_in_text or 0)
            _queue_again(task, now + timedelta(seconds=wait))
            _note_result(task, result)
            task.attempts = attempt
            return "retried"
        _finish(task, "failed", result, now)
        if handle:
            try:
                with session.begin_nested():  # which writes the finished task before it begins
                    self._handler(session, task, result)
            except Exception as error:
                if disk.is_full_error(error):
                    raise  # as above
                _log.exception("result_not_stored", task_id=task.id, run_id=task.run_id)
        return "failed"


def _count(outcomes: Iterable[PageOutcome]) -> None:
    for outcome in outcomes:
        PAGES.labels(outcome).inc()


def _sent(session: Session, row_ids: Collection[int]) -> Sequence[Task]:
    """The pages of the jobs that are still in work."""
    return session.scalars(
        select(Task).where(Task.job_row_id.in_(row_ids), Task.state == "sent").order_by(Task.id)
    ).all()


def _open_pages(tasks: Iterable[Task]) -> dict[int, str]:
    return {task.item_index: task.url for task in tasks if task.item_index is not None}


def _close(session: Session, row_ids: Collection[int], now: datetime) -> None:
    session.execute(
        update(WorkerJob)
        .where(WorkerJob.id.in_(row_ids), WorkerJob.closed_at.is_(None))
        .values(closed_at=now)
    )


def _queue_again(task: Task, not_before: datetime | None) -> None:
    task.state = "queued"
    task.not_before = not_before
    task.worker_id = task.job_row_id = task.item_index = None


def _note_result(task: Task, result: PageResult) -> None:
    error, data = result.error, result.data
    task.error_code = result.error_code
    task.error_message = None if error is None else error.message[:_MAX_MESSAGE]
    task.upstream_status = None if data is None else data.upstream_status
    task.mode_used = None if data is None else data.mode_used


def _finish(task: Task, state: str, result: PageResult, now: datetime) -> None:
    _note_result(task, result)
    task.state, task.finished_at, task.not_before = state, now, None
    task.attempts += 1


def note_site(
    session: Session,
    host: str,
    sent_at: datetime | None,
    result: PageResult | ScreenshotResult,
    now: datetime,
    *,
    url: str,
    again: bool = False,
) -> None:
    """Pause a website that asks for it, and forget its pauses once it answers again. ``url``: the
    page; ``again``: the website had refused it at the attempt before, too.

    Of the pages that were in work when a pause began, more may come back with the same refusal.
    They say nothing new, and only a page sent after the pause does.

    One page that is refused each time must not stop all others. So without a time from the website
    a page is the reason of one pause only: the next one, which is longer, needs another page. A
    website that refuses everything has enough of them. And when it has answered others since, a
    page that is refused ``again`` is no reason for a new pause.

    ``rate_limited`` alone is no word of the website: a worker whose own places are taken answers
    so too, without a wait and without a status."""
    error, status = result.error, result.data.upstream_status if result.data else None
    named = error.retry_after if error is not None else None
    refused = error is not None and (
        status in _REFUSALS or (error.code == "rate_limited" and named is not None)
    )
    pause = session.get(SitePause, host)
    is_new = pause is None or sent_at is None or sent_at >= pause.until
    if not refused:
        if pause is not None and is_new and result.status != "failed":
            session.delete(pause)
            session.flush()
        return
    if named is None and (not is_new or (again if pause is None else url in pause.causes)):
        return
    if pause is None:
        pause = SitePause(host=host, until=now, step=0, causes=[])
        session.add(pause)
    if named is None:
        seconds = float(min(FIRST_PAUSE * 2 ** min(pause.step, 10), LONGEST_PAUSE))
        pause.step += 1
    else:
        seconds = named
    until = now + timedelta(seconds=seconds)
    if until > pause.until or not pause.causes:
        pause.until = max(pause.until, until)
        others = [one for one in pause.causes if one != url]
        pause.causes = [*others, url][-_MAX_CAUSES:]
    session.flush()
    _log.info("site_paused", host=host, until=pause.until.isoformat())

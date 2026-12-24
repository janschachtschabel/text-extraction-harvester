"""The conversation with one worker: checks, batches, polls, deletions.

Batches go out at once, each in a task of its own, since they are already counted against the
rates of the websites. Everything else follows one after the other. All of it keeps to the
requests that the worker allows.

**Trouble.** After three failed calls in a row the worker is ``unreachable``; any other failure
counts at once (``limited``, ``faulty``). When its jobs could not be read for a minute, their
pages go back to the queue without an attempt, because the worker is to blame.
"""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog

from harvester.queue.ledger import LOST, Ledger, OpenJob
from harvester.queue.limits import RequestBudget
from harvester.queue.scheduler import Batch
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.secrets import SecretUnreadableError
from harvester.workers.client import JobPage, PageError, PageResult, WorkerClient
from harvester.workers.errors import WorkerError, WorkerNotFoundError
from harvester.workers.service import (
    CheckResult,
    ClientData,
    WorkerService,
    WorkerState,
    WorkerView,
)

CHECK_EVERY: Final = timedelta(seconds=60)
CHECK_AGAIN: Final = timedelta(seconds=5)  # after a first failure
FAILURES: Final = 3  # calls in a row until a worker is unreachable
GIVE_UP: Final = timedelta(seconds=60)  # in trouble, until the pages go back
STALLED: Final = timedelta(minutes=15)  # a job without any progress
LIMITED: Final = 60.0  # seconds, when a 429 names no time
_ERROR_PAUSE: Final = timedelta(seconds=5)
_POLL_AGAIN: Final = 10.0  # seconds after a failed poll at most
_FIRST_BACKOFF: Final = 15.0  # seconds without a new batch after one was not taken; doubled
_LONGEST_BACKOFF: Final = 900.0
_MAX_DELETIONS: Final = 200
_FAREWELL_SECONDS: Final = 30

_log = structlog.get_logger(__name__)


class InThread(Protocol):
    """Runs a function that uses the database in the dispatcher's own thread."""

    async def __call__[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T: ...


@dataclass
class _Job:
    row_id: int
    job_id: str
    pages: dict[int, str]  # without a result yet: index and address
    poll_at: datetime
    progress_at: datetime
    running: bool = False
    offset: int | None = None  # where the last poll had to stop
    ended: bool = False  # already at the first part of the present poll


class WorkerLoop:
    """One worker. The dispatcher passes every view it reads to ``update``, hands over batches
    with ``submit`` and asks with ``ready_at`` whether one may come."""

    def __init__(
        self,
        view: WorkerView,
        workers: WorkerService,
        ledger: Ledger,
        in_thread: InThread,
        changed: Callable[[], None],
        *,
        now: Clock,
        sleep: Sleep,
    ) -> None:
        self._view = view
        self._workers = workers
        self._ledger = ledger
        self._in_thread = in_thread
        self._changed = changed  # the planner may have something to do
        self._now = now
        self._sleep = sleep
        self._alarm = Alarm(now, sleep)
        self._log = _log.bind(worker_id=view.id)

        self._used: ClientData | None = None
        self._client: WorkerClient | None = None
        self._budget = RequestBudget()
        self._budget.per_minute = view.limits.rate_limit_per_minute
        self._state: WorkerState = view.state  # as this loop knows it
        self._checked = False  # since the start
        self._check_at = now()
        self._failures = 0
        self._held_until: datetime | None = None
        self._lost_since: datetime | None = None
        self._job_trouble = False  # which a good check does not end, only a good call for a job
        self._refusals = 0  # batches in a row that were not taken
        self._batch_after: datetime | None = None
        self._jobs: dict[int, _Job] = {}
        self._deletions: deque[str] = deque(maxlen=_MAX_DELETIONS)
        self._batches: set[asyncio.Task[None]] = set()

    # For the dispatcher

    @property
    def batches(self) -> set[asyncio.Task[None]]:
        """The batches on their way."""
        return self._batches

    def ready_at(self, now: datetime) -> datetime | None:
        """When the worker can take a batch: ``now``, later, or None if only an event changes it."""
        if self._state != "ready" or not self._checked or not self._view.enabled:
            return None
        return max(
            now, self._budget.free_at(now), self._held_until or now, self._batch_after or now
        )

    def update(self, view: WorkerView, *, check: bool) -> None:
        """Take in what is stored of the worker now. After a change by an admin it is checked at
        once; with ``check`` also when it is in trouble."""
        before, self._view = self._view, view
        changed = (view.state, view.base_url) != (self._state, before.base_url)
        self._state = view.state
        if view.enabled and (changed or (check and view.state != "ready")):
            self._check_at = self._now()
            self._alarm.ring()

    def drop(self, row_ids: set[int]) -> None:
        """Stop these jobs, since their run has been cancelled."""
        for row_id in row_ids & self._jobs.keys():
            self._forget(self._jobs[row_id])
            self._alarm.ring()

    def submit(self, batch: Batch) -> None:
        """Send a batch. A failure gives its pages back."""
        self._budget.take(self._now())
        task = asyncio.create_task(self._submit_safely(batch))
        self._batches.add(task)
        task.add_done_callback(self._batches.discard)

    async def run(self) -> None:
        """Talk to the worker until this is cancelled."""
        begun = False
        while True:
            try:
                if not begun:
                    for job in await self._in_thread(self._ledger.open_jobs, self._view.id):
                        self._track(job)
                    begun = True
                await self._alarm.wait_until(await self._step())
            except WorkerNotFoundError:
                return  # removed; the dispatcher takes note
            except Exception:
                self._log.exception("worker_loop_failed")
                await self._sleep(_ERROR_PAUSE.total_seconds())

    async def close(self, *, removed: bool = False) -> None:
        """Cancel what is on its way. For a removed worker its jobs are deleted, if it answers;
        a batch on its way is one of them once its answer is here."""
        if removed and self._batches:
            await asyncio.wait(self._batches, timeout=_FAREWELL_SECONDS)
        for task in self._batches:
            task.cancel()
        await asyncio.gather(*self._batches, return_exceptions=True)
        client, self._client = self._client, None
        if client is None:
            return
        async with client:
            if removed:
                try:
                    for job_id in [*(job.job_id for job in self._jobs.values()), *self._deletions]:
                        await client.delete_job(job_id)
                except WorkerError as error:
                    self._log.info("worker_job_not_deleted", problem=error.kind)

    # One thing at a time

    async def _step(self) -> datetime | None:
        """Do what is most urgent, and return when to look again."""
        now = self._now()
        if self._jobs and self._lost_since and now >= self._lost_since + GIVE_UP:
            await self._give_up(list(self._jobs), None)
            return now
        for job in self._jobs.values():
            if now >= job.progress_at + STALLED:
                # Without a page begun, the worker is only busy with others.
                await self._give_up([job.row_id], LOST if job.running else None)
                return now
        limits = [job.progress_at + STALLED for job in self._jobs.values()]
        if self._jobs and self._lost_since:
            limits.append(self._lost_since + GIVE_UP)

        free_at = max(self._budget.free_at(now), self._held_until or now)
        if free_at > now:
            return min([free_at, *limits])
        self._held_until = None
        if self._view.enabled:
            if now >= self._check_at:
                await self._check()
                return self._now()
            limits.append(self._check_at)
        if self._jobs:
            job = min(self._jobs.values(), key=lambda one: one.poll_at)
            if now >= job.poll_at:
                await self._poll(job)
                return self._now()
            limits.append(job.poll_at)
        if self._deletions and not self._failures:
            await self._delete(self._deletions.popleft())
            return self._now()
        return min(limits, default=None)

    async def _check(self) -> None:
        """Ask the worker who it is; this also finds a new address or key."""
        self._check_at = self._now() + CHECK_EVERY
        used = await self._connect()
        if used is None:
            return
        self._budget.take(self._now())
        result = await self._workers.check(used.base_url, used.key)
        if result.error is not None:
            await self._failed(result)
            return
        self._checked = True
        if result.info is not None:
            self._budget.per_minute = result.info.limits.rate_limit_per_minute
        if not self._jobs or not self._job_trouble:
            self._lost_since = None
        self._failures = 0
        await self._record(result)

    async def _connect(self) -> ClientData | None:
        """A client with the present address and key."""
        try:
            data = await self._in_thread(self._workers.client_data, self._view.id)
        except SecretUnreadableError:
            await self._failed(CheckResult(error="key_unreadable"))
            return None
        if data != self._used or self._client is None:
            old, self._client = self._client, WorkerClient(data.base_url, data.key)
            self._used = data
            self._failures = self._refusals = 0
            self._held_until = self._batch_after = None
            if old is not None:
                await old.aclose()
        return data

    async def _poll(self, job: _Job) -> None:
        """Take over the pages that are done. A large answer comes in parts."""
        client = await self._ready_client()
        if client is None:
            job.poll_at = self._now() + CHECK_EVERY
            return
        job.poll_at = self._now() + timedelta(seconds=self._budget.poll_seconds(len(self._jobs)))
        is_first = job.offset is None
        offset = min(job.pages) if job.offset is None else job.offset
        job.offset = None
        while True:
            self._budget.take(self._now())
            try:
                page = await client.job(job.job_id, offset)
            except WorkerError as error:
                await self._poll_failed(job, error)
                return
            await self._succeeded()
            if is_first:
                job.ended = page.state == "completed"
                is_first = False
            following = page.next_offset
            is_last = following is None or following <= offset
            # A job that ended between two parts may have results in the parts read before.
            await self._take_over(job, page, complete=is_last and job.ended)
            if job.row_id not in self._jobs or following is None or is_last:
                return
            offset = following
            now = self._now()
            if self._budget.free_at(now) > now:
                job.offset, job.poll_at = offset, now  # as soon as a request is free
                return

    async def _ready_client(self) -> WorkerClient | None:
        if self._client is None:
            await self._connect()
        return self._client

    async def _take_over(self, job: _Job, page: JobPage, *, complete: bool) -> None:
        results = self._results(job, page)
        if results or (page.state != "queued" and not job.running):
            job.progress_at = self._now()
        job.running = page.state != "queued"
        if not results and not complete:
            return
        taken = await self._in_thread(
            self._ledger.take_over, job.row_id, results, complete=complete
        )
        job.pages = taken.pages
        if not taken.pages:
            self._forget(job)
        self._changed()

    def _results(self, job: _Job, page: JobPage) -> list[tuple[int, PageResult]]:
        """The new results. What does not belong to the job is the worker's mistake: it is left
        out, and the page counts as lost when the job ends."""
        results: list[tuple[int, PageResult]] = []
        strange = 0
        for item in page.items:
            if item.index not in job.pages:
                strange += item.index < 0 or item.index >= page.progress.total
            elif item.url not in (None, job.pages[item.index]):
                strange += 1
            elif item.result is not None:
                results.append((item.index, item.result))
        if strange:
            self._log.warning("worker_result_strange", job_id=job.job_id, items=strange)
        return results

    async def _poll_failed(self, job: _Job, error: WorkerError) -> None:
        if error.kind == "gone":
            self._log.warning("worker_job_gone", job_id=job.job_id)
            await self._give_up([job.row_id], LOST, delete=False)
            return
        again = min(2.0 * 2**self._failures, _POLL_AGAIN)
        job.poll_at = max(job.poll_at, self._now() + timedelta(seconds=again))
        await self._failed(_result_of(error))

    async def _delete(self, job_id: str) -> None:
        client = await self._ready_client()
        if client is None:
            return
        self._budget.take(self._now())
        try:
            await client.delete_job(job_id)
        except WorkerError as error:
            # Not worth more: the worker drops old jobs by itself.
            self._log.info("worker_job_not_deleted", job_id=job_id, problem=error.kind)
            if error.kind == "limited":
                await self._failed(_result_of(error))
            return
        await self._succeeded()

    # Batches

    async def _submit_safely(self, batch: Batch) -> None:
        """Whatever happens, for example a full disk: the pages do not stay in work for ever."""
        try:
            await self._submit(batch)
        except Exception:
            self._log.exception("batch_failed", run_id=batch.run_id)
            while batch.row_id not in self._jobs:
                await self._sleep(_ERROR_PAUSE.total_seconds())
                try:
                    await self._in_thread(self._ledger.give_back, [batch.row_id])
                except Exception:
                    self._log.exception("batch_not_given_back", run_id=batch.run_id)
                else:
                    self._changed()
                    return

    async def _submit(self, batch: Batch) -> None:
        client = self._client
        try:
            if client is None:
                raise WorkerError("unreachable")
            job_id = await client.submit(
                batch.urls, batch.options, enforce=self._view.features.compliance_choice
            )
        except WorkerError as error:
            await self._not_taken(batch, error)
            return
        self._refusals = 0
        self._batch_after = self._lost_since = None
        if await self._in_thread(self._ledger.accepted, batch.row_id, job_id):
            self._track(OpenJob(batch.row_id, job_id, dict(enumerate(batch.urls))))
        else:
            self._deletions.append(job_id)
            self._changed()
        self._alarm.ring()
        await self._succeeded()

    async def _not_taken(self, batch: Batch, error: WorkerError) -> None:
        self._log.warning(
            "batch_not_taken", run_id=batch.run_id, problem=error.kind, status=error.status
        )
        now = self._now()
        if error.kind in ("refused", "forbidden"):
            # It is about this run, or the worker can do less than it said. Another attempt later
            # may meet another worker, but there is an end to it.
            code = "forbidden" if error.kind == "forbidden" else "invalid_request"
            message = f"The worker refused the order (HTTP {error.status})."
            reason = PageError(code=code, message=message, retryable=True)
            await self._in_thread(self._ledger.give_back, [batch.row_id], reason)
            self._check_at = now
        else:
            await self._in_thread(self._ledger.give_back, [batch.row_id])
            if error.kind != "limited":
                seconds = min(_FIRST_BACKOFF * 2 ** min(self._refusals, 10), _LONGEST_BACKOFF)
                self._refusals += 1
                self._batch_after = now + timedelta(seconds=seconds)
            await self._failed(_result_of(error))
        self._alarm.ring()
        self._changed()

    def _track(self, job: OpenJob) -> None:
        now = self._now()
        if not job.pages:  # cancelled while the harvester was off
            self._jobs[job.row_id] = _Job(job.row_id, job.job_id, {}, now, now - STALLED)
            return
        first = now + timedelta(seconds=self._budget.poll_seconds(len(self._jobs) + 1))
        self._jobs[job.row_id] = _Job(job.row_id, job.job_id, job.pages, first, now)

    def _forget(self, job: _Job) -> None:
        """The job is closed: delete it at the worker when there is time."""
        self._jobs.pop(job.row_id, None)
        self._deletions.append(job.job_id)

    async def _give_up(
        self, row_ids: list[int], error: PageError | None, *, delete: bool = True
    ) -> None:
        count = await self._in_thread(self._ledger.give_back, row_ids, error)
        for row_id in row_ids:
            job = self._jobs.pop(row_id, None)
            if job is not None and delete:
                self._deletions.append(job.job_id)
        self._log.info("worker_pages_back", pages=count)
        self._changed()

    # What the calls say about the worker

    async def _succeeded(self) -> None:
        self._failures = 0
        self._lost_since = None
        if self._view.enabled and self._checked and self._state != "ready":
            await self._record(CheckResult())

    async def _failed(self, result: CheckResult) -> None:
        now = self._now()
        if result.error == "unreachable":
            self._failures += 1
            if self._failures < FAILURES:
                self._check_at = min(self._check_at, now + CHECK_AGAIN)
                return
        if result.error == "limited":
            self._held_until = now + timedelta(
                seconds=LIMITED if result.retry_after is None else max(result.retry_after, 1.0)
            )
            self._check_at = self._held_until
        else:
            self._lost_since = self._lost_since or now
            self._job_trouble = result.error in ("overloaded", "invalid_answer", "refused")
        await self._record(result)

    async def _record(self, result: CheckResult) -> None:
        """Store the state, and tell the planner when it is another one."""
        before = self._state
        try:
            state = await self._in_thread(
                self._workers.record_check, self._view.id, result, self._used
            )
        except WorkerNotFoundError:
            return  # removed; the dispatcher ends this loop
        if state is None:  # the address or the key has just been changed
            self._check_at = self._now()
            return
        self._state = state
        if state != before or result.info is not None:
            self._changed()


def _result_of(error: WorkerError) -> CheckResult:
    return CheckResult(error=error.kind, retry_after=error.retry_after, status=error.status)

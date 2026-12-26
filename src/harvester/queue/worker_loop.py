"""The conversation with one worker: checks, batches, polls, deletions.

Batches go out at once, each in a task of its own, since they are already counted against the
rates of the websites. Everything else follows one after the other. All of it keeps to the
requests that the worker allows.

**Single calls** of other parts of the application (`call`) run beside that, in the task of the
caller. When requests are scarce, a call now and then goes before everything else
(``RequestBudget.call_seconds``); between two of these it takes only what is free beside one
request for the others. So neither side waits for the other without an end. Visits for screenshots
come after both (``RequestBudget.begin_visit``).

**Trouble.** When a worker has been down for a minute (`Health`), the pages of its jobs go back to
the queue without an attempt, because the worker is to blame. A job that cannot be read while the
worker is fine is given up alone (`JobBook`). When that happens to one job after the other, the
worker counts as faulty and is tried with single pages (`Health.distrusted`).
"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal

import structlog

from harvester import disk
from harvester.queue.health import Health
from harvester.queue.jobs import Deletion, Job, JobBook, new_results
from harvester.queue.ledger import LOST, UNREADABLE, Ledger, OpenJob
from harvester.queue.limits import RequestBudget
from harvester.queue.scheduler import Batch, Offer
from harvester.queue.timing import Alarm, Clock, InThread, Sleep
from harvester.secrets import SecretUnreadableError
from harvester.workers.client import JobPage, PageError, WorkerClient
from harvester.workers.errors import WorkerError, WorkerNotFoundError
from harvester.workers.service import (
    CheckResult,
    ClientData,
    WorkerService,
    WorkerState,
    WorkerView,
)

_ERROR_PAUSE: Final = timedelta(seconds=5)
_FAREWELL_SECONDS: Final = 30
_LOOK_AGAIN: Final = 2.0  # seconds, for a call that waits for the end of a pause

_log = structlog.get_logger(__name__)


class CannotCallError(Exception):
    """The worker takes no call now. Nothing has been sent."""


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
        self._health = Health(now())
        if view.state == "faulty" and view.last_error == "unreadable_jobs":
            self._health.try_now(now())
        self._book = JobBook()
        self._fill_until = now()  # until then a small batch waits for more pages
        self._put_off = False  # the planner waits until more urgent requests are through
        self._batches: set[asyncio.Task[None]] = set()

        self._closed = False
        self._turn = asyncio.Lock()  # of the calls: one after the other gets a request
        self._call_waits = False
        self._call_first_at = now()  # from then on a call goes before everything else
        self._call_alarm = Alarm(now, sleep)
        self._calls: set[asyncio.Future[Any]] = set()

    # For the dispatcher

    @property
    def view(self) -> WorkerView:
        """The worker as it was read last."""
        return self._view

    @property
    def batches(self) -> set[asyncio.Task[None]]:
        """The batches on their way."""
        return self._batches

    def ready_at(self, now: datetime) -> datetime | None:
        """When the worker can take a batch: ``now``, later, or None if only an event changes it."""
        if not self._checked or not self._view.enabled:
            return None
        if self._health.distrusted:  # one page, and only when nothing else is in work there
            idle = not self._book.jobs and not self._batches
            if not (idle and self._health.fine and self._state in ("ready", "faulty")):
                return None
        elif self._state != "ready":
            return None
        at = max(self._budget.free_at(now), self._health.batch_at(now))
        if at <= now and self._spare(now) == 0:
            self._put_off = True
            return None
        return at

    def _spare(self, now: datetime) -> int | None:
        """The free requests that a batch may use: what holds a slot at the worker is deleted
        first, and polls that are due have waited long enough."""
        free = self._budget.free(now)
        if free is None:
            return None
        return max(free - self._book.closing - self._book.due(now) - self._for_call(now), 0)

    def _for_call(self, now: datetime) -> int:
        """The requests that are kept for a call whose turn it is."""
        is_first = self._call_waits and now >= self._call_first_at
        return int(is_first and self.takes_calls(now))

    def offer(self, now: datetime) -> Offer:
        """What the planner may use. The requests are kept for it until ``settle``."""
        spare = self._spare(now)
        self._budget.kept = spare or 0
        return Offer(
            spare,
            self._book.closing,
            pages=1 if self._health.distrusted else None,
            fill_until=self._fill_until,
        )

    def settle(self) -> None:
        """The round is over; what it has not used is free again."""
        self._budget.kept = 0
        if self._budget.per_minute is not None:
            self._alarm.ring()
            self._call_alarm.ring()

    def update(self, view: WorkerView, *, check: bool) -> None:
        """Take in what is stored of the worker now. After a change by an admin it is checked at
        once; with ``check`` also when it is in trouble."""
        before, self._view = self._view, view
        changed = (view.state, view.base_url) != (self._state, before.base_url)
        if self._health.distrusted and view.state == "ready" and self._state != "ready":
            self._health.try_now(self._now())  # an admin has checked it, perhaps after a repair
        self._state = view.state
        self._call_alarm.ring()
        if view.enabled and (changed or (check and view.state != "ready")):
            self._health.check_at = self._now()
            self._alarm.ring()

    def drop(self, row_ids: set[int]) -> None:
        """Stop these jobs, since their run has been cancelled or its agreement has ended."""
        for row_id in row_ids & self._book.jobs.keys():
            self._book.close(row_id)
            self._alarm.ring()

    def submit(self, batch: Batch) -> None:
        """Send a batch. A failure gives its pages back."""
        now = self._now()
        self._budget.take(now)
        self._budget.kept = max(self._budget.kept - 1, 0)
        self._fill_until = now + timedelta(seconds=self._budget.fill_seconds())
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
                    closed = await self._in_thread(self._ledger.closed_jobs, self._view.id)
                    for row_id, job_id in closed.items():
                        self._book.delete(row_id, job_id, open=True)
                    begun = True
                again_at = await self._step()
                if self._put_off:
                    self._put_off = False
                    self._changed()
                await self._alarm.wait_until(again_at)
            except WorkerNotFoundError:
                return  # removed; the dispatcher takes note
            except Exception:
                self._log.exception("worker_loop_failed")
                await self._sleep(_ERROR_PAUSE.total_seconds())

    # Single calls

    @property
    def call_seconds(self) -> float:
        """See ``RequestBudget``."""
        return self._budget.call_seconds()

    def takes_calls(self, now: datetime) -> bool:
        """Whether the worker is ready for a call, though it may have to wait for a request."""
        return self._can_call() and self._state == "ready" and not self._health.held(now)

    def _can_call(self) -> bool:
        return (
            self._checked and self._view.enabled and not self._closed and self._client is not None
        )

    def begin_visit(self, now: datetime, *, harvest: bool) -> datetime:
        """See ``RequestBudget``."""
        return self._budget.begin_visit(now, harvest=harvest)

    @property
    def is_limited(self) -> bool:
        """Whether the worker allows only so many requests."""
        return self._budget.per_minute is not None

    def was_checked_since(self, moment: datetime) -> bool | None:
        """Whether the worker has passed a check since then; None: that is not known yet."""
        if self._health.checked_at is not None and self._health.checked_at >= moment:
            return True
        return None if self._state == "ready" and not self._closed else False

    def call_order(self, now: datetime) -> tuple[float, int]:
        """The larger, the better is the worker for a call: its free requests, then its idleness."""
        free = self._budget.free(now)
        return math.inf if free is None else free, -len(self._calls)

    async def call[T](
        self, function: Callable[[WorkerClient], Awaitable[T]], *, patient: bool, behind: bool
    ) -> T:
        """Run ``function``, which sends one request, as soon as the budget has one. While the
        worker has asked for a pause, only a ``patient`` call waits. One that stands ``behind``
        the others does not put off the next one that goes before everything else. Raises
        ``CannotCallError`` when the worker cannot take it, and ``WorkerError`` as ``function``
        does."""
        while True:
            try:
                sent = await self._send_in_turn(function, behind=behind)
                break
            except CannotCallError:
                if not (patient and self._can_call() and self._state == "limited"):
                    raise
            await self._sleep(_LOOK_AGAIN)
        self._calls.add(sent)
        sent.add_done_callback(self._calls.discard)
        try:
            result = await sent
        except WorkerError as error:
            if error.kind == "limited":
                await self._hold(error)
            elif error.kind != "gone":  # which is about the job alone
                self._health.doubt(self._now(), error.kind)
            self._alarm.ring()
            raise
        except asyncio.CancelledError:
            if self._closed and sent.cancelled() and not _is_cancelled():
                raise WorkerError("unreachable") from None  # the worker has been removed
            raise
        await self._succeeded()
        return result

    async def _send_in_turn[T](
        self, function: Callable[[WorkerClient], Awaitable[T]], *, behind: bool
    ) -> asyncio.Future[T]:
        """Wait for a request, and begin with it."""
        async with self._turn:
            self._call_waits = True
            try:
                while (at := self._call_at(self._now())) != "now":
                    await self._call_alarm.wait_until(at)
                assert self._client is not None  # noqa: S101 - `_call_at` has looked
                now = self._now()
                self._budget.take(now)
                if not behind:
                    self._call_first_at = now + timedelta(seconds=self._budget.call_seconds())
                return asyncio.ensure_future(function(self._client))
            finally:
                self._call_waits = False
                self._alarm.ring()  # what was kept for it is free again

    def _call_at(self, now: datetime) -> datetime | Literal["now"] | None:
        """When to look again whether a call may go out; None: when something changes."""
        if not self.takes_calls(now):
            raise CannotCallError
        if self._for_call(now):
            free_at = self._budget.free_at(now)
            if free_at > now:
                return free_at
            # Else the free requests are kept for a round, and its end rings.
            return "now" if self._budget.may_take(now) else None
        free = self._budget.free(now)
        if free is None or free > self._budget.kept + 1:
            return "now"
        both_at = self._budget.free_at(now, 2)
        return min(self._call_first_at, both_at) if both_at > now else self._call_first_at

    async def close(self, *, removed: bool = False) -> None:
        """Cancel what is on its way. For a removed worker its jobs are deleted, if it answers;
        a batch on its way is one of them once its answer is here."""
        self._closed = True
        self._call_alarm.ring()
        for call in self._calls:
            call.cancel()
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
                    for job_id in self._book.all_ids():
                        await client.delete_job(job_id)
                except WorkerError as error:
                    self._log.info("worker_job_not_deleted", problem=error.kind)

    # One thing at a time

    async def _step(self) -> datetime | None:
        """Do what is most urgent, and return when to look again."""
        now, book, health = self._now(), self._book, self._health
        limits = book.next_limits(now)
        if book.jobs and health.give_up_at:
            if now >= health.give_up_at:
                await self._give_up(list(book.jobs), None)
                return now
            limits.append(health.give_up_at)
        overdue = book.overdue(now, health.good_at)
        if overdue is not None:
            await self._give_up([overdue[0]], overdue[1])
            if overdue[1] is UNREADABLE and health.job_unreadable(now):
                await self._record(CheckResult(error="unreadable_jobs"))
            return now

        if health.held_until and health.held(now):
            return min([health.held_until, *limits])
        free = self._budget.free(now)
        if free is not None and free <= self._budget.kept + self._for_call(now):
            free_at = self._budget.free_at(now)
            # Else the free requests are kept for a round or a call, and its end rings.
            return min([free_at, *limits] if free_at > now else limits, default=None)
        deletion = book.next_deletion if health.fine else None
        if deletion is not None and deletion.open:
            await self._delete(deletion)
            return self._now()
        if self._view.enabled or (book.jobs and (health.failures or book.troubled)):
            if now >= health.check_at:
                await self._check()
                return self._now()
            limits.append(health.check_at)
        job = book.next
        if job is not None:
            if now >= job.poll_at:
                await self._poll(job)
                return self._now()
            limits.append(job.poll_at)
        if deletion is not None:
            await self._delete(deletion)
            return self._now()
        return min(limits, default=None)

    async def _check(self) -> None:
        """Ask the worker who it is; this also finds a new address or key."""
        now = self._now()
        every = timedelta(seconds=self._budget.check_seconds())
        self._health.check_at = now + every
        proven = self._health.is_proven(now, every) and not self._book.troubled
        if proven and self._state == "ready":
            await self._record(CheckResult())
            return
        used = await self._connect()
        if used is None:
            return
        self._budget.take(self._now())
        result = await self._workers.check(used.base_url, used.key)
        if result.error is not None:
            await self._check_failed(result)
            return
        if self._checked and self._health.held(self._now()):
            # Another call has met a pause meanwhile, which this answer does not end.
            self._health.check_at = self._health.held_until or now
            return
        self._checked = True
        if result.info is not None:
            self._health.was_checked(self._now())
            self._budget.per_minute = result.info.limits.rate_limit_per_minute
            every = timedelta(seconds=self._budget.check_seconds())
            self._health.check_at = now + every
            if not result.info.features.jobs:  # which is why its jobs cannot be read
                self._health.is_down(now)
                await self._record(result)
                return
        self._answered()
        await self._record(result)

    async def _connect(self) -> ClientData | None:
        """A client with the present address and key."""
        try:
            data = await self._in_thread(self._workers.client_data, self._view.id)
        except SecretUnreadableError:
            await self._check_failed(CheckResult(error="key_unreadable"))
            return None
        if data != self._used or self._client is None:
            if self._used is not None:
                self._health.is_another()
            old, self._client = self._client, WorkerClient(data.base_url, data.key)
            self._used = data
            if old is not None:
                await old.aclose()
        return data

    async def _poll(self, job: Job) -> None:
        """Take over the pages that are done. A large answer comes in parts."""
        client = await self._ready_client()
        if client is None:
            job.poll_at = self._now() + timedelta(seconds=self._budget.check_seconds())
            return
        job.poll_at = self._now() + timedelta(
            seconds=self._budget.poll_seconds(len(self._book.jobs))
        )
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
            self._book.was_read(job)
            self._health.was_read(self._now())
            await self._succeeded()
            if is_first:
                job.ended = page.state == "completed"
                is_first = False
            following = page.next_offset
            is_last = following is None or following <= offset
            # A job that ended between two parts may have results in the parts read before.
            await self._take_over(job, page, complete=is_last and job.ended)
            if following is None or is_last:
                job.read_at = self._now()
                return
            if job.row_id not in self._book.jobs:
                return
            offset = following
            now = self._now()
            if not self._budget.may_take(now):
                job.offset, job.poll_at = offset, now  # as soon as a request is free
                return

    async def _ready_client(self) -> WorkerClient | None:
        if self._client is None:
            await self._connect()
        return self._client

    async def _take_over(self, job: Job, page: JobPage, *, complete: bool) -> None:
        results, strange = new_results(job, page)
        if strange:
            self._log.warning("worker_result_strange", job_id=job.job_id, items=strange)
        if results or (page.state != "queued" and not job.running):
            self._book.progress(job, self._now())
        job.running = page.state != "queued"
        if not results and not complete:
            return
        try:
            taken = await self._in_thread(
                self._ledger.take_over, job.row_id, results, complete=complete
            )
        except Exception as error:
            job.not_kept = job.not_kept or disk.is_full_error(error)
            raise
        job.pages = taken.pages
        if not results:  # the job is over, and its last pages are lost
            self._health.job_lost(self._now())
        if results and self._health.job_read():
            await self._succeeded()  # which makes the worker ready again
        if not taken.pages:
            # After a cancel pages may still be in work there.
            self._book.close(job.row_id, open=page.state != "completed")
        self._changed()

    async def _poll_failed(self, job: Job, error: WorkerError) -> None:
        now = self._now()
        if error.kind == "gone":
            self._log.warning("worker_job_gone", job_id=job.job_id)
            lost = None if job.not_kept else LOST  # the worker has kept it long enough
            await self._give_up([job.row_id], lost, delete=False)
            return
        if error.kind == "limited":
            job.poll_at = max(job.poll_at, now)
            await self._hold(error)
            return
        self._log.info("worker_job_not_read", job_id=job.job_id, problem=error.kind)
        self._book.was_not_read(job, now)
        self._health.doubt(now, error.kind)

    async def _delete(self, deletion: Deletion) -> None:
        client = await self._ready_client()
        if client is None:
            return
        self._budget.take(self._now())
        try:
            await client.delete_job(deletion.job_id)
        except WorkerError as error:
            self._log.info("worker_job_not_deleted", job_id=deletion.job_id, problem=error.kind)
            if error.kind == "limited":
                await self._hold(error)
                return
            self._book.not_deleted(deletion)
            self._health.doubt(self._now(), error.kind)
        else:
            self._book.deleted(deletion)
            await self._succeeded()
            await self._in_thread(self._ledger.forget_job, deletion.row_id)
        if deletion.open:
            self._changed()  # a slot is free

    # Batches

    async def _submit_safely(self, batch: Batch) -> None:
        """Whatever happens, for example a full disk: the pages do not stay in work for ever."""
        try:
            await self._submit(batch)
        except Exception:
            self._log.exception("batch_failed", run_id=batch.run_id)
            while batch.row_id not in self._book.jobs:
                await self._sleep(_ERROR_PAUSE.total_seconds())
                try:
                    await self._in_thread(self._ledger.give_back, [batch.row_id])
                except Exception:
                    self._log.exception("batch_not_given_back", run_id=batch.run_id)
                else:
                    self._changed()
                    return

    async def _submit(self, batch: Batch) -> None:
        # The agreement may have ended since the batch was planned.
        if batch.options.contract and not await self._in_thread(
            self._ledger.is_wanted, batch.row_id
        ):
            await self._in_thread(self._ledger.give_back, [batch.row_id])  # closes its row
            self._changed()
            return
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
        self._health.batch_taken()
        if await self._in_thread(self._ledger.accepted, batch.row_id, job_id):
            self._track(OpenJob(batch.row_id, job_id, dict(enumerate(batch.urls))))
        else:
            self._book.delete(batch.row_id, job_id, open=True)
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
            self._health.doubt(now, error.kind)
        else:
            await self._in_thread(self._ledger.give_back, [batch.row_id])
            if error.kind == "limited":
                await self._hold(error)
            else:
                self._health.batch_not_taken(now)
                if error.kind in ("unreachable", "unauthorized"):
                    self._health.doubt(now, error.kind)
                else:
                    await self._record(_result_of(error))
        self._alarm.ring()
        self._changed()

    def _track(self, job: OpenJob) -> None:
        now = self._now()
        seconds = self._budget.poll_seconds(len(self._book.jobs) + 1)
        self._book.track(job, now, now + timedelta(seconds=seconds))

    async def _give_up(
        self, row_ids: list[int], error: PageError | None, *, delete: bool = True
    ) -> None:
        count = await self._in_thread(self._ledger.give_back, row_ids, error)
        if error is LOST:
            self._health.job_lost(self._now())
        for row_id in row_ids:
            self._book.close(row_id, delete=delete)
        self._log.info("worker_pages_back", pages=count, error=error and error.code)
        self._changed()

    # What the calls say about the worker

    def _answered(self) -> None:
        """The worker is there."""
        if self._health.answered(self._now()):
            self._book.worker_is_back()

    async def _succeeded(self) -> None:
        """A call other than a check went well."""
        self._answered()
        # A batch may be accepted while the worker already asks for a pause, and a distrusted one
        # has to bring a result first.
        waits = self._health.held(self._now()) or self._health.distrusted
        if self._view.enabled and self._checked and self._state != "ready" and not waits:
            await self._record(CheckResult())

    async def _hold(self, error: WorkerError | CheckResult) -> None:
        """The worker asks for a pause."""
        self._book.hold(self._health.hold(self._now(), error.retry_after))
        await self._record(CheckResult(error="limited", retry_after=error.retry_after))

    async def _check_failed(self, result: CheckResult) -> None:
        if result.error == "limited":
            await self._hold(result)
        elif self._health.check_failed(self._now(), result.error):
            await self._record(result)

    async def _record(self, result: CheckResult) -> None:
        """Store the state, and tell the planner when it is another one."""
        before = self._state
        if self._health.distrusted and result.error is None:
            result = replace(result, error="unreadable_jobs")
        try:
            state = await self._in_thread(
                self._workers.record_check, self._view.id, result, self._used
            )
        except WorkerNotFoundError:
            return  # removed; the dispatcher ends this loop
        if state is None:  # the address or the key has just been changed
            self._health.check_at = self._now()
            return
        if result.info is not None:
            # At once: until the dispatcher reads it, a call would go to a worker that is ready
            # but of which nobody knows yet what it can do, and would not ask it to keep the
            # rules of the website.
            info = result.info
            self._view = replace(
                self._view,
                address=result.address or self._view.address,
                version=info.version,
                role=info.role,
                features=info.features,
                limits=info.limits,
            )
        self._state = state
        self._call_alarm.ring()
        if state != before or result.info is not None:
            self._changed()


def _is_cancelled() -> bool:
    """Whether the present task itself is to end."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _result_of(error: WorkerError) -> CheckResult:
    return CheckResult(error=error.kind, retry_after=error.retry_after, status=error.status)

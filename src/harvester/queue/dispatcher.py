"""Runs the queue beside the web server: plans, and keeps one `WorkerLoop` per worker.

    dispatcher = Dispatcher(database, workers, store, handler)
    dispatcher.start()          # in the running event loop, after the migration
    dispatcher.wake()           # from any thread, after a change
    await dispatcher.call(lambda client: client.job(job_id))    # one request, in its turn
    await dispatcher.stop()     # before the database is closed

It sleeps until a user or a worker changes something or a time comes that it has worked out. All
its database calls run in one thread of its own, never on the event loop and never in the threads
that serve the pages. A crash is logged, and everything starts again from the database.
"""

import asyncio
import contextlib
import functools
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import structlog
from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError

from harvester import disk
from harvester.db import Database, utcnow
from harvester.queue.ledger import Ledger
from harvester.queue.limits import RequestBudget, SiteGroup
from harvester.queue.models import Task, WorkerJob
from harvester.queue.scheduler import (
    BEHIND_PAGES,
    Scheduler,
    SiteBusyError,
    SiteVisit,
    WorkerBusyError,
)
from harvester.queue.store import QueueStore, ResultHandler, WaitReason, ignore_result
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.queue.worker_loop import CannotCallError, WorkerLoop
from harvester.workers.client import WorkerClient
from harvester.workers.service import WorkerService, WorkerView

AFTER_BATCHES: Final = 2.0  # seconds until the next round, so that small batches grow
AFTER_NOTHING: Final = 0.25  # seconds, so that many events make one round
RESTART: Final = 5.0  # seconds after a crash; doubled up to the next one
LONGEST_RESTART: Final = 60.0
ROUND_AGAIN: Final = 1.0  # seconds, once, after an error of the database such as a lock
WATCH_CLOCK: Final = 10.0  # seconds between two looks at it
ROOM_AGAIN: Final = timedelta(minutes=1)  # while the disk is full
TIDY_EVERY: Final = timedelta(hours=1)
_CHECK_COMES: Final = timedelta(minutes=1)  # after a call that failed

__all__ = [
    "AgreementOverError",
    "Dispatcher",
    "Needs",
    "NoWorkerError",
    "SiteBusyError",
    "SiteVisit",
    "WorkerBusyError",
]

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Overview:
    workers: list[WorkerView]
    abandoned: dict[int, int]  # jobs without a page in work, and their workers
    orphans: bool  # pages in work whose worker has been removed


@dataclass(frozen=True)
class Needs:
    """What a worker has to be able to do for a call."""

    contract: bool = False  # contract mode: an admin key and unblock mode
    browser: bool = False
    search: bool = False
    workers: frozenset[int] | None = None  # those that the source has chosen; None: all


class _ClockSetBackError(Exception):
    """Every moment that was worked out before lies too far ahead now."""


class NoWorkerError(Exception):
    """No worker can take the call now, and nothing has been sent."""

    def __init__(self, reason: WaitReason) -> None:
        super().__init__(reason)
        self.reason: WaitReason = reason


class AgreementOverError(NoWorkerError):
    """Contract mode was switched off while the call waited, and nothing has been sent. Whoever
    asks again does so by the rules of the website."""

    def __init__(self) -> None:
        super().__init__("no_ready_worker")


class Dispatcher:
    def __init__(
        self,
        database: Database,
        workers: WorkerService,
        store: QueueStore,
        handler: ResultHandler = ignore_result,
        *,
        now: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        has_room: disk.HasRoom = lambda: True,
    ) -> None:
        self._database = database
        self._has_room = has_room
        self._workers = workers
        self._store = store
        self._ledger = Ledger(database, handler, now)
        self._now = now
        self._sleep = sleep
        self._healthy = False
        self._disk_full = False  # it is well, but gives out no work
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._alarm = Alarm(now, sleep)
        self._changed_by_user = False
        self._set_back = timedelta()  # so far the clock has gone back since the last start
        self._stopping = False
        self._loops: dict[int, WorkerLoop] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._farewells: set[asyncio.Task[None]] = set()
        self._scheduler: Scheduler | None = None  # while it works
        # The single calls on their way to a website, in their order.
        self._visits: list[tuple[SiteGroup, object]] = []

    # For the server and the pages

    @property
    def healthy(self) -> bool:
        """Whether it runs and its last round went well. A full disk does not count: the pages
        are still served, and an admin needs them to make room."""
        return self._healthy and self._main is not None and not self._main.done()

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the dispatcher has been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dispatcher")
        self._main = asyncio.create_task(self._supervise(), name="dispatcher")

    def wake(self) -> None:
        """Look at runs and workers now. Safe from any thread; without effect unless it runs."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._on_wake)

    async def call[T](
        self,
        function: Callable[[WorkerClient], Awaitable[T]],
        *,
        needs: Needs = Needs(),
        worker_id: int | None = None,
        site: SiteVisit | None = None,
        behind: bool = False,
        agreement: int | None = None,
    ) -> T:
        """Run ``function``, which sends one request, at the worker ``worker_id``, or else at the
        one that ``pick`` finds. It waits until the budget of the worker has a request; for a
        named worker also until the end of a pause that it has asked for, which may take an hour.
        What the call says about the worker counts like every other one. Raises ``NoWorkerError``,
        or the ``WorkerError`` of the call. Only in the event loop of the dispatcher.

        ``site``: the call makes the worker visit this website. It then counts for the rate of
        the website and for its pages at once, as a page of a run does, but does not wait: while
        the website has no room, asked for a pause or has pages of a run waiting, it raises
        ``SiteBusyError``. Nor does it wait for the pause of a worker, and one that allows few
        requests spares only some for it while a run has pages for this worker, else
        ``WorkerBusyError``. ``behind``: a call that belongs to such a visit.

        ``agreement``: the call uses contract mode of this source. It may have waited for long, so
        the source is asked once more just before it is sent: ``AgreementOverError``."""
        if agreement is not None:
            function = self._if_agreed(function, agreement)
        while True:
            chosen = self.pick(needs).id if worker_id is None else worker_id
            loop = self._loops.get(chosen)
            if loop is None:
                raise NoWorkerError("no_ready_worker")
            try:
                if site is not None:
                    return await self._visit(loop, site, function)
                return await loop.call(function, patient=worker_id is not None, behind=behind)
            except CannotCallError:  # nothing is sent yet, so another one may take it
                if worker_id is not None:
                    raise NoWorkerError("no_ready_worker") from None

    def _if_agreed[T](
        self, function: Callable[[WorkerClient], Awaitable[T]], source_id: int
    ) -> Callable[[WorkerClient], Awaitable[T]]:
        async def checked(client: WorkerClient) -> T:
            if not await self._in_thread(self._store.has_agreement, source_id):
                raise AgreementOverError
            return await function(client)

        return checked

    async def _visit[T](
        self,
        loop: WorkerLoop,
        site: SiteVisit,
        function: Callable[[WorkerClient], Awaitable[T]],
    ) -> T:
        scheduler, group = self._scheduler, loop.view.group
        if scheduler is None or loop.view.version is None:
            # A round after its first good check tells which IP group the worker is of.
            raise NoWorkerError("no_ready_worker")

        async def look(*, take: bool) -> None:
            # Only those before it have a place that it may not take.
            before = sum(one[0] == mine[0] for one in self._visits[: self._visits.index(mine)])
            workers = [one.view for one in self._loops.values()]
            await self._in_thread(scheduler.visit, site, group, workers, before, take=take)

        async def visit(client: WorkerClient) -> T:
            await look(take=True)  # now, since the wait for the worker may have been long
            return await function(client)

        mine = ((site.host, group), object())
        self._visits.append(mine)  # at once: a round or another visit must not take the place
        try:
            await look(take=False)  # so that a busy website costs no request
            if loop.is_limited:
                harvest = await self._in_thread(scheduler.has_pages_for, loop.view)
                now = self._now()
                at = loop.begin_visit(now, harvest=harvest)
                if at > now:
                    raise WorkerBusyError(min(at, now + BEHIND_PAGES))
            return await loop.call(visit, patient=False, behind=True)
        finally:
            self._visits.remove(mine)
            self._alarm.ring()  # a page of a run may have the place

    async def passes_check(self, worker_id: int) -> bool:
        """After a call that failed without saying whose fault it was: whether the worker passes
        its next check, which comes soon."""
        began = self._now()
        while began <= self._now() < began + _CHECK_COMES:
            await self._sleep(1)
            loop = self._loops.get(worker_id)
            passed = False if loop is None else loop.was_checked_since(began)
            if passed is not None:
                return passed
        return False

    def pick(self, needs: Needs = Needs(), *, avoid: Collection[int] = ()) -> WorkerView:
        """The ready worker for a call that has the most free requests, or ``NoWorkerError``. Its
        reason is ``no_chosen_worker`` when only one that is not chosen could take the call."""
        if not self.healthy:  # what it knows of the workers is not complete
            raise NoWorkerError("no_ready_worker")
        if self._disk_full:
            raise NoWorkerError("disk_full")
        # What a worker can do is not known before its first good check.
        able = [loop for loop in self._loops.values() if loop.view.enabled]

        def require_chosen(loops: list[WorkerLoop]) -> list[WorkerLoop]:
            chosen = needs.workers
            found = [loop for loop in loops if chosen is None or loop.view.id in chosen]
            if not found:
                raise NoWorkerError("no_chosen_worker")
            return found

        steps: list[tuple[WaitReason, Callable[[WorkerView], bool]]] = [
            ("no_worker", lambda view: True),
            ("no_contract_worker", lambda view: view.can_unblock or not needs.contract),
            ("no_browser_worker", lambda view: view.features.browser or not needs.browser),
            ("no_search_worker", lambda view: view.features.search or not needs.search),
        ]
        for reason, fits in steps:
            able = [loop for loop in able if loop.view.version is None or fits(loop.view)]
            if not able:
                raise NoWorkerError(reason)
            require_chosen(able)
        now = self._now()
        ready = [loop for loop in able if loop.view.id not in avoid and loop.takes_calls(now)]
        if not ready:
            raise NoWorkerError("no_ready_worker")
        return max(require_chosen(ready), key=lambda loop: loop.call_order(now)).view

    def poll_seconds(self, worker_id: int) -> float:
        """How often to ask this worker for something that one waits for."""
        loop = self._loops.get(worker_id)
        return RequestBudget().call_seconds() if loop is None else loop.call_seconds

    def _on_wake(self) -> None:
        self._changed_by_user = True
        self._alarm.ring()

    async def stop(self, timeout: float = 8.0) -> None:  # noqa: ASYNC109
        """End within ``timeout`` seconds. Batches on their way get half of it to be answered,
        so that their job ids are known; the jobs stay at the workers for the next start."""
        main, self._main = self._main, None
        if main is None or self._executor is None:
            return
        self._healthy, self._stopping = False, True
        try:
            async with asyncio.timeout(timeout):
                batches = {task for loop in self._loops.values() for task in loop.batches}
                if batches:
                    await asyncio.wait(batches, timeout=timeout / 2)
                main.cancel()
                await asyncio.wait([main])
                # A transaction that has begun is finished, and nothing new begins.
                await self._in_thread(lambda: None)
        except TimeoutError:
            main.cancel()
            _log.error("dispatcher_stop_too_slow")
            return
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)
        _log.info("dispatcher_stopped")

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, functools.partial(function, *args, **kwargs)
        )

    # The work

    async def _supervise(self) -> None:
        pause = RESTART
        while True:
            began = self._now()
            try:
                await self._work()
            except _ClockSetBackError:
                seconds = round(self._set_back.total_seconds())
                _log.warning("clock_set_back", seconds=seconds)
                continue
            except Exception as error:
                full = disk.is_full_error(error)
                self._healthy = full and not self._stopping
                self._note_disk(full=full)
                if self._now() - began > timedelta(seconds=LONGEST_RESTART):
                    pause = RESTART  # it ran for a while
                _log.exception("dispatcher_crashed", restart_seconds=pause)
            await self._sleep(pause)
            pause = min(2 * pause, LONGEST_RESTART)

    async def _work(self) -> None:
        """Everything from the state in the database, until a crash or a stop, or until the clock
        is set back."""
        watch = asyncio.create_task(self._watch_clock())
        try:
            set_back = self._set_back
            back = await self._in_thread(self._ledger.recover, set_back)
            self._set_back -= set_back
            counts = await self._in_thread(self._store.counts)
            _log.info(
                "dispatcher_started", given_back=back, queued=counts["queued"], sent=counts["sent"]
            )
            scheduler = Scheduler(self._database, self._now)
            await self._in_thread(lambda: scheduler.restore(self._workers.list_workers()))
            self._scheduler = scheduler
            tidy_at = self._now()
            while True:
                if self._set_back:
                    raise _ClockSetBackError
                if self._now() >= tidy_at:
                    await self._tidy()
                    tidy_at = self._now() + TIDY_EVERY
                next_at, pause = await self._round_or_again(scheduler)
                self._healthy = not self._stopping
                await self._sleep(pause)
                await self._alarm.wait_until(tidy_at if next_at is None else min(next_at, tidy_at))
        finally:
            watch.cancel()
            self._scheduler = None
            await self._end_loops()

    async def _watch_clock(self) -> None:
        """Notice a clock that is set back. Every wait would last until it has caught up."""
        while True:
            before = self._now()
            await self._sleep(WATCH_CLOCK)
            after = self._now()
            if after < before:
                self._set_back += before + timedelta(seconds=WATCH_CLOCK) - after
                self._alarm.ring()

    async def _tidy(self) -> None:
        try:
            jobs, pauses = await self._in_thread(self._ledger.tidy)
        except SQLAlchemyError:  # nothing depends on it, and there is a next time
            _log.exception("queue_not_tidied")
        else:
            _log.info("queue_tidied", jobs=jobs, site_pauses=pauses)

    async def _round_or_again(self, scheduler: Scheduler) -> tuple[datetime | None, float]:
        """A round that fails has changed nothing, or what the next one finds again."""
        try:
            return await self._round(scheduler)
        except SQLAlchemyError as error:
            if disk.is_full_error(error):
                self._changed_by_user = True
                return self._wait_for_room()
            _log.warning("round_failed", exc_info=True)
        await self._sleep(ROUND_AGAIN)
        self._changed_by_user = True  # what the first one may have missed
        return await self._round(scheduler)

    async def _round(self, scheduler: Scheduler) -> tuple[datetime | None, float]:
        """Look at workers and jobs, and send what may go out. Returns when to look again unless
        something happens before, and the least pause until then."""
        by_user, self._changed_by_user = self._changed_by_user, False
        seen = await self._in_thread(self._look)
        self._keep_loops(seen.workers, check=by_user)
        if seen.abandoned:
            await self._in_thread(self._ledger.give_back, seen.abandoned.keys())
            for loop in self._loops.values():
                loop.drop(set(seen.abandoned))
        if seen.orphans:
            await self._in_thread(self._ledger.give_back_orphans)

        if not await self._in_thread(self._has_room):
            return self._wait_for_room()
        self._note_disk(full=False)
        now = self._now()
        free = {one: at for one, loop in self._loops.items() if (at := loop.ready_at(now))}
        later = [at for at in free.values() if at > now]
        ready = {one for one, at in free.items() if at <= now}
        if not ready or self._stopping:
            return min(later, default=None), AFTER_NOTHING
        offers = {one: self._loops[one].offer(now) for one in ready}
        try:
            result = await self._in_thread(
                scheduler.round,
                seen.workers,
                ready,
                offers,
                Counter(key for key, _ in self._visits),
            )
            if self._stopping:  # the next start gives them back
                return None, AFTER_NOTHING
            for batch in result.batches:
                self._loops[batch.worker_id].submit(batch)
        finally:
            for one in ready:
                self._loops[one].settle()
        times = later if result.next_at is None else [*later, result.next_at]
        return min(times, default=None), AFTER_BATCHES if result.batches else AFTER_NOTHING

    def _wait_for_room(self) -> tuple[datetime | None, float]:
        """Send nothing that could not be kept. What the workers have done stays there for a day,
        and is taken over as long as the database can store it."""
        self._note_disk(full=True)
        return self._now() + ROOM_AGAIN, AFTER_NOTHING

    def _note_disk(self, *, full: bool) -> None:
        if full and not self._disk_full:
            _log.warning("queue_disk_full", again_in_seconds=ROOM_AGAIN.total_seconds())
        elif self._disk_full and not full:
            _log.info("queue_goes_on")
        self._disk_full = full

    def _look(self) -> _Overview:
        workers = self._workers.list_workers()
        with self._database.read() as session:
            in_work = exists().where(Task.job_row_id == WorkerJob.id, Task.state == "sent")
            abandoned = session.execute(
                select(WorkerJob.id, WorkerJob.worker_id).where(
                    WorkerJob.closed_at.is_(None), WorkerJob.job_id.is_not(None), ~in_work
                )
            )
            orphan = select(Task.id).where(Task.state == "sent", Task.job_row_id.is_(None))
            return _Overview(
                workers,
                {row.id: row.worker_id for row in abandoned},
                session.scalar(orphan.limit(1)) is not None,
            )

    # One loop per worker

    def _keep_loops(self, views: list[WorkerView], *, check: bool) -> None:
        """A loop for every worker, none for a removed one."""
        present = {view.id for view in views}
        for worker_id in self._loops.keys() - present:
            loop, task = self._loops.pop(worker_id), self._tasks.pop(worker_id)
            farewell = asyncio.create_task(_end(loop, task, removed=True))
            self._farewells.add(farewell)
            farewell.add_done_callback(self._farewells.discard)
        for view in views:
            known = self._loops.get(view.id)
            if known is not None:
                known.update(view, check=check)
                continue
            loop = WorkerLoop(
                view,
                self._workers,
                self._ledger,
                self._in_thread,
                self._alarm.ring,
                now=self._now,
                sleep=self._sleep,
            )
            self._loops[view.id] = loop
            self._tasks[view.id] = asyncio.create_task(loop.run(), name=f"worker-{view.id}")

    async def _end_loops(self) -> None:
        for farewell in self._farewells:
            farewell.cancel()
        ends = [_end(loop, self._tasks[one]) for one, loop in self._loops.items()]
        self._loops, self._tasks = {}, {}
        await asyncio.gather(*ends, *self._farewells, return_exceptions=True)


async def _end(loop: WorkerLoop, task: asyncio.Task[None], *, removed: bool = False) -> None:
    task.cancel()
    await asyncio.wait([task])
    await loop.close(removed=removed)

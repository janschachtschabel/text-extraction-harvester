"""Runs the queue beside the web server: plans, and keeps one `WorkerLoop` per worker.

    dispatcher = Dispatcher(database, workers, store, handler)
    dispatcher.start()          # in the running event loop, after the migration
    dispatcher.wake()           # from any thread, after a change
    await dispatcher.stop()     # before the database is closed

It sleeps until a user or a worker changes something or a time comes that it has worked out. All
its database calls run in one thread of its own, never on the event loop and never in the threads
that serve the pages. A crash is logged, and everything starts again from the database.
"""

import asyncio
import contextlib
import functools
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import structlog
from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError

from harvester.db import Database, utcnow
from harvester.queue.ledger import Ledger
from harvester.queue.models import Task, WorkerJob
from harvester.queue.scheduler import Scheduler
from harvester.queue.store import QueueStore, ResultHandler, ignore_result
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.queue.worker_loop import WorkerLoop
from harvester.workers.service import WorkerService, WorkerView

AFTER_BATCHES: Final = 2.0  # seconds until the next round, so that small batches grow
AFTER_NOTHING: Final = 0.25  # seconds, so that many events make one round
RESTART: Final = 5.0  # seconds after a crash; doubled up to the next one
LONGEST_RESTART: Final = 60.0
ROUND_AGAIN: Final = 1.0  # seconds, once, after an error of the database such as a lock
TIDY_EVERY: Final = timedelta(hours=1)

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Overview:
    workers: list[WorkerView]
    abandoned: dict[int, int]  # jobs without a page in work, and their workers
    orphans: bool  # pages in work whose worker has been removed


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
    ) -> None:
        self._database = database
        self._workers = workers
        self._store = store
        self._ledger = Ledger(database, handler, now)
        self._now = now
        self._sleep = sleep
        self._healthy = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._alarm = Alarm(now, sleep)
        self._changed_by_user = False
        self._stopping = False
        self._loops: dict[int, WorkerLoop] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._farewells: set[asyncio.Task[None]] = set()

    # For the server and the pages

    @property
    def healthy(self) -> bool:
        """Whether it runs and its last round went well."""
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
            except Exception:
                self._healthy = False
                if self._now() - began > timedelta(seconds=LONGEST_RESTART):
                    pause = RESTART  # it ran for a while
                _log.exception("dispatcher_crashed", restart_seconds=pause)
            await self._sleep(pause)
            pause = min(2 * pause, LONGEST_RESTART)

    async def _work(self) -> None:
        """Everything from the state in the database, until a crash or a stop."""
        try:
            back = await self._in_thread(self._ledger.recover)
            counts = await self._in_thread(self._store.counts)
            _log.info(
                "dispatcher_started", given_back=back, queued=counts["queued"], sent=counts["sent"]
            )
            scheduler = Scheduler(self._database, self._now)
            await self._in_thread(lambda: scheduler.restore(self._workers.list_workers()))
            tidy_at = self._now()
            while True:
                if self._now() >= tidy_at:
                    await self._tidy()
                    tidy_at = self._now() + TIDY_EVERY
                next_at, pause = await self._round_or_again(scheduler)
                self._healthy = not self._stopping
                await self._sleep(pause)
                await self._alarm.wait_until(tidy_at if next_at is None else min(next_at, tidy_at))
        finally:
            await self._end_loops()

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
        except SQLAlchemyError:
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

        now = self._now()
        free = {one: at for one, loop in self._loops.items() if (at := loop.ready_at(now))}
        later = [at for at in free.values() if at > now]
        ready = {one for one, at in free.items() if at <= now}
        if not ready or self._stopping:
            return min(later, default=None), AFTER_NOTHING
        offers = {one: self._loops[one].offer(now) for one in ready}
        try:
            result = await self._in_thread(scheduler.round, seen.workers, ready, offers)
            if self._stopping:  # the next start gives them back
                return None, AFTER_NOTHING
            for batch in result.batches:
                self._loops[batch.worker_id].submit(batch)
        finally:
            for one in ready:
                self._loops[one].settle()
        times = later if result.next_at is None else [*later, result.next_at]
        return min(times, default=None), AFTER_BATCHES if result.batches else AFTER_NOTHING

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

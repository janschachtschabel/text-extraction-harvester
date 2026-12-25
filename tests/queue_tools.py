"""What the tests of the queue share: runs, workers, results, and a clock that runs faster."""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from heapq import heappop, heappush
from itertools import count
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from fakes.worker import FakeWorker
from harvester.db import Database
from harvester.llm.client import LlmClient
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.models import Task
from harvester.queue.store import QueueStore, ResultHandler, ignore_result
from harvester.secrets import SecretBox
from harvester.workers.client import (
    ExtractOptions,
    PageData,
    PageError,
    PageResult,
    WorkerClient,
    WorkerFeatures,
    WorkerInfo,
    WorkerLimits,
)
from harvester.workers.service import CheckResult, WorkerService, WorkerView
from speed import WAIT

OPTIONS: Final = ExtractOptions()
START: Final = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)


def urls(count: int, host: str = "example.org", start: int = 0) -> list[str]:
    return [f"https://{host}/{n}" for n in range(start, start + count)]


def page_data(**changes: Any) -> PageData:
    values: dict[str, Any] = {
        "final_url": None,
        "upstream_status": 200,
        "content_type": "text/html",
        "mode_used": "fast",
        "language": "en",
        "word_count": 1,
        "title": "Title",
        "content": "Text",
        "metadata": None,
        "links": None,
        "warnings": (),
    }
    return PageData(**(values | changes))


def good(status: str = "success") -> PageResult:
    return PageResult.model_validate({"status": status, "data": page_data()})


def bad(
    code: str = "timeout",
    *,
    retryable: bool = True,
    upstream_status: int | None = None,
    retry_after: float | None = None,
) -> PageResult:
    details = None if retry_after is None else ({"retry_after_seconds": retry_after},)
    return PageResult(
        status="failed",
        data=page_data(upstream_status=upstream_status, content=None),
        error=PageError(code=code, message=f"{code}.", retryable=retryable, details=details),
    )


def ready_worker(
    workers: WorkerService,
    name: str = "One",
    *,
    role: str = "admin",
    unblock: bool = True,
    browser: bool = True,
    rate_limit: int | None = None,
    **changes: Any,
) -> WorkerView:
    """A worker that has just been checked; nothing listens at its address."""
    view = workers.add(name, f"https://{name.lower()}.invalid", "key", **changes)
    info = WorkerInfo(
        version="0.1.17",
        role="admin" if role == "admin" else "user",
        features=WorkerFeatures(jobs=True, unblock=unblock, browser=browser),
        limits=WorkerLimits(rate_limit_per_minute=rate_limit),
    )
    workers.record_check(view.id, CheckResult(info=info, address=f"192.0.2.{view.id}"))
    (found,) = (one for one in workers.list_workers() if one.id == view.id)
    return found


def tasks_of(database: Database, run_id: int | None = None) -> list[Task]:
    with database.read() as session:
        query = select(Task).order_by(Task.id)
        return list(
            session.scalars(query if run_id is None else query.where(Task.run_id == run_id))
        )


class FastTime:
    """A clock that runs ``scale`` times as fast as the real one, and the sleep that fits it."""

    def __init__(self, scale: float) -> None:
        self.scale = scale
        self.set_back = timedelta()  # what someone has turned the clock back by
        self._began = time.monotonic()

    def __call__(self) -> datetime:
        passed = timedelta(seconds=(time.monotonic() - self._began) * self.scale)
        return START + passed - self.set_back

    def timestamp(self) -> float:
        return self().timestamp()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds / self.scale)

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Nothing to prepare, other than for `SimulatedTime`."""
        yield


class SimulatedTime:
    """A clock that stands still while anything is at work, and else jumps to the end of the next
    sleep. So neither the computer nor what runs beside the test has a part in what it shows:
    work takes no time, and a day of waiting takes a moment. Only within ``running``."""

    def __init__(self) -> None:
        self._now = START
        self._sleeps: list[tuple[datetime, int, asyncio.Future[None]]] = []
        self._number = count()
        self._at_work = 0  # calls to a worker or a language model, and functions in a thread
        self._stands = False

    def __call__(self) -> datetime:
        return self._now

    def timestamp(self) -> float:
        return self._now.timestamp()

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:  # no wait at all, also while something is at work
            await asyncio.sleep(0)
            return
        end = asyncio.get_running_loop().create_future()
        moment = self._now + timedelta(seconds=seconds)
        heappush(self._sleeps, (moment, next(self._number), end))
        await end

    async def settle(self) -> None:
        """Let what is at work end, unless it takes long: what the database says already, the
        service may only learn when its thread is back. Meanwhile the clock stands still."""
        self._stands = True
        end = time.monotonic() + 0.3
        while self._at_work and time.monotonic() < end:  # noqa: ASYNC110
            await asyncio.sleep(0.001)
        for _ in range(5):
            await asyncio.sleep(0)
        self._stands = False

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        loop: Any = asyncio.get_running_loop()
        in_thread, send, ask = loop.run_in_executor, WorkerClient._exchange, LlmClient.complete

        def counted(*given: Any) -> Any:
            self._at_work += 1
            work = in_thread(*given)
            work.add_done_callback(self._done)
            return work

        def at_work(call: Callable[..., Any]) -> Any:
            async def counting(*given: Any, **named: Any) -> Any:
                self._at_work += 1
                try:
                    return await call(*given, **named)
                finally:
                    self._done()

            return counting

        loop.run_in_executor = counted
        WorkerClient._exchange = at_work(send)  # type: ignore[method-assign]
        LlmClient.complete = at_work(ask)  # type: ignore[method-assign]
        jumps = asyncio.create_task(self._jump(loop))
        try:
            yield
        finally:
            jumps.cancel()
            loop.run_in_executor = in_thread
            WorkerClient._exchange = send  # type: ignore[method-assign]
            LlmClient.complete = ask  # type: ignore[method-assign]

    def _done(self, _: object = None) -> None:
        self._at_work -= 1

    async def _jump(self, loop: Any) -> None:
        while True:
            await asyncio.sleep(0)
            if self._at_work or self._stands:
                await asyncio.sleep(0.0002)
            elif not loop._ready and self._sleeps:  # nobody has anything left to do now
                moment, _, end = heappop(self._sleeps)
                if not end.done():  # else nobody waits for it any more
                    self._now = max(self._now, moment)
                    end.set_result(None)


class Harness:
    """A dispatcher on a fast clock, with real HTTP to fake workers."""

    def __init__(
        self,
        database: Database,
        secrets: SecretBox,
        *,
        scale: float = 90,
        handler: ResultHandler = ignore_result,
        simulated: bool = False,
    ) -> None:
        self.time = SimulatedTime() if simulated else FastTime(scale)
        self.database = database
        self.workers = WorkerService(database, secrets, self.time)
        self.store = QueueStore(database, self.time)
        self.handler = handler
        self.dispatcher = self._dispatcher()

    def _dispatcher(self) -> Dispatcher:
        return Dispatcher(
            self.database,
            self.workers,
            self.store,
            self.handler,
            now=self.time,
            sleep=self.time.sleep,
        )

    def fake(self, **changes: Any) -> FakeWorker:
        """A fake worker on the same clock; use it as a context manager."""
        return FakeWorker(clock=self.time.timestamp, **changes)

    def register(self, fake: FakeWorker, name: str = "One", **changes: Any) -> int:
        return self.workers.add(name, fake.url, fake.key, **changes).id

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Run the dispatcher; the next time begins like a new process."""
        async with self.time.running():
            self.dispatcher = self._dispatcher()
            self.dispatcher.start()
            try:
                yield
            finally:
                await self.dispatcher.stop()

    async def until(self, condition: Callable[[], object], seconds: float | None = None) -> None:
        """Wait until ``condition`` holds: at most `WAIT` real seconds, or two hours of a simulated
        clock."""
        if isinstance(self.time, SimulatedTime):
            deadline = self.time.timestamp() + (seconds or 7200)
            while not condition():
                assert self.time.timestamp() < deadline, f"not in time: {self.summary()}"
                # Also while the clock stands still, as something is at work.
                pause = asyncio.create_task(self.time.sleep(0.5))
                while not pause.done() and not condition():
                    await asyncio.wait([pause], timeout=0.005)
                pause.cancel()
                await self.time.settle()
            return
        end = time.monotonic() + (seconds or WAIT)
        # To a bool in the thread: the empty list that it looks at may be filled a moment later.
        while not await asyncio.to_thread(lambda: bool(condition())):
            assert time.monotonic() < end, f"it did not happen in time: {self.summary()}"
            await asyncio.sleep(0.005)

    async def simulate_until(self, condition: Callable[[], object], seconds: float) -> None:
        """Wait until ``condition`` holds, at most so many seconds of the simulated clock."""
        deadline = self.time.timestamp() + seconds
        while not condition():
            assert self.time.timestamp() < deadline, f"not in time: {self.summary()}"
            await self.time.sleep(0.5)

    async def passes(self, seconds: float) -> None:
        """Let time pass, in seconds of the harness's clock."""
        await self.time.sleep(seconds)

    def summary(self) -> str:
        states = [(view.name, view.state, view.last_error) for view in self.workers.list_workers()]
        return f"{self.store.counts()} {states}"

    def state(self, name: str = "One") -> str:
        (view,) = (one for one in self.workers.list_workers() if one.name == name)
        return view.state

    def finished(self, *run_ids: int) -> bool:
        return all(
            view.state == "finished"
            for run_id in run_ids
            for view in self.store.runs(run_id=run_id)
        )

    def counts(self, run_id: int) -> dict[str, int]:
        """The counters of a run that are not 0."""
        (view,) = self.store.runs(run_id=run_id)
        return {state: count for state, count in view.counts.items() if count}


class Recorder:
    """A result handler that remembers its calls."""

    def __init__(self, broken: Sequence[str] = ()) -> None:
        self.calls: list[tuple[str, str]] = []
        self.broken = broken

    def __call__(self, session: Session, task: Task, result: PageResult) -> None:
        if task.url in self.broken:
            raise RuntimeError("the disk is full")
        self.calls.append((task.url, task.state))

"""Takes the screenshots that wait, one worker call after the other.

    runner = PreviewRunner(previews, dispatcher)
    runner.start()          # in the event loop of the dispatcher, after it
    runner.sweep_soon()     # from any thread, after records have been removed
    await runner.stop()     # before the dispatcher is stopped

The queue of harvest pages goes first: a website gets a screenshot only while no page of it waits,
and within its rate (`Dispatcher.call` with ``site``). A worker takes at most two at once. What
cannot be tried now, since the website or the workers have no room, is set aside for a moment and
costs no attempt; the others go on. All database and file work runs in one thread of its own.
"""

import asyncio
import contextlib
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from typing import Final

import structlog
from sqlalchemy.exc import SQLAlchemyError

from harvester.db import utcnow
from harvester.previews.service import DiskFullError, PreviewService, Shot
from harvester.queue.dispatcher import (
    Dispatcher,
    Needs,
    NoWorkerError,
    SiteBusyError,
    SiteVisit,
)
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.workers.client import ScreenshotFile, ScreenshotResult, WorkerClient
from harvester.workers.errors import WorkerError
from harvester.workers.service import WorkerView

AT_ONCE: Final = 2  # per worker
SWEEP_EVERY: Final = timedelta(days=1)
NO_PICTURE: Final = "no_picture"
_NEVER_AGAIN: Final = "bot_protection"  # as in the queue
_LOOK_EVERY: Final = 1.0  # seconds; a run stores records without a word to this service
_LOOK_AGAIN: Final = timedelta(seconds=5)  # for a worker
_TRY_AGAIN: Final = timedelta(seconds=60)  # after an error, such as a full disk
_WINDOW: Final = 40  # pages of a source to choose from

_log = structlog.get_logger(__name__)


class PreviewRunner:
    def __init__(
        self,
        previews: PreviewService,
        dispatcher: Dispatcher,
        *,
        now: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._previews = previews
        self._dispatcher = dispatcher
        self._now = now
        self._sleep = sleep
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._tasks: dict[int, asyncio.Task[None]] = {}  # by record
        self._ended: set[int] = set()  # records whose task has ended since the last look
        self._at_work: Counter[int] = Counter()  # by worker
        self._after: dict[int, int] = {}  # of a source, the last record that was looked at
        # When to try again: a website at a worker, or a record.
        self._sites: dict[tuple[str, int], datetime] = {}
        self._records: dict[int, datetime] = {}
        self._sweep_at = datetime.min.replace(tzinfo=now().tzinfo)
        self._sweep_asked = False
        self._rests_until = self._sweep_at  # nothing begins before

    # For the server

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the previews have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="previews")
        self._main = asyncio.create_task(self._supervise(), name="previews")

    async def stop(self) -> None:
        """End at once. What is not done waits for the next start."""
        main, self._main = self._main, None
        if main is None or self._executor is None:
            return
        tasks = [main, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # A picture whose storing has begun is stored, and nothing new begins.
        await self._in_thread(lambda: None)
        self._executor.shutdown(wait=False, cancel_futures=True)

    # For the pages, from any thread

    def wake(self) -> None:
        """Look for pages that wait now and not only in a second."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    def sweep_soon(self) -> None:
        """Remove the files of the records that are gone."""
        self._sweep_asked = True
        self.wake()

    # The work

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, partial(function, *args, **kwargs)
        )

    async def _supervise(self) -> None:
        while True:
            try:
                await self._round()
            except Exception:  # such as a lock of the database
                _log.exception("previews_failed", again_in_seconds=_TRY_AGAIN.total_seconds())
                self._rests_until = self._now() + _TRY_AGAIN
            await self._alarm.wait_until(self._now() + timedelta(seconds=_LOOK_EVERY))

    async def _round(self) -> None:
        now = self._now()
        if self._sweep_asked or now >= self._sweep_at:
            self._sweep_asked, self._sweep_at = False, now + SWEEP_EVERY
            await self._in_thread(self._previews.sweep)
        if now < self._rests_until:
            return
        self._sites = {one: until for one, until in self._sites.items() if until > now}
        self._records = {one: until for one, until in self._records.items() if until > now}
        self._ended.clear()
        shots = await self._in_thread(self._previews.waiting, self._after, _WINDOW)
        if not shots:
            self._after = {}
            return
        if await self._in_thread(self._previews.is_disk_full):
            _log.warning("previews_disk_full", again_in_seconds=_TRY_AGAIN.total_seconds())
            self._rests_until = self._now() + _TRY_AGAIN
            return
        if self._now() >= self._rests_until:  # a task may have met a full disk meanwhile
            self._begin_some(shots)

    def _begin_some(self, shots: list[Shot]) -> None:
        """Begin with those that a worker and their website may have room for. Of a source where
        nothing goes on, the next look goes to the pages behind these, and from the last ones to
        the first."""
        blocked: set[tuple[str, bool]] = set()  # no worker has room for this website
        looked = Counter(shot.source_id for shot in shots)
        after = {
            shot.source_id: shot.record_id for shot in shots if looked[shot.source_id] == _WINDOW
        }
        before = self._after
        for shot in shots:
            if shot.record_id in self._tasks or shot.record_id in self._ended:  # `shots` is older
                after[shot.source_id] = before.get(shot.source_id, 0)
                continue
            if shot.record_id in self._records or (shot.host, shot.contract) in blocked:
                continue
            view = self._worker_for(shot)
            if view is None:
                blocked.add((shot.host, shot.contract))
                continue
            after[shot.source_id] = before.get(shot.source_id, 0)
            self._begin(shot, view)
        self._after = after

    def _worker_for(self, shot: Shot) -> WorkerView | None:
        now = self._now()
        avoid = {worker for worker, count in self._at_work.items() if count >= AT_ONCE}
        avoid |= {
            worker
            for (host, worker), until in self._sites.items()
            if host == shot.host and until > now
        }
        try:
            return self._dispatcher.pick(_needs(shot), avoid=avoid)
        except NoWorkerError:
            return None

    def _begin(self, shot: Shot, view: WorkerView) -> None:
        async def run() -> None:
            try:
                await self._take(shot, view)
            except DiskFullError:
                _log.warning("previews_disk_full", again_in_seconds=_TRY_AGAIN.total_seconds())
                self._rests_until = self._now() + _TRY_AGAIN
            except Exception as error:
                # The database may be locked; anything else could go on for ever with this page.
                _log.exception("preview_failed", record_id=shot.record_id)
                self._records[shot.record_id] = self._now() + _TRY_AGAIN
                if not isinstance(error, SQLAlchemyError):
                    with contextlib.suppress(SQLAlchemyError):
                        await self._in_thread(
                            self._previews.fail, shot, "internal_error", again=True
                        )

        def ended(_: asyncio.Task[None]) -> None:
            del self._tasks[shot.record_id]
            self._ended.add(shot.record_id)
            self._at_work[view.id] -= 1
            self._alarm.ring()

        self._at_work[view.id] += 1
        task = asyncio.create_task(run(), name=f"preview-{shot.record_id}")
        self._tasks[shot.record_id] = task
        task.add_done_callback(ended)

    # One screenshot

    async def _take(self, shot: Shot, view: WorkerView) -> None:
        began = time.monotonic()
        sent_at = self._now()

        async def shoot(client: WorkerClient) -> ScreenshotResult:
            nonlocal sent_at
            sent_at = self._now()  # it may have waited for the budget of the worker
            enforce = view.features.compliance_choice
            return await client.screenshot(shot.url, contract=shot.contract, enforce=enforce)

        try:
            result = await self._dispatcher.call(
                shoot,
                worker_id=view.id,
                site=SiteVisit(shot.host, shot.limit),
            )
        except SiteBusyError as busy:
            self._sites[shot.host, view.id] = busy.until
            return
        except NoWorkerError:
            self._records[shot.record_id] = self._now() + _LOOK_AGAIN
            return
        except WorkerError as error:
            await self._worker_failed(shot, error)
            return
        # Another one there may begin now, if only their number held it back.
        self._sites.pop((shot.host, view.id), None)
        await self._in_thread(self._previews.note_visit, shot, sent_at, result)
        file = None if result.data is None else result.data.screenshot
        if result.status == "failed" or file is None:
            await self._page_failed(shot, result)
            return
        content = await self._fetch(shot, view, file)
        if content is not None:
            await self._in_thread(self._previews.keep, shot, content)
            _log.info(
                "preview_taken",
                record_id=shot.record_id,
                source_id=shot.source_id,
                worker_id=view.id,
                bytes=len(content),
                duration_ms=round((time.monotonic() - began) * 1000),
            )

    async def _fetch(self, shot: Shot, view: WorkerView, file: ScreenshotFile) -> bytes | None:
        """The picture, which only this worker has; it waits for the budget of the worker."""
        while True:
            try:
                return await self._dispatcher.call(
                    lambda client: client.picture(file), worker_id=view.id
                )
            except NoWorkerError:
                self._records[shot.record_id] = self._now() + _LOOK_AGAIN
                return None
            except WorkerError as error:
                if error.kind != "limited":  # else the next call waits for the end of the pause
                    await self._worker_failed(shot, error)
                    return None

    async def _worker_failed(self, shot: Shot, error: WorkerError) -> None:
        if error.kind == "limited":  # nothing was done, and the worker takes no calls for a while
            self._records[shot.record_id] = self._now() + _LOOK_AGAIN
            return
        await self._fail(shot, f"worker_{error.kind}", again=error.kind != "refused")

    async def _page_failed(self, shot: Shot, result: ScreenshotResult) -> None:
        code = result.error_code or NO_PICTURE
        again = result.error is not None and result.error.retryable and code != _NEVER_AGAIN
        await self._fail(shot, code, again=again)

    async def _fail(self, shot: Shot, code: str, *, again: bool) -> None:
        _log.info("preview_not_taken", record_id=shot.record_id, code=code)
        await self._in_thread(self._previews.fail, shot, code, again=again)


def _needs(shot: Shot) -> Needs:
    return Needs(contract=shot.contract, browser=True)

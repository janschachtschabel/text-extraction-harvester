"""Finds the pages of websites: a site structure at a worker, then the overview pages. And the
hits of search orders: one question per term and page of results.

    service = DiscoveryService(database, sources, dispatcher)
    service.start()                 # in the event loop of the dispatcher, after it
    service.begin(source_id, by)    # from any thread, as are `cancel` and `latest`
    await service.stop()            # before the dispatcher is stopped

One task looks after all discoveries that are not over; each of them is a task below it, so that
one that waits does not hold up the others. A worker has at most one at a time: it takes the job
slot that the batches leave free. All database work runs in one thread of its own.

After a restart the job is read again from its beginning, whose id is in the table, and so are the
overview pages, since the best title of a page depends on everything that was found. The job is
deleted once the discovery is over, whatever way it ended; until then the row keeps its id.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from itertools import takewhile
from typing import Any, Final, Literal, cast

import structlog
from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session, aliased

from harvester import disk
from harvester.db import Database, utcnow
from harvester.queue.dispatcher import Dispatcher, Needs, NoWorkerError
from harvester.queue.jobs import STALLED
from harvester.queue.store import WaitReason
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.sources.errors import SourceBusyError, SourceNotFoundError
from harvester.sources.hits import Hits, range_of
from harvester.sources.models import Discovery, Page, Source
from harvester.sources.search import MOST_PAGES, SearchOrder
from harvester.sources.service import FoundPage, SourceService, prepare
from harvester.sources.site import Collector, crawl_start
from harvester.workers.client import (
    ExtractOptions,
    JobPage,
    Mode,
    PageResult,
    Scope,
    SearchData,
    SearchHit,
    SearchResult,
    SiteOptions,
    WorkerClient,
    search_payload,
)
from harvester.workers.errors import WorkerError
from harvester.workers.service import WorkerView

type DiscoveryState = Literal["waiting", "running", "finished", "failed", "cancelled"]
type DiscoveryStage = Literal["site", "overview", "search"]
# Why a discovery waits. The last one: the workers that could do it are busy with others.
type DiscoveryWait = WaitReason | Literal["other_discovery"]

GONE: Final = timedelta(minutes=2)  # that a worker does not answer, until the job is given up
LOWERED_PAGES: Final = 1000  # what every worker allows, unless its operator has changed it
LOWERED_DEPTH: Final = 5
WORKER_LOST: Final = "worker_lost"
PAGE_LIMIT: Final = "page_limit_reached"  # the source has as many pages as it may have
LIMITS_LOWERED: Final = "limits_lowered"  # to what the worker allows
FEW_FOUND: Final = "few_pages_found"  # of those that were known
TERM_FAILED: Final = "term_failed"  # one term of a search order has brought no answer
ENGINES_FAILED: Final = "engines_failed"  # some hits may be missing
MORE_HITS: Final = "most_new_reached"
BETWEEN_SEARCHES: Final = timedelta(seconds=2)  # all orders together: workers ask search engines
_ATTEMPTS: Final = 2  # to get a job to its end, to read an overview page, and to ask for a term
_REFUSED_ORDERS: Final = 10  # until no worker is asked any more
_HITS: Final = 50  # on a page of results, unless the worker allows less
_LOOK_AGAIN: Final = 5.0  # seconds, after a failure or without a worker
_CRASHES: Final = 3  # of one discovery in a row
_SENDING: Final = 2.0  # seconds that the order for a job gets to be answered when it all ends
_CHUNK: Final = 1000  # pages in one transaction
# Seconds after each. SQLite has no queue for writers: one that waits looks again only every
# 0.1 s, and would never find the moment between two transactions without a gap.
_PAUSE: Final = 0.1
_OPEN: Final = ("waiting", "running")

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class DiscoveryView:
    id: int
    source_id: int
    worker_id: int | None
    state: DiscoveryState
    stage: DiscoveryStage
    done: int  # items of the job, or overview pages, that were read, and how many are known
    total: int
    waits: DiscoveryWait | None  # only while ``state`` is "waiting"
    found: int  # pages of the website, new or not
    added: int  # new ones among them
    outside: int  # addresses that are not on this website, or do not fit the search order
    blocked: int  # and because of robots.txt or a reservation of rights
    missing: int  # known pages that a finished discovery has not seen
    is_complete: bool  # so that a page that two of them in a row have not seen is gone
    error_code: str | None
    warnings: Sequence[str]  # codes
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class _Order:
    """A discovery that is not over, with what it needs of its source."""

    id: int
    source_id: int
    search: SearchOrder | None  # else it is a website
    created_at: datetime
    has_more: bool  # the search before this one left hits behind
    start_url: str
    overview_urls: tuple[str, ...]
    scope: Scope
    mode: Mode
    contract: bool
    max_pages: int
    depth: int
    worker_id: int | None
    job_id: str | None
    attempt: int  # the number of the job, from 1
    # The job was begun in contract mode, which the source does not have any more.
    is_stale: bool

    @property
    def is_sitemap(self) -> bool:
        return crawl_start(self.start_url) != self.start_url


@dataclass(frozen=True)
class _Work:
    orders: list[_Order]
    leftovers: dict[int, tuple[int | None, str]]  # jobs to delete: discovery, worker and id


class _OverError(Exception):
    """The discovery has been cancelled."""


class _FailedError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DiscoveryService:
    def __init__(
        self,
        database: Database,
        sources: SourceService,
        dispatcher: Dispatcher,
        *,
        now: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._database = database
        self._sources = sources
        self._dispatcher = dispatcher
        self._now = now
        self._sleep = sleep
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._tasks: dict[int, asyncio.Task[None]] = {}  # of the open discoveries
        self._agreed: set[int] = set()  # those of ``_tasks`` that work in contract mode
        self._deletions: dict[int, asyncio.Task[None]] = {}  # of the jobs of the others
        self._search_turn = asyncio.Lock()
        self._searched_at: datetime | None = None
        self._workers: dict[int, int] = {}  # which worker a discovery has for itself

    # For the server

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the discoveries have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="discovery")
        self._main = asyncio.create_task(self._supervise(), name="discoveries")

    async def stop(self) -> None:
        """End within some seconds. The jobs stay at the workers for the next start."""
        main, self._main = self._main, None
        if main is None or self._executor is None:
            return
        tasks = [main, *self._tasks.values(), *self._deletions.values()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # A transaction that has begun is finished, and nothing new begins.
        await self._in_thread(lambda: None)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        """Look at the discoveries and their sources now. Safe from any thread."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    # For the pages; these block

    def begin(
        self,
        source_id: int,
        by: int | None,
        *,
        on_begun: Callable[[Session, int], None] | None = None,
    ) -> int:
        """Look for the pages of a website or the hits of a search order. Only one discovery of a
        source at a time. ``on_begun`` gets the id of the discovery in the same transaction."""
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            self._sources.refuse_changing(session, source_id)
            if source.kind == "list":
                raise ValueError("only a website or a search order has pages to discover")
            is_open = exists().where(Discovery.source_id == source_id, Discovery.state.in_(_OPEN))
            if session.scalar(select(is_open)):
                raise SourceBusyError
            row = Discovery(
                source_id=source_id, state="waiting", created_by=by, created_at=self._now()
            )
            session.add(row)
            if on_begun is not None:
                session.flush()
                on_begun(session, row.id)
        _log.info("discovery_begun", discovery_id=row.id, source_id=source_id)
        self.wake()
        return row.id

    def cancel(self, discovery_id: int) -> None:
        """End a discovery that is not over. What it has found stays."""
        with self._database.write() as session:
            cancelled = session.scalar(
                update(Discovery)
                .where(Discovery.id == discovery_id, Discovery.state.in_(_OPEN))
                .values(state="cancelled", finished_at=self._now())
                .returning(Discovery.id)
            )
        if cancelled is not None:
            _log.info("discovery_over", discovery_id=discovery_id, state="cancelled")
            self.wake()

    def latest(self, source_id: int) -> DiscoveryView | None:
        with self._database.read() as session:
            row = session.scalar(
                select(Discovery)
                .where(Discovery.source_id == source_id)
                .order_by(Discovery.id.desc())
                .limit(1)
            )
            return None if row is None else _view(row)

    def get(self, discovery_id: int) -> DiscoveryView | None:
        """None: it went with its source."""
        with self._database.read() as session:
            row = session.get(Discovery, discovery_id)
            return None if row is None else _view(row)

    # All discoveries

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
                work = await self._in_thread(self._read)
                self._keep_tasks(work)
            except Exception:  # such as a lock of the database
                _log.exception("discoveries_not_read")
                await self._sleep(_LOOK_AGAIN)
                continue
            await self._alarm.wait_until(None)

    def _keep_tasks(self, work: _Work) -> None:
        """A task for every open discovery, none for another one, and one for every job that has
        to be deleted."""
        orders = {order.id: order for order in work.orders}
        for one, task in self._tasks.items():
            # Its end rings. Then its job is deleted, or a new task begins by the website's rules.
            is_stale = one not in orders or (one in self._agreed and not orders[one].contract)
            # Only once: it may be waiting for the id of the job that it has just ordered.
            if is_stale and not task.cancelling():
                task.cancel()
        self._workers = {
            one: worker_id
            for one, worker_id in self._workers.items()
            if one in orders or one in work.leftovers or one in self._tasks
        }
        for one, order in orders.items():
            if one not in self._tasks:
                if order.job_id is not None and order.worker_id is not None:
                    self._workers[one] = order.worker_id
                self._agreed.discard(one)
                if order.contract:
                    self._agreed.add(one)
                self._begin_task(self._tasks, one, partial(self._discover_safely, order))
        for one, (worker_id, job_id) in work.leftovers.items():
            if one not in self._tasks and one not in self._deletions:
                if worker_id is not None:
                    self._workers[one] = worker_id
                delete = partial(self._delete_job, one, worker_id, job_id)
                self._begin_task(self._deletions, one, delete)

    def _begin_task(
        self, tasks: dict[int, asyncio.Task[None]], one: int, work: Callable[[], Awaitable[None]]
    ) -> None:
        async def run() -> None:
            try:
                await work()
            except Exception:  # such as a full disk; what is stored brings it back
                _log.exception("discovery_task_failed", discovery_id=one)
                await self._sleep(_LOOK_AGAIN)

        def ended(_: asyncio.Task[None]) -> None:
            del tasks[one]
            self._alarm.ring()

        tasks[one] = asyncio.create_task(run(), name=f"discovery-{one}")
        tasks[one].add_done_callback(ended)

    def _read(self) -> _Work:
        with self._database.read() as session:
            older = aliased(Discovery)
            before = (
                select(older.warnings)
                .where(older.source_id == Discovery.source_id, older.id < Discovery.id)
                .where(older.state == "finished")
                .order_by(older.id.desc())
                .limit(1)
                .correlate(Discovery)
                .scalar_subquery()
            )
            rows = session.execute(
                select(Discovery, Source, before)
                .join(Source, Source.id == Discovery.source_id)
                .where(Discovery.state.in_(_OPEN))
                .order_by(Discovery.id)
            ).all()
            leftovers = session.execute(
                select(Discovery.id, Discovery.worker_id, Discovery.job_id).where(
                    Discovery.state.not_in(_OPEN), Discovery.job_id.is_not(None)
                )
            )
            return _Work(
                [_order(*row) for row in rows],
                {row.id: (row.worker_id, row.job_id) for row in leftovers},
            )

    async def _delete_job(self, one: int, worker_id: int | None, job_id: str) -> None:
        """Give the slot at the worker free. When that does not work the worker drops the job
        by itself after some hours."""
        until = self._now() + GONE
        while worker_id is not None:
            try:
                await self._delete(worker_id, job_id)
                break
            except (NoWorkerError, WorkerError) as error:
                if self._now() >= until:
                    _log.info("discovery_job_not_deleted", discovery_id=one, problem=str(error))
                    break
                await self._sleep(_LOOK_AGAIN)
        await self._in_thread(self._forget_job, one, job_id)

    async def _delete(self, worker_id: int, job_id: str) -> None:
        await self._dispatcher.call(lambda client: client.delete_job(job_id), worker_id=worker_id)

    def _forget_job(self, one: int, job_id: str) -> None:
        with self._database.write() as session:
            session.execute(
                update(Discovery)
                .where(Discovery.id == one, Discovery.job_id == job_id)
                .values(job_id=None)
            )

    # One discovery

    async def _discover_safely(self, order: _Order) -> None:
        for crash in range(1, _CRASHES + 1):
            try:
                await self._discover(order)
                return
            except _OverError:
                return
            except _FailedError as error:
                await self._in_thread(self._end, order, "failed", error.code)
                return
            except Exception as error:
                if disk.is_full_error(error):
                    raise  # no fault of the discovery, and a new task takes it up again
                _log.exception("discovery_crashed", discovery_id=order.id, crash=crash)
                await self._sleep(_LOOK_AGAIN)
            # From what is stored, as after a restart.
            orders = (await self._in_thread(self._read)).orders
            again = next((one for one in orders if one.id == order.id), None)
            if again is None:
                return
            order = again
        await self._in_thread(self._end, order, "failed", "internal_error")

    async def _discover(self, order: _Order) -> None:
        if order.search is not None:
            await self._search(order, order.search)
            return
        collector = None
        worker_id, job_id, attempt = order.worker_id, order.job_id, order.attempt
        if order.is_stale:
            if job_id is not None:
                await self._delete_job(order.id, worker_id, job_id)
            worker_id, job_id, attempt = None, None, 0
        while collector is None:
            if job_id is None or worker_id is None:
                if attempt >= _ATTEMPTS:
                    raise _FailedError(WORKER_LOST)
                attempt += 1
                worker_id, job_id = await self._order_job(order, attempt, avoid=worker_id)
            collector = await self._follow(order, worker_id, job_id)
            # A job that is over has no slot any more, so the next discovery may have the worker.
            self._workers.pop(order.id, None)
            if collector is None:
                with contextlib.suppress(NoWorkerError, WorkerError):  # if it is there after all
                    await self._delete(worker_id, job_id)
                job_id = None
        for index, url in enumerate(order.overview_urls):
            await self._read_overview(order, collector, index, url)
        if collector.problem is not None:
            raise _FailedError(collector.problem)
        await self._in_thread(self._end, order, "finished", None, collector)

    async def _worker(
        self, order: _Order, needs: Needs, *, alone: bool = False, avoid: int | None = None
    ) -> WorkerView:
        """A worker that is ready, once there is one; why the discovery waits until then is
        stored. Only the workers count that its source has chosen. ``alone``: one without another
        discovery, which the order then has for itself, and ``avoid`` only when there is no
        other."""
        told: DiscoveryWait | None = None
        while True:
            # Each time, since a user may have chosen others while it waits.
            chosen = await self._in_thread(self._sources.workers_of, order.source_id)
            needs = replace(needs, workers=chosen)
            taken: set[int] = set()
            if alone:
                taken = {worker for one, worker in self._workers.items() if one != order.id}
            view, reason = self._pick(needs, taken | ({avoid} if avoid else set()))
            if view is None and avoid is not None:
                view, reason = self._pick(needs, taken)
            if view is None and taken and self._pick(needs, set())[0] is not None:
                reason = "other_discovery"
            if alone and view is not None:
                self._workers[order.id] = view.id  # at once: the others may wake just now
            if reason != told:
                await self._in_thread(self._tell, order, reason)
                told = reason
            if view is not None:
                return view
            await self._sleep(_LOOK_AGAIN)

    def _pick(
        self, needs: Needs, avoid: set[int]
    ) -> tuple[WorkerView | None, DiscoveryWait | None]:
        try:
            return self._dispatcher.pick(needs, avoid=avoid), None
        except NoWorkerError as error:
            return None, error.reason

    # The site structure

    async def _order_job(
        self, order: _Order, attempt: int, *, avoid: int | None
    ) -> tuple[int, str]:
        """Let a worker begin, and store the id of its job."""
        needs = Needs(contract=order.contract)
        # Of a sitemap as the start only the entries count, so no link has to be followed.
        wanted = (0 if order.is_sitemap else order.depth, order.max_pages)
        depth, pages = wanted
        refused = 0
        while True:
            self._workers.pop(order.id, None)
            view = await self._worker(order, needs, alone=True, avoid=avoid)
            limits = view.limits
            options = SiteOptions(
                depth=min(depth, _or(limits.site_max_depth, depth)),
                max_pages=min(pages, _or(limits.site_max_pages, pages)),
                scope="host" if order.is_sitemap else order.scope,
                contract=order.contract,
            )
            lowered = not order.is_sitemap and (options.depth, options.max_pages) != wanted
            sending = asyncio.ensure_future(
                self._send_order(order, view, options, attempt, lowered)
            )
            try:
                return view.id, await asyncio.shield(sending)
            except asyncio.CancelledError:
                # A job whose id nobody knows would keep its slot for hours.
                await asyncio.wait([sending], timeout=_SENDING)
                sending.cancel()
                sending.add_done_callback(lambda one: one.cancelled() or one.exception())
                raise
            except NoWorkerError:
                pass
            except WorkerError as error:
                if error.kind == "refused":
                    if (depth, pages) == (min(depth, LOWERED_DEPTH), min(pages, LOWERED_PAGES)):
                        raise _FailedError("invalid_request") from None
                    depth, pages = min(depth, LOWERED_DEPTH), min(pages, LOWERED_PAGES)
                    continue
                if error.kind == "forbidden":
                    raise _FailedError("forbidden") from None
                if error.kind != "limited":
                    refused += 1
                    if refused >= _REFUSED_ORDERS:
                        raise _FailedError(WORKER_LOST) from None
                avoid = view.id
            await self._sleep(_LOOK_AGAIN)

    async def _send_order(
        self, order: _Order, view: WorkerView, options: SiteOptions, attempt: int, lowered: bool
    ) -> str:
        url = crawl_start(order.start_url)
        job_id = await self._dispatcher.call(
            lambda client: client.site_structure(
                url, options, enforce=view.features.compliance_choice
            ),
            worker_id=view.id,
            agreement=order.source_id if order.contract else None,
        )
        shallow = not order.is_sitemap and options.depth < order.depth
        await self._in_thread(self._store_job, order, view.id, job_id, attempt, lowered, shallow)
        return job_id

    async def _follow(self, order: _Order, worker_id: int, job_id: str) -> Collector | None:
        """Take over the items as they get done. None: the job is lost."""
        collector = Collector(order.start_url, order.scope)
        offset = 0
        is_missing = False  # the item at `offset`, though later ones may be there
        gone_since: datetime | None = None
        progress, progress_at = (-1, -1), self._now()
        while True:
            page = await self._poll(worker_id, job_id, offset, 1 if is_missing else None)
            now = self._now()
            if page is None:
                gone_since = gone_since or now
                if now - gone_since >= GONE or await self._in_thread(self._is_removed, order):
                    return None
                await self._sleep(_LOOK_AGAIN)
                continue
            if page == "gone":
                _log.warning("discovery_job_gone", discovery_id=order.id)
                return None
            gone_since = None
            # In their order, since an item may need the one that found it.
            items = [one for one in page.items if one.index >= offset]
            is_missing = False
            if page.state != "completed":
                ready = list(takewhile(lambda one: one.state == "done", items))
                is_missing = len(ready) < len(items)
                items = ready
            reached = (page.progress.done, page.progress.total)
            if items or reached != progress:
                progress, progress_at = reached, now
                pages = await self._in_thread(collector.take, items)
                await self._keep(order, collector, pages, "site", *reached)
            elif page.state == "running" and now - progress_at >= STALLED:
                return None
            if items:
                offset = items[-1].index + 1
                if page.next_offset is not None and page.next_offset <= offset:
                    continue  # the next part, at once
            if page.state == "completed":
                return collector
            await self._sleep(self._dispatcher.poll_seconds(worker_id))

    async def _poll(
        self, worker_id: int, job_id: str, offset: int, limit: int | None
    ) -> JobPage | Literal["gone"] | None:
        """None: it could not be read now."""
        while True:
            try:
                return await self._dispatcher.call(
                    lambda client: client.job(job_id, offset, limit=limit), worker_id=worker_id
                )
            except NoWorkerError:
                return None
            except WorkerError as error:
                if error.kind == "gone":
                    return "gone"
                if error.kind != "limited":
                    return None
                # The next call waits for the end of the pause.

    # The overview pages

    async def _read_overview(
        self, order: _Order, collector: Collector, index: int, url: str
    ) -> None:
        """One page with links, in unblock mode for a contract source."""
        needs = Needs(contract=order.contract, browser=order.mode == "browser")
        options = ExtractOptions(
            mode=order.mode, format="text", contract=order.contract, links=True
        )
        pages: list[FoundPage] = []
        attempt = 0
        while True:
            view = await self._worker(order, needs)
            result = await self._extract(order, url, options, view)
            links = None if result is None or result.data is None else result.data.links
            if links or (result is not None and result.status != "failed"):
                pages = await self._in_thread(collector.take_overview, links or ())
                break
            attempt += 1
            retryable = result is None or (result.error is not None and result.error.retryable)
            if not retryable or attempt >= _ATTEMPTS:
                collector.warn("overview_unread")
                break
            await self._sleep(_LOOK_AGAIN)
        total = len(order.overview_urls)
        await self._keep(order, collector, pages, "overview", index + 1, total)

    async def _extract(
        self, order: _Order, url: str, options: ExtractOptions, view: WorkerView
    ) -> PageResult | None:
        """None: the worker did not do it."""

        def call(client: WorkerClient) -> Awaitable[PageResult]:
            return client.extract(url, options, enforce=view.features.compliance_choice)

        while True:
            try:
                return await self._dispatcher.call(
                    call,
                    worker_id=view.id,
                    agreement=order.source_id if order.contract else None,
                )
            except NoWorkerError:
                return None
            except WorkerError as error:
                if error.kind != "limited":
                    return None

    # A search order

    async def _search(self, order: _Order, search: SearchOrder) -> None:
        """The first page of results for every term, then the next one for those that still bring
        something unknown, until there are enough new hits."""
        hits, questions = Hits(search, self._now()), search.questions()
        for number in range(1, MOST_PAGES + 1):
            answers: list[tuple[str, Sequence[SearchHit]]] = []
            failures: list[str] = []
            warnings: list[str] = []
            answered: list[tuple[str, str]] = []
            for term, query in questions:
                answer = await self._ask(order, search, query, number)
                if isinstance(answer, str):
                    failures.append(answer)
                    warnings.append(TERM_FAILED if number == 1 else ENGINES_FAILED)
                    continue
                answers.append((term, answer.results))
                answered.append((term, query))
                if answer.sources_failed:
                    warnings.append(ENGINES_FAILED)
            if number == 1 and not answers:
                raise _FailedError(failures[0])
            pages = hits.take(answers)
            terms = await self._in_thread(self._store_hits, order, search, hits, pages, warnings)
            questions = [one for one in answered if one[0] in terms]
            if not questions:
                break
        await self._in_thread(self._end, order, "finished", None)

    async def _ask(
        self, order: _Order, search: SearchOrder, query: str, number: int
    ) -> SearchData | str:
        """One page of results for a question, or the code of the error."""
        avoid: int | None = None
        attempt = refused = 0
        while True:
            view = await self._worker(order, Needs(search=True), avoid=avoid)
            body = search_payload(
                query,
                page=number,
                language=search.language,
                time_range=range_of(search.period),
                most=min(_HITS, _or(view.limits.search_max_results, _HITS)),
            )
            try:
                answer = await self._dispatcher.call(
                    partial(self.ask_in_turn, body), worker_id=view.id
                )
            except NoWorkerError:
                pass
            except WorkerError as error:
                # Of a worker that was not checked yet nobody knew whether it can search.
                is_known = view.version is not None
                if is_known and error.kind in ("refused", "forbidden"):
                    return "forbidden" if error.kind == "forbidden" else "invalid_request"
                if error.kind != "limited":
                    refused += 1
                    if refused >= _REFUSED_ORDERS:
                        raise _FailedError(WORKER_LOST) from None
                avoid = view.id
            else:
                if answer.data is not None:
                    return answer.data
                attempt += 1
                failure = answer.error
                if failure is None or not failure.retryable or attempt >= _ATTEMPTS:
                    return "search_failed" if failure is None else failure.code
                avoid = view.id  # which may have other search engines
            await self._sleep(_LOOK_AGAIN)

    async def ask_in_turn(self, body: dict[str, Any], client: WorkerClient) -> SearchResult:
        """Send a search that has a rest from the one before it, whoever has asked for that."""
        async with self._search_turn:
            if self._searched_at is not None:
                wait = self._searched_at + BETWEEN_SEARCHES - self._now()
                if wait > timedelta():
                    await self._sleep(wait.total_seconds())
            self._searched_at = self._now()
        return await client.search(body)

    def _store_hits(
        self,
        order: _Order,
        search: SearchOrder,
        hits: Hits,
        pages: Sequence[FoundPage],
        warnings: Sequence[str],
    ) -> Sequence[str]:
        """Returns the terms worth another page of results: those that have just brought an
        address that was not known before this search. After one that stopped at its limit there
        may be new ones behind a page that is known."""
        with self._database.write() as session:
            row = self._row(session, order)
            room = search.most_new - row.added  # it may have begun before a restart
            result = self._sources.add_hits(session, order.source_id, pages, room)
            keys = {key for found in hits.first_seen.values() for key in found}
            known = self._sources.known_keys(session, order.source_id, keys, order.created_at)
            if order.has_more:
                known = set()
            terms = [term for term, found in hits.first_seen.items() if found - known]
            row.added += result.added
            is_full = row.added >= search.most_new
            if result.over_limit or (is_full and terms):
                warnings = [*warnings, MORE_HITS]
            row.warnings = _merged(row.warnings, warnings)
            row.found = max(row.found, hits.found)
            row.outside = max(row.outside, hits.outside)
            row.state = "running"
            row.stage = row.stage | {"name": "search", "waits": None}
            return [] if is_full else terms

    # What is written down

    def _row(self, session: Session, order: _Order) -> Discovery:
        row = session.get(Discovery, order.id)
        if row is None or row.state not in _OPEN:
            raise _OverError
        return row

    def _is_removed(self, order: _Order) -> bool:
        """Whether the worker of the job has been removed, so that it cannot come back."""
        with self._database.read() as session:
            row = session.get(Discovery, order.id)
            return row is not None and row.worker_id is None

    def _tell(self, order: _Order, reason: DiscoveryWait | None) -> None:
        """Why the discovery waits; None: it goes on."""
        with self._database.write() as session:
            row = self._row(session, order)
            row.state = "running" if reason is None else "waiting"
            row.stage = row.stage | {"waits": reason}

    def _store_job(
        self,
        order: _Order,
        worker_id: int,
        job_id: str,
        attempt: int,
        lowered: bool,
        shallow: bool,
    ) -> None:
        with self._database.write() as session:
            row = session.get(Discovery, order.id)
            if row is None:
                raise _OverError
            # Also when it has just been cancelled: then the job gets deleted.
            row.worker_id, row.job_id = worker_id, job_id
            if row.state in _OPEN:
                row.state = "running"
                row.stage = {"name": "site", "attempt": attempt, "done": 0, "total": 1}
                row.stage |= {"contract": order.contract}
                if shallow:
                    row.stage |= {"shallow": True}
                if lowered:
                    row.warnings = _merged(row.warnings, [LIMITS_LOWERED])

    async def _keep(
        self,
        order: _Order,
        collector: Collector,
        pages: Sequence[FoundPage],
        stage: DiscoveryStage,
        done: int,
        total: int,
    ) -> None:
        """Store pages and progress, in portions between which others can write. The last one
        says that the step is done."""
        progress = {"name": stage, "done": done, "total": total}
        for start in range(0, max(len(pages), 1), _CHUNK):
            is_last = start + _CHUNK >= len(pages)
            chunk = pages[start : start + _CHUNK]
            await self._in_thread(self._store, order, collector, chunk, progress if is_last else {})
            if chunk:
                await self._sleep(_PAUSE)

    def _store(
        self,
        order: _Order,
        collector: Collector,
        pages: Sequence[FoundPage],
        progress: dict[str, Any],
    ) -> None:
        """One portion; ``progress`` comes with the last one."""
        ready = prepare(pages)
        with self._database.write() as session:
            row = self._row(session, order)
            ready = replace(ready, since=row.created_at)
            result = self._sources.add_found(session, order.source_id, ready)
            row.added += result.added
            warnings = collector.warnings + ([PAGE_LIMIT] if result.over_limit else [])
            row.warnings = _merged(row.warnings, warnings)
            row.state = "running"  # after a restart it may still say that it waits
            row.stage = row.stage | {"waits": None} | progress
            if progress:
                # After a restart the counting begins again.
                row.found = max(row.found, collector.found)
                row.outside = max(row.outside, collector.outside)
                row.blocked = max(row.blocked, collector.blocked)

    def _end(
        self,
        order: _Order,
        state: DiscoveryState,
        code: str | None,
        collector: Collector | None = None,
    ) -> None:
        with self._database.write() as session:
            try:
                row = self._row(session, order)
            except _OverError:
                return
            if state == "finished" and order.search is None and not order.is_sitemap:
                unseen = (
                    select(func.count())
                    .select_from(Page)
                    .where(
                        Page.source_id == order.source_id,
                        Page.gone_at.is_(None),
                        Page.last_seen_at < row.created_at,
                        Page.origin.not_in(("file", "hand")),  # they were not found this way
                    )
                )
                row.stage = row.stage | {"missing": session.scalar(unseen)}
            if collector is not None:
                # Meanwhile these were the largest ones so far, but a sitemap can name an address
                # that a link was not allowed to lead to.
                row.outside, row.blocked = collector.outside, collector.blocked
            row.state, row.error_code, row.finished_at = state, code, self._now()
            row.warnings = [one for one in row.warnings if one != code]
            if (
                state == "finished"
                and order.search is None
                and not order.is_sitemap
                and self._sources.finds_few(session, order.source_id, row.created_at)
            ):
                row.warnings = _merged(row.warnings, [FEW_FOUND])
            if _is_complete(row, order):
                row.stage = row.stage | {"complete": True}
                self._sources.note_missing(session, order.source_id, row.created_at)
            found = row.found
        _log.info("discovery_over", discovery_id=order.id, state=state, error=code, pages=found)


def _is_complete(row: Discovery, order: _Order) -> bool:
    """Whether a page that it did not find is not there any more. Any other warning than these two
    may be the reason for that: the first is about new pages alone, and with the second a limit
    that counts has a warning of its own, or it is ``shallow``. What a search engine does not name
    says nothing about a page at all."""
    if order.search is not None:
        return False
    if row.state != "finished" or order.is_sitemap or row.blocked or row.stage.get("shallow"):
        return False
    return set(row.warnings) <= {PAGE_LIMIT, LIMITS_LOWERED}


def _or(limit: int | None, otherwise: int) -> int:
    return otherwise if limit is None else limit


def _merged(first: Sequence[str], second: Sequence[str]) -> list[str]:
    return list(dict.fromkeys([*first, *second]))


def _order(row: Discovery, source: Source, before: Sequence[str] | None) -> _Order:
    """``before``: the warnings of the last discovery of the source that finished."""
    return _Order(
        id=row.id,
        source_id=source.id,
        search=None if source.search is None else SearchOrder.of(source.search),
        created_at=row.created_at,
        has_more=MORE_HITS in (before or ()),
        start_url=source.start_url or "",  # which every website has
        overview_urls=tuple(source.overview_urls),
        scope=cast(Scope, source.scope),
        mode=cast(Mode, source.mode),
        contract=source.contract,
        max_pages=source.max_pages,
        depth=source.depth,
        worker_id=row.worker_id,
        job_id=row.job_id,
        attempt=row.stage.get("attempt", 0),
        is_stale=bool(row.stage.get("contract")) and not source.contract,
    )


def _view(row: Discovery) -> DiscoveryView:
    stage: dict[str, Any] = row.stage
    return DiscoveryView(
        id=row.id,
        source_id=row.source_id,
        worker_id=row.worker_id,
        state=cast(DiscoveryState, row.state),
        stage=stage.get("name", "site"),
        done=stage.get("done", 0),
        total=stage.get("total", 0),
        waits=stage.get("waits") if row.state == "waiting" else None,
        found=row.found,
        added=row.added,
        outside=row.outside,
        blocked=row.blocked,
        missing=stage.get("missing", 0),
        is_complete=stage.get("complete", False),
        error_code=row.error_code,
        warnings=row.warnings,
        created_by=row.created_by,
        created_at=row.created_at,
        finished_at=row.finished_at,
    )

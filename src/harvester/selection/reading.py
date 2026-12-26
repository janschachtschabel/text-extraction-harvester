"""Looking at single pages of a source with a worker, as a visit of the website: its rate, its
pauses and robots.txt count as for the pages of a run, which go first."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from harvester.db import Database
from harvester.queue.dispatcher import (
    AgreementOverError,
    Dispatcher,
    Needs,
    NoWorkerError,
    SiteBusyError,
    SiteVisit,
    WorkerBusyError,
)
from harvester.queue.ledger import note_site
from harvester.queue.limits import SiteLimit
from harvester.queue.models import SitePause
from harvester.queue.store import site_of
from harvester.queue.timing import Clock, InThread, Sleep
from harvester.sources.service import SourceView, workers_of
from harvester.workers.client import ExtractOptions, PageResult, Selector, WorkerClient
from harvester.workers.errors import WorkerError

_NOT_READY: Final = timedelta(seconds=30)  # after a start no worker has been checked yet
_LOOK_AGAIN: Final = 2.0  # seconds


class CannotReadError(Exception):
    """No worker can read pages of this website now, or not in time."""


class RefusedError(Exception):
    """A worker does not take the request as it is, such as a selector that it does not know."""


async def _nobody_listens(_: bool) -> None:
    pass


@dataclass
class Patience:
    """How long the pages of one look may take, all together."""

    until: datetime  # for the reading alone: it moves on while others have their turn
    waiting: timedelta  # what is left for that
    # Hears when a page begins to wait for its turn, and when it goes on.
    on_wait: Callable[[bool], Awaitable[None]] = field(default=_nobody_listens)

    def has_waited(self, span: timedelta) -> None:
        self.until += span
        self.waiting -= span


class PageReader:
    def __init__(
        self,
        database: Database,
        dispatcher: Dispatcher,
        in_thread: InThread,
        now: Clock,
        sleep: Sleep,
    ) -> None:
        self._database = database
        self._dispatcher = dispatcher
        self._in_thread = in_thread
        self._now = now
        self._sleep = sleep

    async def read(
        self, url: str, source: SourceView, patience: Patience
    ) -> tuple[str | None, str] | None:
        """Title and text. None: this page cannot be read. `CannotReadError` if the others
        cannot, either."""
        result = await self.fetch(url, source, patience)
        if result is None or result.status == "failed" or result.data is None:
            return None
        return result.data.title, result.data.content or ""

    async def fetch(
        self,
        url: str,
        source: SourceView,
        patience: Patience,
        selectors: Mapping[str, Selector] | None = None,
    ) -> PageResult | None:
        """The page, read with the options of the source and with ``selectors``. None: no worker
        has got through with it. `CannotReadError` as above, and `RefusedError` if a worker does
        not take these selectors."""
        contract = source.contract
        options = ExtractOptions(
            mode=source.mode,
            format=source.format,
            languages=tuple(source.languages),
            contract=contract,
            selectors=dict(selectors or {}),
        )
        host = site_of(url)
        if host is None:
            return None
        site = SiteVisit(host, SiteLimit(source.pages_per_minute, source.pages_at_once))
        began, avoid = self._now(), set[int]()
        while (now := self._now()) < patience.until:
            chosen = await self._in_thread(self._chosen, source.id)
            needs = Needs(contract=contract, browser=source.mode == "browser", workers=chosen)
            try:
                view = self._dispatcher.pick(needs, avoid=avoid)
            except NoWorkerError as error:
                if avoid:  # those that are left have failed with this page
                    return None
                if error.reason == "disk_full":  # nobody's fault, and it may take long
                    await self._sleep(_LOOK_AGAIN)
                    waited = self._now() - now
                    began, patience.until = began + waited, patience.until + waited
                    continue
                may_come = error.reason in ("no_ready_worker", "no_chosen_worker")
                if not may_come or now >= began + _NOT_READY:
                    raise CannotReadError from None
                await self._sleep(_LOOK_AGAIN)
                continue
            enforce, sent_at = view.features.compliance_choice, now

            async def extract(
                client: WorkerClient, options: ExtractOptions = options, enforce: bool = enforce
            ) -> PageResult:
                nonlocal sent_at
                sent_at = self._now()  # it may have waited for the budget of the worker
                return await client.extract(url, options, enforce=enforce)

            try:
                result = await self._dispatcher.call(
                    extract,
                    worker_id=view.id,
                    site=site,
                    agreement=source.id if contract else None,
                )
            except (SiteBusyError, WorkerBusyError) as busy:
                if busy.until - now > patience.waiting:
                    raise CannotReadError from None
                await patience.on_wait(True)
                await self._sleep(max((busy.until - self._now()).total_seconds(), 0.5))
                patience.has_waited(self._now() - now)
                continue
            except AgreementOverError:  # from here on by the rules of the website
                contract, options = False, options.model_copy(update={"contract": False})
                continue
            except NoWorkerError:
                await self._sleep(_LOOK_AGAIN)
                continue
            except WorkerError as error:
                if error.kind == "limited":  # nothing was done
                    await self._sleep(_LOOK_AGAIN)
                elif error.kind == "refused" and selectors:
                    raise RefusedError from None
                else:
                    avoid.add(view.id)
                continue
            patience.until += sent_at - now
            await patience.on_wait(False)
            await self._in_thread(self._note, host, url, sent_at, result)
            return result
        raise CannotReadError

    def _chosen(self, source_id: int) -> frozenset[int] | None:
        with self._database.read() as session:
            return workers_of(session, source_id)

    def _note(self, host: str, url: str, sent_at: datetime, result: PageResult) -> None:
        """What the website said to the visit counts for the pages of the runs, too."""
        if result.status != "failed":
            with self._database.read() as session:
                if session.get(SitePause, host) is None:
                    return  # as nearly always
        with self._database.write() as session:
            note_site(session, host, sent_at, result, self._now(), url=url)

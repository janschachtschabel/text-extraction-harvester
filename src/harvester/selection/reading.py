"""Looking at single pages of a source with a worker, as a visit of the website: its rate, its
pauses and robots.txt count as for the pages of a run, which go first."""

from datetime import datetime, timedelta
from typing import Final

from harvester.db import Database
from harvester.queue.dispatcher import (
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
from harvester.sources.service import SourceView
from harvester.workers.client import ExtractOptions, PageResult, WorkerClient
from harvester.workers.errors import WorkerError

_NOT_READY: Final = timedelta(seconds=30)  # after a start no worker has been checked yet
_LOOK_AGAIN: Final = 2.0  # seconds


class CannotReadError(Exception):
    """No worker can read pages of this website now, or not in time."""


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
        self, url: str, source: SourceView, until: datetime
    ) -> tuple[str | None, str] | None:
        """Title and text, read with the options of the source. None: this page cannot be read.
        `CannotReadError` if the others cannot, either."""
        needs = Needs(contract=source.contract, browser=source.mode == "browser")
        options = ExtractOptions(
            mode=source.mode,
            format=source.format,
            languages=tuple(source.languages),
            contract=source.contract,
        )
        host = site_of(url)
        if host is None:
            return None
        site = SiteVisit(host, SiteLimit(source.pages_per_minute, source.pages_at_once))
        began, avoid = self._now(), set[int]()
        while (now := self._now()) < until:
            try:
                view = self._dispatcher.pick(needs, avoid=avoid)
            except NoWorkerError as error:
                if avoid:  # those that are left have failed with this page
                    return None
                if error.reason == "disk_full":  # nobody's fault, and it may take long
                    await self._sleep(_LOOK_AGAIN)
                    waited = self._now() - now
                    began, until = began + waited, until + waited
                    continue
                if error.reason != "no_ready_worker" or now >= began + _NOT_READY:
                    raise CannotReadError from None
                await self._sleep(_LOOK_AGAIN)
                continue
            enforce, sent_at = view.features.compliance_choice, now

            async def extract(client: WorkerClient, enforce: bool = enforce) -> PageResult:
                nonlocal sent_at
                sent_at = self._now()  # it may have waited for the budget of the worker
                return await client.extract(url, options, enforce=enforce)

            try:
                result = await self._dispatcher.call(extract, worker_id=view.id, site=site)
            except (SiteBusyError, WorkerBusyError) as busy:
                if busy.until >= until:
                    raise CannotReadError from None
                await self._sleep(max((busy.until - self._now()).total_seconds(), 0.5))
                continue
            except NoWorkerError:
                await self._sleep(_LOOK_AGAIN)
                continue
            except WorkerError as error:
                if error.kind == "limited":  # nothing was done
                    await self._sleep(_LOOK_AGAIN)
                else:
                    avoid.add(view.id)
                continue
            await self._in_thread(self._note, host, sent_at, result)
            data = result.data
            if result.status == "failed" or data is None:
                return None
            return data.title, data.content or ""
        raise CannotReadError

    def _note(self, host: str, sent_at: datetime, result: PageResult) -> None:
        """What the website said to the visit counts for the pages of the runs, too."""
        if result.status != "failed":
            with self._database.read() as session:
                if session.get(SitePause, host) is None:
                    return  # as nearly always
        with self._database.write() as session:
            note_site(session, host, sent_at, result, self._now())

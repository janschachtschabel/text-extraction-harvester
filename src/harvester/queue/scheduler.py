"""One round of planning on the database: read what may go out now, plan, write it down as sent.

A round looks at a bounded number of pages, however many wait: for each run the next pages of
some websites, found over the index ``(run_id, state, host, not_before)``. The websites of a run
follow each other from round to round, so each one has its turn.
"""

import json
import math
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import chain
from typing import Final

import structlog
from pydantic import ValidationError
from sqlalchemy import Integer, String, bindparam, exists, func, select, text, update
from sqlalchemy.orm import Session

from harvester.db import Database, UtcDateTime
from harvester.queue.ledger import UNREADABLE
from harvester.queue.limits import RateBook, SiteGroup, SiteLimit
from harvester.queue.models import Run, SitePause, Task, WorkerJob
from harvester.queue.planner import (
    Assignment,
    Candidate,
    GroupUse,
    PlanInput,
    PlanRun,
    PlanSite,
    PlanWorker,
    plan,
)
from harvester.sources.models import Source
from harvester.workers.client import MAX_BATCH_URLS, ExtractOptions
from harvester.workers.models import Worker
from harvester.workers.service import WorkerView

MAX_OPEN_JOBS: Final = 4  # per worker; the service allows 5, one stays free for finding pages
_SCAN_SITES: Final = 100  # websites of one run that a round looks at
_LEAST_PAGES: Final = 4  # that a round reads of a run
_SCAN_AGAIN: Final = timedelta(seconds=1)
_REPLAY: Final = timedelta(minutes=2)
BEHIND_PAGES: Final = timedelta(seconds=5)  # a visit looks again whether a run has pages left

# The next websites with waiting pages, each found with one step in the index.
_SITES = text("""
WITH RECURSIVE site(host, n) AS (
    SELECT (SELECT min(host) FROM tasks
            WHERE run_id = :run_id AND state = 'queued' AND host > :after), 1
    UNION ALL
    SELECT (SELECT min(host) FROM tasks
            WHERE run_id = :run_id AND state = 'queued' AND host > site.host), n + 1
    FROM site WHERE site.host IS NOT NULL AND n < :most
)
SELECT host FROM site WHERE host IS NOT NULL
""").columns(host=String)

# Of each website the retries that are due, then new pages, in their order.
_PAGES = text("""
SELECT tasks.id, tasks.host, tasks.error_code
FROM json_each(:hosts) AS site JOIN tasks ON tasks.id IN (
    SELECT id FROM tasks WHERE run_id = :run_id AND state = 'queued' AND host = site.value
    AND not_before <= :now ORDER BY not_before LIMIT :most
)
UNION ALL
SELECT tasks.id, tasks.host, tasks.error_code
FROM json_each(:hosts) AS site JOIN tasks ON tasks.id IN (
    SELECT id FROM tasks WHERE run_id = :run_id AND state = 'queued' AND host = site.value
    AND not_before IS NULL ORDER BY id LIMIT :most
)
""").columns(id=Integer, host=String, error_code=String)
_PAGES = _PAGES.bindparams(bindparam("now", type_=UtcDateTime))

# The strictest limits of the active runs that touch a website. Only runs below the highest
# limits are looked at: the others cannot be stricter than anyone.
_STRICTEST = text("""
SELECT site.value, min(runs.pages_per_minute), min(runs.pages_at_once)
FROM json_each(:hosts) AS site JOIN runs ON runs.id IN (SELECT value FROM json_each(:run_ids))
WHERE EXISTS (SELECT 1 FROM tasks
              WHERE run_id = runs.id AND state = 'queued' AND host = site.value)
   OR EXISTS (SELECT 1 FROM tasks
              WHERE run_id = runs.id AND state = 'sent' AND host = site.value)
GROUP BY site.value
""").columns(host=String, per_minute=Integer, at_once=Integer)

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Batch:
    """Pages that count as sent and now have to be."""

    row_id: int
    worker_id: int
    run_id: int
    urls: tuple[str, ...]
    options: ExtractOptions


@dataclass(frozen=True)
class Round:
    batches: list[Batch]
    next_at: datetime | None  # when time alone may allow more; None: only an event does


@dataclass(frozen=True)
class Offer:
    """What a worker can take beside what the database says."""

    requests: int | None = None  # free ones, each for one batch; None: any number
    closing: int = 0  # closed jobs that still take up a slot, since it has not deleted them yet
    pages: int | None = None  # at most so many; None: as many as it has room for
    fill_until: datetime | None = None  # as in ``PlanWorker``


@dataclass(frozen=True)
class _Order:
    """An active run as a round needs it."""

    run: PlanRun  # without its pages
    limit: SiteLimit

    @property
    def id(self) -> int:
        return self.run.id


@dataclass(frozen=True)
class _Sites:
    """What a round found out about the websites of a run."""

    order: _Order
    open: list[str]  # those that may get a page now
    last: str  # the last one looked at
    unseen: bool  # there are more
    more_at: datetime | None  # when one of the others may get a page


@dataclass(frozen=True)
class SiteVisit:
    """A single call that visits a website, such as one for a screenshot."""

    host: str  # as `site_of` names it
    limit: SiteLimit


class SiteBusyError(Exception):
    """The website gets no visit now, and nothing has been sent. It may have a place ``until``
    then."""

    def __init__(self, until: datetime) -> None:
        super().__init__("the website is busy")
        self.until = until


class WorkerBusyError(Exception):
    """The worker allows few requests, and others need them. Nothing has been sent; ask again
    at ``until``."""

    def __init__(self, until: datetime) -> None:
        super().__init__("the worker is busy")
        self.until = until


class Scheduler:
    """Blocks, and is used by one thread at a time. It remembers the rates and whose turn it is."""

    def __init__(self, database: Database, now: Callable[[], datetime]) -> None:
        self._database = database
        self._now = now
        self._book = RateBook()
        self._served: dict[int, int] = {}  # the round in which a run last got a worker
        self._after: dict[int, str] = {}  # the website of a run that was looked at last
        self._rounds = 0

    def restore(self, workers: Sequence[WorkerView]) -> None:
        """After a start: rebuild the rates from the pages sent shortly before."""
        groups = {one.id: one.group for one in workers}
        now = self._now()
        with self._database.read() as session:
            sent = session.execute(
                select(
                    Task.host,
                    WorkerJob.worker_id,
                    Task.sent_at,
                    Run.pages_per_minute,
                    Run.pages_at_once,
                )
                .join(Run, Run.id == Task.run_id)
                .outerjoin(WorkerJob, WorkerJob.id == Task.job_row_id)
                # Not what lies ahead, from before the clock was set back.
                .where(Task.sent_at.between(now - _REPLAY, now))
            ).all()
            # The strictest limit held for all, whichever run a page is from.
            limits: dict[str, SiteLimit] = {}
            for host, _, _, per_minute, at_once in sent:
                limits[host] = _stricter(limits.get(host), SiteLimit(per_minute, at_once))
            limits = _tightened(session, limits)
        # A page that went back has lost its worker. It counts for every group: too careful for
        # a few seconds is better than too fast.
        self._book.replay(
            ((host, group), limits[host], sent_at)
            for host, worker_id, sent_at, _, _ in sent
            if sent_at is not None
            for group in ({groups[worker_id]} if worker_id in groups else set(groups.values()))
        )

    def round(
        self,
        workers: Sequence[WorkerView],
        ready: Iterable[int],
        offers: Mapping[int, Offer] | None = None,
        visits: Mapping[SiteGroup, int] | None = None,
    ) -> Round:
        """Plan once and mark the planned pages as sent. ``ready``: the ids of the workers that
        can take a batch right now; ``offers``: what limits some of them; ``visits``: the single
        calls on their way to a website, which take places there."""
        now = self._now()
        self._rounds += 1
        if self._rounds % 1000 == 0:
            self._book.prune(now)
        with self._database.read() as session:
            given, next_at = self._read(
                session, workers, set(ready), offers or {}, visits or {}, now
            )
        assignments = plan(given) if given is not None else []
        if not assignments or given is None:
            return Round([], next_at)
        contracts = {run.id: run.contract for run in given.runs}
        batches = self._send(assignments, contracts, now)
        groups = {one.id: one.group for one in workers}
        hosts = {page.id: page.host for run in given.runs for page in run.candidates}
        for one in assignments:  # also for the few that were cancelled meanwhile
            self._served[one.run_id] = self._rounds
            for task_id in one.task_ids:
                host = hosts[task_id]
                self._book.take((host, groups[one.worker_id]), given.sites[host].limit, now)
        # What was left out for lack of room in the plan may go out in the next round.
        return Round(batches, now)

    def visit(
        self,
        site: SiteVisit,
        group: str,
        workers: Sequence[WorkerView],
        visits: int,
        *,
        take: bool,
    ) -> None:
        """Take a page of the website's rate for a single call from the IP group, or
        raise ``SiteBusyError``. The pages of runs go first. ``visits``: the calls from there that
        are on their way to the website; ``take``: False only looks."""
        now, key = self._now(), (site.host, group)
        with self._database.read() as session:
            pause = session.get(SitePause, site.host)
            if pause is not None and pause.until > now:
                raise SiteBusyError(pause.until)
            waits = exists().where(
                Task.run_id == Run.id,
                Task.state == "queued",
                Task.host == site.host,
                Task.not_before.is_(None) | (Task.not_before <= now),
            )
            if session.scalar(select(Run.id).where(Run.state == "active", waits).limit(1)):
                raise SiteBusyError(now + BEHIND_PAGES)
            in_work = session.scalar(
                select(func.count())
                .select_from(Task)
                .where(
                    Task.state == "sent",
                    Task.host == site.host,
                    Task.worker_id.in_([one.id for one in workers if one.group == group]),
                )
            )
            limit = _tightened(session, {site.host: site.limit})[site.host]
        if (in_work or 0) + visits >= limit.pages_at_once:
            raise SiteBusyError(now + BEHIND_PAGES)
        at = self._book.next_token(key, limit, now)
        if at > now:
            raise SiteBusyError(at)
        if take:
            self._book.take(key, limit, now)

    def has_pages_for(self, worker: WorkerView) -> bool:
        """Whether the worker has pages of runs in work or could get one now, if it had room."""
        now = self._now()
        paused = select(SitePause.host).where(SitePause.until > now)
        waits = exists().where(
            Task.run_id == Run.id,
            Task.state == "queued",
            Task.not_before.is_(None) | (Task.not_before <= now),
            Task.host.not_in(paused),
        )
        with self._database.read() as session:
            in_work = select(Task.id).where(Task.state == "sent", Task.worker_id == worker.id)
            if session.scalar(in_work.limit(1)) is not None:
                return True
            mode = func.json_extract(Run.options, "$.mode")
            runs = session.execute(
                select(Run.contract, mode, Source.worker_ids)
                .outerjoin(Source, Source.id == Run.source_id)
                .where(Run.state == "active", waits)
            )
            return any(
                (worker.can_unblock or not contract)
                and (worker.features.browser or mode != "browser")
                and (chosen is None or worker.id in chosen)
                for contract, mode, chosen in runs
            )

    # Reading

    def _read(
        self,
        session: Session,
        workers: Sequence[WorkerView],
        ready: set[int],
        offers: Mapping[int, Offer],
        visits: Mapping[SiteGroup, int],
        now: datetime,
    ) -> tuple[PlanInput | None, datetime | None]:
        in_work = session.execute(
            select(Task.host, Task.worker_id, func.count())
            .where(Task.state == "sent")
            .group_by(Task.host, Task.worker_id)
        ).all()
        slots = _slots(session, workers, ready, offers, in_work)
        if not slots:
            return None, None
        orders = self._orders(session)
        if not orders:
            return None, None

        paused = {
            pause.host: pause.until
            for pause in session.scalars(select(SitePause).where(SitePause.until > now))
        }
        groups_of = {one.id: one.group for one in workers}
        used: Counter[SiteGroup] = Counter(visits)
        for host, worker_id, count in in_work:
            if worker_id in groups_of:
                used[host, groups_of[worker_id]] += count

        def free_at(host: str, limit: SiteLimit, groups: set[str]) -> datetime | None:
            """When one of the groups may send the website a page; None: not before one of its
            pages there is done."""
            return min(
                (
                    self._book.next_token((host, group), limit, now)
                    for group in groups
                    if used[host, group] < limit.pages_at_once
                ),
                default=None,
            )

        # Only the groups count that have a worker with room for the run: another one may well
        # have a token, but nobody to use it.
        groups = {order.id: {one.group for one in slots if order.run.fits(one)} for order in orders}
        times: list[datetime] = list(paused.values())
        # A batch that waits for more pages goes out then.
        times += [one.fill_until for one in slots if one.fill_until and one.fill_until > now]
        found: list[_Sites] = []
        for order in orders:
            hosts, unseen = self._sites(session, order.id)
            open_hosts: list[str] = []
            later: list[datetime] = []
            for host in hosts:
                if host in paused:
                    later.append(paused[host])
                    continue
                at = free_at(host, order.limit, groups[order.id])
                if at is not None and at <= now:
                    open_hosts.append(host)
                    continue
                later.append(at or now)  # a page that is in work there can be done at any time
                if at is not None:
                    times.append(at)
            more_at = min(later, default=None)
            found.append(_Sites(order, open_hosts, hosts[-1] if hosts else "", unseen, more_at))

        # Runs that cannot get anything now leave their share to the others.
        room = sum(one.free_pages for one in slots)
        going = sum(bool(one.open) for one in found)
        most = max(_LEAST_PAGES, math.ceil(2 * room / max(going, 1)))
        runs: list[PlanRun] = []
        for one in found:
            chosen = one.open[:most]
            cut = len(one.open) > most
            self._after[one.order.id] = chosen[-1] if cut else one.last
            if one.unseen or cut:
                times.append(now + _SCAN_AGAIN)
            if chosen:
                pages = _pages(session, one.order.id, chosen, now, most)
                more_at = now if one.unseen or cut else one.more_at
                runs.append(replace(one.order.run, candidates=pages, more_at=more_at))

        limits = _limits(session, orders, runs)
        all_groups = {one.group for one in slots}
        sites = {
            host: PlanSite(
                limit,
                groups={
                    group: GroupUse(
                        self._book.tokens((host, group), limit, now),
                        used[host, group],
                        self._book.last_sent((host, group)),
                    )
                    for group in all_groups
                },
            )
            for host, limit in limits.items()
        }
        for run in runs:
            for host in {page.host for page in run.candidates}:
                # A stricter run can empty a bucket that looked good to this one.
                at = free_at(host, limits[host], groups[run.id])
                if at is not None and at > now:
                    times.append(at)
        retry_at = session.scalar(
            select(func.min(Task.not_before)).where(Task.state == "queued", Task.not_before > now)
        )
        if retry_at is not None:
            times.append(retry_at)
        return PlanInput(now, slots, runs, sites), min(times, default=None)

    def _orders(self, session: Session) -> list[_Order]:
        """The active runs with waiting pages; who has waited longest for a worker comes first."""
        waiting = (
            select(Task.id).where(Task.run_id == Run.id, Task.state == "queued").limit(1).exists()
        )
        rows = session.execute(
            select(
                Run.id,
                Run.contract,
                func.json_extract(Run.options, "$.mode").label("mode"),
                Run.pages_per_minute,
                Run.pages_at_once,
                Source.worker_ids,
            )
            .outerjoin(Source, Source.id == Run.source_id)
            .where(Run.state == "active", waiting)
            .order_by(Run.id)
        ).all()
        ids = {row.id for row in rows}
        self._served = {one: turn for one, turn in self._served.items() if one in ids}
        self._after = {one: host for one, host in self._after.items() if one in ids}
        orders = [
            _Order(
                PlanRun(
                    *(row.id, ()),
                    contract=row.contract,
                    browser=row.mode == "browser",
                    worker_ids=None if row.worker_ids is None else frozenset(row.worker_ids),
                ),
                SiteLimit(row.pages_per_minute, row.pages_at_once),
            )
            for row in rows
        ]
        return sorted(orders, key=lambda one: self._served.get(one.id, 0))

    def _sites(self, session: Session, run_id: int) -> tuple[list[str], bool]:
        """Websites of the run with waiting pages, from where the last round ended, and whether
        there are more."""
        after = self._after.get(run_id, "")
        given = {"run_id": run_id, "after": after, "most": _SCAN_SITES}
        hosts = list(session.scalars(_SITES, given))
        if after and len(hosts) < _SCAN_SITES:
            start = session.scalars(_SITES, given | {"after": ""})
            hosts += [host for host in start if host <= after]
        return hosts[:_SCAN_SITES], len(hosts) >= _SCAN_SITES

    # Writing

    def _send(
        self, assignments: Sequence[Assignment], contracts: Mapping[int, bool], now: datetime
    ) -> list[Batch]:
        """Write down that the pages are sent, before they are: after a crash nobody has to guess
        which pages may be at a worker. Pages of a run that a user has just stopped stay, and those
        of one whose contract mode is not that of the plan any more, by ``contracts``, or whose
        source has just chosen other workers: another worker may have to read them."""
        batches: list[Batch] = []
        with self._database.write() as session:
            runs = _options(session, {one.run_id for one in assignments})
            chosen = _chosen_workers(session, runs.keys())
            known = _known_workers(session, {one.worker_id for one in assignments})
            for one in assignments:
                if one.run_id not in runs or one.worker_id not in known:
                    continue
                if runs[one.run_id].contract != contracts[one.run_id]:
                    continue
                if one.worker_id not in chosen.get(one.run_id, known):
                    continue
                # The state is no condition of the query: SQLite would go through all queued ones.
                found = session.execute(
                    select(Task.id, Task.url, Task.state)
                    .where(Task.id.in_(one.task_ids))
                    .order_by(Task.id)
                ).all()
                pages = [page for page in found if page.state == "queued"]
                if not pages:
                    continue
                row = WorkerJob(worker_id=one.worker_id, run_id=one.run_id, created_at=now)
                session.add(row)
                session.flush()
                session.connection().execute(
                    update(Task)
                    .where(Task.id == bindparam("task_id"))
                    .values(
                        state="sent",
                        worker_id=one.worker_id,
                        job_row_id=row.id,
                        item_index=bindparam("item"),
                        sent_at=now,
                        not_before=None,
                    ),
                    [{"task_id": page.id, "item": item} for item, page in enumerate(pages)],
                )
                urls = tuple(page.url for page in pages)
                batches.append(Batch(row.id, one.worker_id, one.run_id, urls, runs[one.run_id]))
        return batches


def _slots(
    session: Session,
    workers: Sequence[WorkerView],
    ready: set[int],
    offers: Mapping[int, Offer],
    in_work: Iterable[tuple[str, int | None, int]],
) -> list[PlanWorker]:
    """The workers that have room."""
    pages: Counter[int | None] = Counter()
    for _, worker_id, count in in_work:
        pages[worker_id] += count
    jobs = Counter(
        session.scalars(select(WorkerJob.worker_id).where(WorkerJob.closed_at.is_(None)))
    )

    def free_pages(worker: WorkerView) -> int:
        free, most = worker.max_pages - pages[worker.id], offers.get(worker.id, Offer()).pages
        return free if most is None else min(free, most)

    def free_jobs(worker_id: int) -> int:
        offer = offers.get(worker_id, Offer())
        free = MAX_OPEN_JOBS - jobs[worker_id] - offer.closing
        return free if offer.requests is None else min(free, offer.requests)

    slots = [
        PlanWorker(
            id=one.id,
            group=one.group,
            free_pages=free_pages(one),
            free_jobs=free_jobs(one.id),
            in_work=pages[one.id],
            can_unblock=one.can_unblock,
            has_browser=one.features.browser,
            fill_until=offers.get(one.id, Offer()).fill_until,
            batch_pages=min(max(one.limits.batch_max_urls or MAX_BATCH_URLS, 1), MAX_BATCH_URLS),
        )
        for one in workers
        if one.id in ready
    ]
    return [one for one in slots if one.free_pages > 0 and one.free_jobs > 0]


def _options(session: Session, run_ids: set[int]) -> dict[int, ExtractOptions]:
    """The options of those of the runs that are active."""
    options: dict[int, ExtractOptions] = {}
    for run in session.scalars(select(Run).where(Run.id.in_(run_ids), Run.state == "active")):
        try:
            options[run.id] = ExtractOptions.model_validate(run.options)
        except ValidationError:  # written by another version; the other runs go on
            _log.error("run_options_invalid", run_id=run.id)
            run.state = "paused"
    return options


def _known_workers(session: Session, ids: set[int]) -> set[int]:
    return set(session.scalars(select(Worker.id).where(Worker.id.in_(ids), Worker.enabled)))


def _chosen_workers(session: Session, run_ids: Collection[int]) -> dict[int, list[int]]:
    """Of those of the runs whose source has chosen some workers."""
    query = select(Run.id, Source.worker_ids).join(Source, Source.id == Run.source_id)
    rows = session.execute(query.where(Run.id.in_(run_ids), Source.worker_ids.is_not(None)))
    return {run_id: chosen for run_id, chosen in rows if chosen is not None}


def _pages(
    session: Session, run_id: int, hosts: list[str], now: datetime, most: int
) -> list[Candidate]:
    each = math.ceil(most / len(hosts))
    given = {"run_id": run_id, "hosts": json.dumps(hosts), "now": now, "most": each}
    pages: dict[str, list[Candidate]] = {host: [] for host in hosts}
    for task_id, host, error_code in session.execute(_PAGES, given):
        if len(pages[host]) < each:
            alone = error_code == UNREADABLE.code
            pages[host].append(Candidate(task_id, host, alone=alone))
    return list(chain.from_iterable(pages.values()))


def _limits(
    session: Session, orders: Sequence[_Order], runs: Sequence[PlanRun]
) -> dict[str, SiteLimit]:
    """For every website of the candidates the strictest limit of the runs that touch it."""
    limit_of = {one.id: one.limit for one in orders}
    limits: dict[str, SiteLimit] = {}
    for run in runs:
        for host in {page.host for page in run.candidates}:
            limits[host] = _stricter(limits.get(host), limit_of[run.id])
    return _tightened(session, limits)


def _tightened(session: Session, given: dict[str, SiteLimit]) -> dict[str, SiteLimit]:
    """The limits of the websites together with those of all active runs that touch them."""
    limits = dict(given)
    per_minute = max((one.pages_per_minute for one in limits.values()), default=0)
    at_once = max((one.pages_at_once for one in limits.values()), default=0)
    strict = session.scalars(
        select(Run.id).where(
            Run.state == "active",
            (Run.pages_per_minute < per_minute) | (Run.pages_at_once < at_once),
        )
    ).all()
    if strict:
        names = {"hosts": json.dumps(list(limits)), "run_ids": json.dumps(list(strict))}
        for host, least, once in session.execute(_STRICTEST, names):
            limits[host] = _stricter(limits[host], SiteLimit(least, once))
    return limits


def _stricter(first: SiteLimit | None, second: SiteLimit) -> SiteLimit:
    if first is None:
        return second
    return SiteLimit(
        min(first.pages_per_minute, second.pages_per_minute),
        min(first.pages_at_once, second.pages_at_once),
    )

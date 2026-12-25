"""Which page goes to which worker. A pure function: no clock, no database, no memory.

A batch costs a worker the same few requests however many pages it has. So when these are scarce, a
small one waits some seconds for more pages (``PlanWorker.fill_until``), unless none can come.
"""

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from harvester.queue.limits import SiteLimit
from harvester.workers.client import MAX_BATCH_URLS


@dataclass(frozen=True)
class PlanWorker:
    """A worker and what it can still take. ``ready``: neither off, limited, faulty nor
    unreachable."""

    id: int
    group: str
    free_pages: int
    free_jobs: int
    in_work: int = 0  # pages, whose room gets free
    ready: bool = True
    batch_pages: int = MAX_BATCH_URLS  # an operator can allow fewer
    can_unblock: bool = False
    has_browser: bool = False
    fill_until: datetime | None = None  # before that a batch that can still grow does not go out


@dataclass(frozen=True)
class Candidate:
    """A page that waits. ``alone``: it gets a batch of its own, since the last one with it could
    not be read."""

    id: int
    host: str
    not_before: datetime | None = None
    alone: bool = False


@dataclass(frozen=True)
class PlanRun:
    """A run with the next pages of some of its websites, each website's in order."""

    id: int
    candidates: Sequence[Candidate]
    active: bool = True
    contract: bool = False
    browser: bool = False  # its pages are read in a browser
    worker_ids: frozenset[int] | None = None  # the workers that its source has chosen; None: all
    more_at: datetime | None = None  # when other pages than the candidates may go out, if soon

    def fits(self, worker: PlanWorker) -> bool:
        """Whether the worker is able to read its pages, and may."""
        return (
            (self.worker_ids is None or worker.id in self.worker_ids)
            and (worker.can_unblock or not self.contract)
            and (worker.has_browser or not self.browser)
        )


@dataclass(frozen=True)
class GroupUse:
    """What an IP group does at a website."""

    tokens: float  # of the bucket in `RateBook`
    in_work: int = 0
    last_sent: datetime | None = None


@dataclass(frozen=True)
class PlanSite:
    """A website with the strictest limit of the runs that touch it. A group that is not in
    ``groups`` has never sent it a page."""

    limit: SiteLimit
    paused_until: datetime | None = None
    groups: Mapping[str, GroupUse] = field(default_factory=dict)


@dataclass(frozen=True)
class PlanInput:
    now: datetime
    workers: Sequence[PlanWorker]
    runs: Sequence[PlanRun]  # in the order of their turns
    sites: Mapping[str, PlanSite]  # every website of the candidates


@dataclass(frozen=True)
class Assignment:
    """One batch."""

    worker_id: int
    run_id: int
    task_ids: tuple[int, ...]


@dataclass
class _Room:
    """What is left of a worker during the plan."""

    worker: PlanWorker
    pages: int
    jobs: int


@dataclass
class _Use:
    """What is left of a website for one group during the plan."""

    pages: int
    turn: tuple[int, float]  # smaller: longer ago
    sent: int = 0  # by this plan


class _Plan:
    def __init__(self, given: PlanInput) -> None:
        self._given = given
        self._rooms = [
            _Room(one, one.free_pages, one.free_jobs)
            for one in given.workers
            if one.ready and one.free_pages > 0 and one.free_jobs > 0
        ]
        self._use: dict[tuple[str, str], _Use] = {}
        self._open: dict[tuple[int, int], list[int]] = {}  # the batch being filled, by worker, run
        self._full: list[Assignment] = []
        self._turn = 0

    def make(self) -> list[Assignment]:
        # Runs take turns, one page each, and so do the websites within a run.
        turns = deque((run, sites) for run in self._given.runs if (sites := self._sites(run)))
        while turns and self._rooms:
            run, sites = turns.popleft()
            if self._place_one(run, sites):
                turns.append((run, sites))
        rest = [
            Assignment(*key, tuple(ids)) for key, ids in self._open.items() if not self._waits(*key)
        ]
        return sorted(self._full + rest, key=lambda one: one.task_ids[0])

    def _waits(self, worker_id: int, run_id: int) -> bool:
        """Whether the batch being filled should wait for more pages."""
        now = self._given.now
        worker = next(one for one in self._given.workers if one.id == worker_id)
        until = worker.fill_until
        if until is None or until <= now:
            return False
        if not worker.in_work and all(one.worker is not worker for one in self._rooms):
            return False  # as many pages as it ever takes
        run = next(one for one in self._given.runs if one.id == run_id)
        if run.more_at is not None and run.more_at < until:
            return True
        placed = {one for ids in self._open.values() for one in ids}
        placed.update(one for full in self._full for one in full.task_ids)
        hosts = {page.host for page in run.candidates if page.id not in placed and not page.alone}
        return any(self._gives_more(host, worker.group, until) for host in hosts)

    def _gives_more(self, host: str, group: str, until: datetime) -> bool:
        """Whether the group may send the website another page before ``until``, after those of
        this plan. A page that is in work there now may be done by then."""
        site = self._given.sites[host]
        if site.paused_until is not None and site.paused_until >= until:
            return False
        known = site.groups.get(group) or GroupUse(site.limit.burst)
        sent = 0 if (use := self._use.get((host, group))) is None else use.sent
        if not known.in_work and sent >= site.limit.pages_at_once:
            return False
        seconds = (until - self._given.now).total_seconds()
        return known.tokens - sent + seconds * site.limit.pages_per_minute / 60 >= 1

    def _sites(self, run: PlanRun) -> deque[deque[Candidate]]:
        """The pages that may go out now, by website."""
        now = self._given.now
        sites: dict[str, deque[Candidate]] = {}
        for page in run.candidates if run.active else ():
            paused_until = self._given.sites[page.host].paused_until
            if (paused_until is None or paused_until <= now) and (
                page.not_before is None or page.not_before <= now
            ):
                sites.setdefault(page.host, deque()).append(page)
        return deque(sites.values())

    def _place_one(self, run: PlanRun, sites: deque[deque[Candidate]]) -> bool:
        """Give the next page of the run to a worker. A website that nobody can visit now is
        dropped, since nothing gets free during the plan."""
        while sites:
            pages = sites.popleft()
            room = self._room_for(run, pages[0])
            if room is None:
                continue
            self._assign(run, pages.popleft(), room)
            if pages:
                sites.append(pages)
            return True
        return False

    def _room_for(self, run: PlanRun, page: Candidate) -> _Room | None:
        """The group that has waited longest, and in it the worker with the most room."""
        best: tuple[tuple[int, float], int, int] | None = None
        found: _Room | None = None
        for room in self._rooms:
            worker = room.worker
            if not run.fits(worker):
                continue
            if room.jobs == 0 and (page.alone or (worker.id, run.id) not in self._open):
                continue
            use = self._use_of(page.host, worker.group)
            if use.pages < 1:
                continue
            rank = (use.turn, -room.pages, worker.id)
            if best is None or rank < best:
                best, found = rank, room
        return found

    def _use_of(self, host: str, group: str) -> _Use:
        use = self._use.get((host, group))
        if use is None:
            site = self._given.sites[host]
            known = site.groups.get(group) or GroupUse(site.limit.burst)
            sent = known.last_sent
            use = self._use[host, group] = _Use(
                min(int(known.tokens), site.limit.pages_at_once - known.in_work),
                (0, 0.0) if sent is None else (1, sent.timestamp()),
            )
        return use

    def _assign(self, run: PlanRun, page: Candidate, room: _Room) -> None:
        worker = room.worker
        key = (worker.id, run.id)
        if page.alone:
            self._full.append(Assignment(*key, (page.id,)))
            room.jobs -= 1
        else:
            self._add(key, page, room)
        room.pages -= 1
        if room.pages == 0:
            self._rooms.remove(room)
        use = self._use[page.host, worker.group]
        use.pages -= 1
        use.sent += 1
        self._turn += 1
        use.turn = (2, self._turn)

    def _add(self, key: tuple[int, int], page: Candidate, room: _Room) -> None:
        """Put the page into the batch that is being filled, or begin one."""
        if key not in self._open:
            self._open[key] = []
            room.jobs -= 1
        batch = self._open[key]
        batch.append(page.id)
        if len(batch) == room.worker.batch_pages:
            self._full.append(Assignment(*key, tuple(batch)))
            del self._open[key]


def plan(given: PlanInput) -> list[Assignment]:
    """Distribute the waiting pages. The batches come in the order of their first pages; each has
    1 to 20 pages of one run."""
    return _Plan(given).make()

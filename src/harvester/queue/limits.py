"""Rates in memory: pages per website and IP group, and requests per worker. No clock of its own."""

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

BURST_SECONDS: Final = 10  # a bucket holds so many seconds' worth of pages
KEEP: Final = timedelta(hours=1)  # so long the book knows when a group sent a site its last page
_ALMOST_ONE: Final = 1 - 1e-6  # against rounding: a token that is due counts
_MINUTE: Final = timedelta(minutes=1)
_SHARE: Final = 0.7  # of the requests that a worker allows
_POLL_SHARE: Final = 0.5  # of these; the rest is for batches, deletions and checks
_POLL_SECONDS: Final = 2.0
_CHECK_SECONDS: Final = 60.0
_CHECK_SHARE: Final = 0.25  # most of these requests that checks may use
_BATCH_REQUESTS: Final = 5  # that a batch may take: to send it, to ask for it, to delete it
_LEAST_REQUESTS: Final = 3  # that every batch takes
_LONGEST_FILL: Final = 10.0  # seconds
_CALL_SHARE: Final = 0.25  # what single calls get of them when others want them, too
_VISIT_SHARE: Final = 0.1  # what visits for screenshots get of them when a harvest wants them
_VISIT_REQUESTS: Final = 2  # that such a visit takes: for the screenshot and for its file
_FREE_VISIT_SHARE: Final = 0.3  # without a harvest; the rest lets the next one begin at once

type SiteGroup = tuple[str, str]  # a website and the IP group that visits it


@dataclass(frozen=True)
class SiteLimit:
    """What one website gets from one IP group."""

    pages_per_minute: int
    pages_at_once: int

    @property
    def burst(self) -> float:
        return max(1.0, self.pages_per_minute * BURST_SECONDS / 60)


@dataclass
class _Bucket:
    tokens: float
    at: datetime


class RateBook:
    """A token bucket per website and IP group. One that is not in the book is full."""

    def __init__(self) -> None:
        self._buckets: dict[SiteGroup, _Bucket] = {}

    def __len__(self) -> int:
        return len(self._buckets)

    def tokens(self, key: SiteGroup, limit: SiteLimit, now: datetime) -> float:
        bucket = self._buckets.get(key)
        if bucket is None:
            return limit.burst
        bucket.at = min(bucket.at, now)  # the clock may have been set back
        seconds = (now - bucket.at).total_seconds()
        tokens = min(limit.burst, bucket.tokens + seconds * limit.pages_per_minute / 60)
        return math.ceil(tokens) if math.ceil(tokens) - tokens < 1 - _ALMOST_ONE else tokens

    def take(self, key: SiteGroup, limit: SiteLimit, now: datetime) -> None:
        """One page is sent."""
        self._buckets[key] = _Bucket(max(self.tokens(key, limit, now) - 1, 0.0), now)

    def next_token(self, key: SiteGroup, limit: SiteLimit, now: datetime) -> datetime:
        missing = 1 - self.tokens(key, limit, now)
        return now + timedelta(seconds=max(missing, 0.0) * 60 / limit.pages_per_minute)

    def last_sent(self, key: SiteGroup) -> datetime | None:
        bucket = self._buckets.get(key)
        return None if bucket is None else bucket.at

    def replay(self, sent: Iterable[tuple[SiteGroup, SiteLimit, datetime]]) -> None:
        """Enter what was sent before a restart, in any order."""
        for key, limit, moment in sorted(sent, key=lambda one: one[2]):
            self.take(key, limit, moment)

    def prune(self, now: datetime) -> None:
        """Forget the buckets that have long been full."""
        self._buckets = {key: one for key, one in self._buckets.items() if now - one.at < KEEP}


class RequestBudget:
    """At most 70 % of the requests that a worker allows, in any 60 seconds."""

    def __init__(self) -> None:
        self.per_minute: int | None = None  # of the worker; None: no limit
        self.kept = 0  # free requests that are promised to batches
        self._taken: deque[datetime] = deque()
        self._visit_at: datetime | None = None  # when the last visit began

    @property
    def _allowed(self) -> int | None:
        return None if self.per_minute is None else max(1, int(self.per_minute * _SHARE))

    def free_at(self, now: datetime, count: int = 1) -> datetime:
        """When ``count`` requests may go out, or as many as are ever allowed: ``now``, or
        later."""
        while self._taken and self._taken[0] + _MINUTE <= now:
            self._taken.popleft()
        allowed = self._allowed
        if allowed is None:
            return now
        left = max(allowed - count, 0)  # that may still count then
        return now if len(self._taken) <= left else self._taken[-left - 1] + _MINUTE

    def free(self, now: datetime) -> int | None:
        """How many requests may go out now; None: any number."""
        self.free_at(now)  # drops what is over
        allowed = self._allowed
        return None if allowed is None else max(allowed - len(self._taken), 0)

    def may_take(self, now: datetime) -> bool:
        """Whether a request may go out now that is no batch."""
        free = self.free(now)
        return free is None or free > self.kept

    def take(self, now: datetime) -> None:
        self.free_at(now)  # drops what is over
        self._taken.append(now)

    def poll_seconds(self, jobs: int) -> float:
        """How often one of ``jobs`` jobs is asked for."""
        allowed = self._allowed
        if allowed is None:
            return _POLL_SECONDS
        return max(_POLL_SECONDS, 60 * jobs / (allowed * _POLL_SHARE))

    def fill_seconds(self) -> float:
        """How long after a batch the next small one waits for more pages: as long as the worker
        needs to allow the requests of a batch again, within bounds."""
        allowed = self._allowed
        return 0.0 if allowed is None else min(60 * _BATCH_REQUESTS / allowed, _LONGEST_FILL)

    def most_pages(self, batch: int) -> float:
        """How many pages per minute the requests allow at most, with ``batch`` pages in each."""
        allowed = self._allowed
        return math.inf if allowed is None else allowed / _LEAST_REQUESTS * batch

    def call_seconds(self) -> float:
        """How often a single call may go before everything else, and how often a caller that
        waits for something should ask."""
        allowed = self._allowed
        return (
            _POLL_SECONDS if allowed is None else max(_POLL_SECONDS, 60 / (allowed * _CALL_SHARE))
        )

    def begin_visit(self, now: datetime, *, harvest: bool) -> datetime:
        """Begin a visit for a screenshot, which stands behind everything else, and return
        ``now``; or return when to ask again. With a ``harvest`` that may want the requests such
        visits get a small share. Without one they get more, one after the other and not all at
        once, while enough is free beside them."""
        allowed = self._allowed
        if allowed is not None and self._visit_at is not None:
            whole = timedelta(seconds=60 * _VISIT_REQUESTS / allowed)
            at = self._visit_at + whole / _VISIT_SHARE
            if not harvest:
                others = math.ceil(allowed * (1 - _FREE_VISIT_SHARE))
                free_at = self.free_at(now, others + _VISIT_REQUESTS)
                at = min(at, max(self._visit_at + whole / _FREE_VISIT_SHARE, free_at))
            if at > now:
                return at
        self._visit_at = now
        return now

    def check_seconds(self) -> float:
        """How often the worker is asked how it is."""
        allowed = self._allowed
        if allowed is None:
            return _CHECK_SECONDS
        return max(_CHECK_SECONDS, 60 / (allowed * _CHECK_SHARE))

"""Limits on failed attempts, in memory: a restart forgets them."""

import math
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable
from datetime import datetime, timedelta

from harvester.accounts.errors import TooManyAttemptsError


class AttemptLimiter:
    """At most ``limit`` failed attempts per key within a sliding ``window``.

    `check` counts the attempt before its result is known, so parallel attempts cannot pass the
    limit. A failed attempt simply stays counted; after a success the caller takes it back with
    `release` or clears the key with `reset`.

    Keys without a recent attempt are dropped. Beyond ``max_keys`` the key whose last attempt is
    the oldest goes first.
    """

    def __init__(
        self,
        now: Callable[[], datetime],
        *,
        limit: int = 10,
        window: timedelta = timedelta(minutes=15),
        max_keys: int = 10_000,
    ) -> None:
        self._now = now
        self._limit = limit
        self._window = window
        self._max_keys = max_keys
        self._lock = threading.Lock()
        # Ordered by the last attempt; no key is without an attempt.
        self._attempts: OrderedDict[Hashable, deque[datetime]] = OrderedDict()

    def __len__(self) -> int:
        """The number of keys held."""
        with self._lock:
            return len(self._attempts)

    def check(self, key: Hashable) -> datetime:
        """Count an attempt and return its moment, for `release`. When the limit is reached,
        raise ``TooManyAttemptsError`` and count nothing."""
        with self._lock:
            now = self._now()
            self._drop_old(now)
            attempts = self._attempts.setdefault(key, deque())
            # The second: from before the clock was set back.
            while attempts and (attempts[0] <= now - self._window or attempts[0] > now):
                attempts.popleft()
            if len(attempts) >= self._limit:
                wait = attempts[0] + self._window - now
                raise TooManyAttemptsError(max(1, math.ceil(wait.total_seconds())))
            attempts.append(now)
            self._attempts.move_to_end(key)
            if len(self._attempts) > self._max_keys:
                self._attempts.popitem(last=False)
            return now

    def release(self, key: Hashable, moment: datetime) -> None:
        """Take back the attempt that `check` counted at ``moment``."""
        with self._lock:
            attempts = self._attempts.get(key)
            if attempts is None or moment not in attempts:
                return  # a reset was faster
            attempts.remove(moment)
            if not attempts:
                del self._attempts[key]

    def reset(self, key: Hashable) -> None:
        """Forget all attempts of ``key``."""
        with self._lock:
            self._attempts.pop(key, None)

    def reset_where(self, matches: Callable[[Hashable], bool]) -> None:
        """Forget all attempts of every key that ``matches``."""
        with self._lock:
            for key in [key for key in self._attempts if matches(key)]:
                del self._attempts[key]

    def _drop_old(self, now: datetime) -> None:
        while self._attempts:
            key, attempts = next(iter(self._attempts.items()))
            if now - self._window < attempts[-1] <= now:
                return
            del self._attempts[key]

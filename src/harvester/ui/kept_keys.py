"""Keys of workers between two views of the form.

A page never shows a key again, also not the one that was just typed. So that nobody has to type
it twice, the server remembers it for a while, and the form carries only a random token. It
forgets the key once the worker is saved or the admin logs out. Nothing of this is written to the
disk.
"""

import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from harvester.workers.service import CheckResult

_LIFETIME: Final = timedelta(minutes=15)
_MOST: Final = 50


@dataclass(frozen=True)
class KeptKey:
    user_id: int  # only this admin gets it back
    base_url: str  # that ``result`` belongs to
    key: str = field(repr=False)  # empty: the one that the worker has already
    result: CheckResult | None
    until: datetime


class KeptKeys:
    """Safe to use from several threads."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now
        self._lock = threading.Lock()
        self._kept: dict[str, KeptKey] = {}

    def keep(self, user_id: int, base_url: str, key: str, result: CheckResult | None) -> str:
        """Remember a key and what the check of it showed; returns the token."""
        now, token = self._now(), secrets.token_urlsafe(24)
        with self._lock:
            self._forget_old(now)
            self._kept = dict(list(self._kept.items())[-(_MOST - 1) :])  # the oldest come first
            self._kept[token] = KeptKey(user_id, base_url, key, result, now + _LIFETIME)
        return token

    def find(self, user_id: int, token: str) -> KeptKey | None:
        with self._lock:
            self._forget_old(self._now())
            kept = self._kept.get(token)
        return kept if kept is not None and kept.user_id == user_id else None

    def drop(self, token: str) -> None:
        with self._lock:
            self._kept.pop(token, None)

    def drop_all_of(self, user_id: int) -> None:
        with self._lock:
            self._kept = {
                token: kept for token, kept in self._kept.items() if kept.user_id != user_id
            }

    def _forget_old(self, now: datetime) -> None:
        self._kept = {token: kept for token, kept in self._kept.items() if kept.until > now}

"""Uploaded lists between the upload and the choice of their columns.

A list waits on the disk, already read, for an hour at most, and only its user can go on with it.
A restart forgets all of them.
"""

import errno
import json
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from harvester.sources.errors import FileError
from harvester.sources.files import Table

LIFETIME: Final = 3600.0  # seconds
_MOST: Final = 3  # of one user; the oldest one goes
_FIRST_ROWS: Final = 5


@dataclass(frozen=True)
class WaitingList:
    """What the page for the choice shows."""

    token: str
    user_id: int
    name: str  # that the user may keep
    source_id: int | None  # the list that it replaces; None: it becomes a new one
    columns: Sequence[str]
    first_rows: Sequence[Sequence[str]]
    rows: int
    url_column: int | None
    title_column: int | None


class Uploads:
    """Safe to use from several threads. ``creating`` is held while a list becomes a source, so
    that of two clicks the second one finds what the first one has made."""

    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / "uploads"
        self._lock = threading.Lock()
        self._waiting: dict[str, WaitingList] = {}  # the oldest come first
        self._timers: dict[str, threading.Timer] = {}
        self._taken: dict[str, tuple[int, int, float]] = {}  # user, source and until when
        self.creating = threading.Lock()
        if self._folder.is_dir():  # what an earlier process has left
            for path in self._folder.iterdir():
                path.unlink()

    def keep(self, user_id: int, name: str, source_id: int | None, table: Table) -> str:
        """Returns the token for the other methods. `FileError` when the disk is full."""
        token = secrets.token_hex(16)
        waiting = WaitingList(
            token=token,
            user_id=user_id,
            name=name,
            source_id=source_id,
            columns=table.columns,
            first_rows=table.rows[:_FIRST_ROWS],
            rows=len(table.rows),
            url_column=table.url_column,
            title_column=table.title_column,
        )
        path = self._path(token)
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(table)), "utf-8")
        except OSError as error:
            path.unlink(missing_ok=True)
            if error.errno in (errno.ENOSPC, errno.EDQUOT):
                raise FileError("disk_full") from None
            raise
        timer = threading.Timer(LIFETIME, self.drop, [token])
        timer.daemon = True
        with self._lock:
            mine = [one for one, kept in self._waiting.items() if kept.user_id == user_id]
            self._waiting[token], self._timers[token] = waiting, timer
        timer.start()
        for old in mine[: 1 - _MOST]:
            self.drop(old)
        return token

    def find(self, user_id: int, token: str) -> WaitingList | None:
        waiting = self._waiting.get(token)
        return waiting if waiting is not None and waiting.user_id == user_id else None

    def table(self, waiting: WaitingList) -> Table | None:
        """The whole list; None when it has just gone."""
        try:
            return Table(**json.loads(self._path(waiting.token).read_text("utf-8")))
        except FileNotFoundError:
            return None

    def drop(self, token: str) -> None:
        """Forget a list."""
        with self._lock:
            known = self._waiting.pop(token, None) is not None
            timer = self._timers.pop(token, None)
        if timer is not None:
            timer.cancel()
        if known:
            self._path(token).unlink(missing_ok=True)

    def took(self, waiting: WaitingList, source_id: int) -> None:
        """The list has become the pages of this source. That is known for an hour, too."""
        now = time.monotonic()
        with self._lock:
            self._taken = {token: one for token, one in self._taken.items() if one[2] > now}
            self._taken[waiting.token] = (waiting.user_id, source_id, now + LIFETIME)
        self.drop(waiting.token)

    def source_of(self, user_id: int, token: str) -> int | None:
        """The source that a list of the user has become."""
        owner, source_id, until = self._taken.get(token, (0, 0, 0.0))
        return source_id if owner == user_id and time.monotonic() < until else None

    def _path(self, token: str) -> Path:
        return self._folder / f"{token}.json"

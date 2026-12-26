"""Uploaded lists between the upload and the choice of their columns.

A list waits on the disk, already read, for an hour at most, and only its user can go on with it.
A restart forgets all of them.
"""

import json
import secrets
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Final

from harvester import disk
from harvester.sources.errors import FileError
from harvester.sources.files import Table
from harvester.workers.client import Format

_FOLDER: Final = "uploads"
LIFETIME: Final = 3600.0  # seconds
_MOST: Final = 3  # of one user; the oldest one goes
_FIRST_ROWS: Final = 5
_LONG: Final = 100  # characters


def receive_on_disk(data_dir: Path) -> None:
    """Let what comes in wait on the disk of the data: ``/tmp`` of the container is memory, which
    a few large files at once would fill."""
    folder = data_dir / _FOLDER
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    tempfile.tempdir = str(folder)


@dataclass(frozen=True)
class OrderWish:
    """What somebody wants of a list that is read once."""

    format: Format
    with_metadata: bool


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
    order: OrderWish | None = None  # it is read once, and at once


class Uploads:
    """Safe to use from several threads. ``creating`` is held while a list becomes a source, so
    that of two clicks the second one finds what the first one has made. ``reading`` is held as
    long as a whole list is in memory: two large ones at once would be too much for a small
    server, so the second one waits."""

    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / _FOLDER
        self._lock = threading.Lock()
        self._waiting: dict[str, WaitingList] = {}  # the oldest come first
        self._timers: dict[str, threading.Timer] = {}
        self._taken: dict[str, tuple[int, int, float]] = {}  # user, source and until when
        self.creating = threading.Lock()
        self.reading = threading.Lock()  # taken before ``creating``
        if self._folder.is_dir():  # what an earlier process has left
            for path in self._folder.iterdir():
                path.unlink()

    def keep(
        self,
        user_id: int,
        name: str,
        source_id: int | None,
        table: Table,
        order: OrderWish | None = None,
    ) -> str:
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
            order=order,
        )
        path = self._path(token)
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if disk.is_full(self._folder):
                raise disk.full_error()
            _write(path, table)
        except OSError as error:
            path.unlink(missing_ok=True)
            if disk.is_full_error(error):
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
            return _read(self._path(waiting.token))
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


class KeptFile:
    """The last file of each user that waits for a choice, for an hour at most. Safe to use from
    several threads. Its folder is that of `Uploads`, which empties it at the start."""

    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / _FOLDER
        self._lock = threading.Lock()
        self._tokens: dict[int, str] = {}  # by the user, as are the timers
        self._timers: dict[int, threading.Timer] = {}

    def keep(self, user_id: int, content: bytes) -> str:
        """Returns the token for `read`. `FileError` when the disk is full."""
        token = secrets.token_hex(16)
        path = self._path(token)
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if disk.is_full(self._folder):
                raise disk.full_error()
            path.write_bytes(content)
        except OSError as error:
            path.unlink(missing_ok=True)
            if disk.is_full_error(error):
                raise FileError("disk_full") from None
            raise
        timer = threading.Timer(LIFETIME, self.drop, [user_id, token])
        timer.daemon = True
        with self._lock:
            old, old_timer = self._tokens.get(user_id), self._timers.get(user_id)
            self._tokens[user_id], self._timers[user_id] = token, timer
        timer.start()
        if old_timer is not None:
            old_timer.cancel()
        if old is not None:
            self._path(old).unlink(missing_ok=True)
        return token

    def read(self, user_id: int, token: str) -> bytes | None:
        """None: it is not there any more, or it is somebody else's."""
        if not token or self._tokens.get(user_id) != token:
            return None
        try:
            return self._path(token).read_bytes()
        except FileNotFoundError:
            return None

    def drop(self, user_id: int, token: str) -> None:
        with self._lock:
            if self._tokens.get(user_id) != token:
                return
            del self._tokens[user_id]
            timer = self._timers.pop(user_id)
        timer.cancel()
        self._path(token).unlink(missing_ok=True)

    def _path(self, token: str) -> Path:
        return self._folder / f"{token}.zip"


# Row by row, since one text for all of them would be several times as large as the list.


def _write(path: Path, table: Table) -> None:
    head = [table.columns, table.url_column, table.title_column]
    with path.open("w", encoding="utf-8") as file:
        numbers = table.numbers or range(1, len(table.rows) + 1)
        rows = (
            [number, row, list(table.links.get(index, {}).items())]
            for index, (number, row) in enumerate(zip(numbers, table.rows, strict=True))
        )
        for line in chain([head], rows):
            file.write(json.dumps(line) + "\n")


def _read(path: Path) -> Table:
    known: dict[str, str] = {}  # a long text that many cells share is there once

    def shared(cell: str) -> str:
        return known.setdefault(cell, cell) if len(cell) >= _LONG else cell

    with path.open(encoding="utf-8") as file:
        columns, url_column, title_column = json.loads(next(file))
        rows, numbers, links = [], [], {}
        for index, line in enumerate(file):
            number, row, led = json.loads(line)
            rows.append([shared(cell) for cell in row])
            numbers.append(number)
            if led:
                links[index] = dict(led)
    return Table(columns, rows, url_column, title_column, numbers, links)

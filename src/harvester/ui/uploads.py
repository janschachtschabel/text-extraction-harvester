"""Uploaded lists between the upload and the choice of their columns.

A list waits on the disk, already read, for an hour at most, and only its user can go on with it.
A restart forgets all of them.
"""

import json
import secrets
import threading
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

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
    """Safe to use from several threads."""

    def __init__(self, data_dir: Path) -> None:
        self._folder = data_dir / "uploads"
        self._lock = threading.Lock()
        self._waiting: dict[str, WaitingList] = {}  # the oldest come first
        if self._folder.is_dir():  # what an earlier process has left
            for path in self._folder.iterdir():
                path.unlink()

    def keep(self, user_id: int, name: str, source_id: int | None, table: Table) -> str:
        """Returns the token for the other methods."""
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
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._path(token).write_text(json.dumps(asdict(table)), "utf-8")
        with self._lock:
            mine = [one for one, kept in self._waiting.items() if kept.user_id == user_id]
            self._waiting[token] = waiting
        for old in mine[: 1 - _MOST]:
            self.drop(old)
        timer = threading.Timer(LIFETIME, self.drop, [token])
        timer.daemon = True
        timer.start()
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

    def drop(self, token: str) -> bool:
        """Forget a list. Only one caller gets True, so only one goes on with it."""
        with self._lock:
            known = self._waiting.pop(token, None) is not None
        if known:
            self._path(token).unlink(missing_ok=True)
        return known

    def _path(self, token: str) -> Path:
        return self._folder / f"{token}.json"

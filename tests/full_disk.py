"""A disk that becomes full and has room again, for the database alone: SQLite's own error."""

import errno
import os
import shutil
import sqlite3
from typing import Final, NamedTuple

import pytest
from sqlalchemy import Connection, event
from sqlalchemy.exc import OperationalError

from harvester.db import Database

_NO_LIMIT: Final = 2**31 - 2


class DiskOfDatabase:
    """While ``full``, the file of the database cannot grow, which SQLite reports as it does on a
    full disk. Use `room` for what looks at the space before."""

    def __init__(self, database: Database) -> None:
        self.full = False
        engine = database.engine

        @event.listens_for(engine, "begin")
        def on_begin(connection: Connection) -> None:
            limit = 1 if self.full else _NO_LIMIT  # below the size of the file: that size
            connection.exec_driver_sql(f"PRAGMA max_page_count = {limit}")

    def room(self) -> bool:
        return not self.full


class Usage(NamedTuple):
    total: int
    used: int
    free: int


def set_free(monkeypatch: pytest.MonkeyPatch, free: int, total: int = 10**12) -> None:
    """What the system says about every disk."""
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(total, total - free, free))


def no_space() -> OSError:
    return OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def no_space_in_the_database() -> OperationalError:
    error = sqlite3.OperationalError("database or disk is full")
    error.sqlite_errorcode = sqlite3.SQLITE_FULL
    return OperationalError("INSERT", None, error)


def locked() -> OperationalError:
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return OperationalError("BEGIN IMMEDIATE", None, error)

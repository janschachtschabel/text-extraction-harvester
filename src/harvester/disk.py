"""The space in the data folder: how much is left, what takes it, and when it is too little.

Below ``KEEP_FREE`` nothing large is written any more: no page is read, no file built, no picture
taken. What is left is for the database, so that logins and the pages go on, and an admin can make
room. Then everything goes on by itself.

Others may use the disk to the last byte all the same, and then not even a login can be stored. For
that there is a reserve: a file that holds some space, and that goes when it is needed.
"""

import errno
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

KEEP_FREE: Final = 100_000_000  # bytes
_LOW: Final = 1_000_000_000  # from here on the admins are told
_LOW_SHARE: Final = 0.05  # of the whole disk
_RESERVE_FILE: Final = "reserve"
_RESERVE: Final = 20_000_000  # bytes; enough for logins and for the way to more room
_NOTHING: Final = 1_000_000  # with less free an error of the database is one of the disk
_NO_SPACE: Final = frozenset({errno.ENOSPC, errno.EDQUOT})
# The second one: without room for the index of the write-ahead log.
_SQLITE_FULL: Final = frozenset({sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR_SHMSIZE})

type HasRoom = Callable[[], bool]


@dataclass(frozen=True)
class Space:
    """In bytes. ``free`` and ``total`` are those of the disk, which others may use as well."""

    free: int
    total: int
    database: int
    previews: int
    files: int  # for downloads and stable links, and uploaded lists
    backups: int  # with what a restore has set aside

    @property
    def is_low(self) -> bool:
        return _is_low(self.free, self.total)

    @property
    def is_full(self) -> bool:
        return self.free < KEEP_FREE


def is_full(folder: Path) -> bool:
    """Whether nothing large may be written. False if that cannot be read."""
    try:
        return shutil.disk_usage(folder).free < KEEP_FREE
    except OSError as error:
        return is_full_error(error)


def room_in(folder: Path) -> HasRoom:
    """For the services that pause while there is no room."""
    return lambda: not is_full(folder)


def keep_reserve(folder: Path) -> None:
    """Set the reserve aside, unless it is there or there is too little room for it."""
    path = folder / _RESERVE_FILE
    try:
        if path.exists() or shutil.disk_usage(folder).free < KEEP_FREE + 2 * _RESERVE:
            return
        with path.open("wb") as file:
            os.posix_fallocate(file.fileno(), 0, _RESERVE)
    except OSError:  # there is a next time
        path.unlink(missing_ok=True)


def give_up_reserve(folder: Path) -> bool:
    """Free the reserve for what has just failed; returns whether there was one."""
    try:
        (folder / _RESERVE_FILE).unlink()
    except OSError:
        return False
    return True


def make_way(folder: Path) -> None:
    """For the start, which has to write: free the reserve if there is no other room."""
    try:
        is_short = shutil.disk_usage(folder).free < _RESERVE
    except OSError as error:
        is_short = is_full_error(error)
    if is_short:
        give_up_reserve(folder)


def is_why(error: BaseException, folder: Path) -> bool:
    """Whether a full disk is behind the error of the database, which does not always say so: a
    "disk I/O error" is one if there is no space."""
    if is_full_error(error):
        return True
    try:
        return shutil.disk_usage(folder).free < _NOTHING
    except OSError:
        return False


def full_error() -> OSError:
    """The error of a full disk, for who stops before the system does."""
    return OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def is_full_error(error: BaseException | None) -> bool:
    """Whether a full disk is behind the error: one of the system, of the database, or one that
    came of it, such as that of a transaction which the full disk has ended."""
    seen: list[BaseException] = []
    behind = [error]
    while behind:
        one = behind.pop()
        if one is None or one in seen:
            continue
        seen.append(one)
        if isinstance(one, OSError) and one.errno in _NO_SPACE:
            return True
        if getattr(one, "sqlite_errorcode", None) in _SQLITE_FULL:
            return True
        # SQLAlchemy keeps the error of the driver.
        behind += [getattr(one, "orig", None), one.__cause__, one.__context__]
    return False


def low(folder: Path) -> Space | None:
    """`free`, if there is little left; else None. What takes the space is only counted then."""
    try:
        usage = shutil.disk_usage(folder)
    except OSError:
        return None
    return free(folder) if _is_low(usage.free, usage.total) else None


def free(folder: Path) -> Space | None:
    """The space in the data folder. None if that cannot be read."""
    try:
        usage = shutil.disk_usage(folder)
        beside = [one for one in folder.iterdir() if one.is_file()]
    except OSError:
        return None
    set_aside = [one for one in beside if ".before-restore-" in one.name]
    database = [
        one for one in beside if one.name.startswith("harvester.db") and one not in set_aside
    ]
    return Space(
        free=usage.free,
        total=usage.total,
        database=sum(map(_size, database)),
        previews=_sum(folder / "previews"),
        files=sum(_sum(folder / name) for name in ("exports", "feeds", "uploads")),
        backups=_sum(folder / "backups") + sum(map(_size, set_aside)),
    )


def _is_low(free: int, total: int) -> bool:
    return free < max(_LOW, total * _LOW_SHARE)


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:  # it has just gone
        return 0


def _sum(folder: Path) -> int:
    return sum(map(_size, _files_in(folder)))


def _files_in(folder: Path) -> Iterator[Path]:
    for here, _, names in os.walk(folder):  # which leaves out what cannot be read
        for name in names:
            yield Path(here, name)

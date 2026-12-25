"""Write a backup and put one back.

A backup is one ``.tar.gz`` with the database and the secret key, which belong together: without
the key the stored keys of the workers cannot be read.

Before an update changes the database, the start writes one by itself: ``back_up_before_update``.
"""

import contextlib
import errno
import fcntl
import gzip
import itertools
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import IO, Final

import structlog

from harvester.db import hold_data_dir, is_newer, pending_migration
from harvester.secrets import KEY_FILE, MissingKeyError, is_key

_DATABASE: Final = "harvester.db"
_MEMBERS: Final = (_DATABASE, KEY_FILE)
_MAX_KEY_BYTES: Final = 1000
_PIECE: Final = 1 << 20
_BACKUP_WORK: Final = ".backup-"  # how folders with unfinished files begin
_RESTORE_WORK: Final = ".restore-"
# It lies in the data folder while the files are being replaced.
_MARKER: Final = "restore.unfinished"
BACKUPS: Final = "backups"  # the folder in the data folder
_BEFORE_UPDATE: Final = "before-update-"
_OF_THE_START: Final = re.compile(rf"{_BEFORE_UPDATE}\d{{8}}T\d{{6}}Z\.tar\.gz")
_KEPT: Final = 3  # of those that the start has written
_QUICK: Final = 1  # compression: a start must not wait for long, and the file is hardly larger

_log = structlog.get_logger(__name__)


class NotABackupError(Exception):
    """The file is not a whole backup of the harvester."""


class NewerBackupError(Exception):
    """The backup is from a newer harvester, whose data this one cannot use."""


class UnfinishedRestoreError(Exception):
    """A restore was killed while it replaced the files; the text says what to do."""

    def __init__(self, data_dir: Path) -> None:
        super().__init__(
            f"a restore of the data in {data_dir} was interrupted. Run it again: "
            "harvester-admin restore FILE. The files from before are kept as *.before-restore-*"
        )


class NewerDatabaseError(Exception):
    """The data were written by a newer harvester; the text says what to do."""

    def __init__(self, data_dir: Path) -> None:
        known = _before_updates(data_dir / BACKUPS)
        file = str(known[-1]) if known else "FILE"
        super().__init__(
            f"the data in {data_dir} come from a newer version of the harvester. Nothing was "
            "changed. Start the newer version again, or stop the harvester and go back to the "
            f"data from before the update: harvester-admin restore {file}"
        )


class BackupFailedError(Exception):
    """There is no backup from before the update, so nothing was updated."""

    def __init__(self, reason: str, needed: int, free: int) -> None:
        super().__init__(
            f"the backup before the update could not be written ({reason}), so nothing was "
            f"changed. It needs up to {_mb(needed)} MB, and {_mb(free)} MB are free. Make room on "
            "the server and start the harvester again, or go back to the version from before"
        )
        self.needed = needed  # bytes, as the next one
        self.free = free


def _mb(size: int) -> int:
    return -(-size // 1_000_000)


def require_whole_data(data_dir: Path) -> None:
    """Raise ``UnfinishedRestoreError`` when a restore has been killed halfway. The files may be
    missing or not belong together, and without a database anybody could create the main admin."""
    if (data_dir / _MARKER).exists():
        raise UnfinishedRestoreError(data_dir)


def require_known_version(data_dir: Path) -> None:
    """Raise ``NewerDatabaseError`` when this version cannot know the database."""
    if is_newer(data_dir / _DATABASE):
        raise NewerDatabaseError(data_dir)


def file_stamp(now: datetime) -> str:
    """The time as it stands in the names of files."""
    return f"{now:%Y%m%dT%H%M%SZ}"


@contextmanager
def _work_folder(prefix: str, parent: Path) -> Iterator[Path]:
    """A folder for unfinished files, which `_remove_abandoned` leaves alone while it is in use."""
    # Not in /tmp, which may be small; the result needs the space in ``parent`` anyway.
    with tempfile.TemporaryDirectory(prefix=prefix, dir=parent) as name:
        handle = os.open(name, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield Path(name)
        finally:
            os.close(handle)


def _remove_abandoned(prefix: str, parent: Path) -> None:
    """Remove such folders of processes that were killed: each may hold a whole copy."""
    for folder in parent.glob(f"{prefix}*"):
        try:
            handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:  # no folder, or it has just gone
            continue
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # in use
            continue
        else:
            shutil.rmtree(folder, ignore_errors=True)
            _log.info("leftover_removed", folder=str(folder))
        finally:
            os.close(handle)


def remove_leftovers(data_dir: Path) -> None:
    """Remove what a backup or a restore has left that was killed."""
    _remove_abandoned(_BACKUP_WORK, data_dir / BACKUPS)
    _remove_abandoned(_RESTORE_WORK, data_dir)


def write_backup(data_dir: Path, output: Path) -> None:
    """Write the state of the last commit and the secret key into the new file ``output``,
    readable only for its owner. It gets its name when it is whole. This also works while the
    harvester runs."""
    if output.parent.resolve() == (data_dir / BACKUPS).resolve():  # elsewhere nothing is ours
        _remove_abandoned(_BACKUP_WORK, output.parent)
    _require_new(output)
    with _work_folder(_BACKUP_WORK, output.parent) as folder:
        copy, whole = folder / _DATABASE, folder / "backup.tar.gz"
        _copy_database(data_dir / _DATABASE, copy)
        handle = os.open(whole, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(handle, "wb") as file:
            with tarfile.open(fileobj=file, mode="w:gz", compresslevel=_QUICK) as archive:
                for path in (copy, data_dir / KEY_FILE):
                    _add(archive, path)
            file.flush()
            os.fsync(file.fileno())
        _require_new(output)
        whole.rename(output)
        _sync(output.parent)


def _require_new(output: Path) -> None:
    """Never replace a file, nor write where a link leads."""
    if os.path.lexists(output):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(output))


def back_up_before_update(data_dir: Path, now: datetime) -> Path | None:
    """If the start is about to change the database, write its state and the secret key into
    ``backups/before-update-<time>.tar.gz`` first; returns this file. Of these files the newest
    three stay. `BackupFailedError`, and `MissingKeyError` when the key is lost, leave everything
    as it was."""
    database = data_dir / _DATABASE
    versions = pending_migration(database)
    if versions is None:
        return None
    folder = data_dir / BACKUPS
    if (known := _present_backup(data_dir, folder)) is not None:
        # The last start has written it, but the update has not gone well.
        _log.info("backup_before_update_present", file=str(known))
        return known
    if not (data_dir / KEY_FILE).exists():
        if not _has_users(database):
            return None  # the first start was broken off before anybody could use it
        raise MissingKeyError(data_dir / KEY_FILE)
    size = sum(path.stat().st_size for path in _parts(data_dir))
    work = folder / f".{_BEFORE_UPDATE}unfinished"
    output = folder / f"{_BEFORE_UPDATE}{file_stamp(now)}.tar.gz"
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        shutil.rmtree(work, ignore_errors=True)  # of a start that was killed
        free = shutil.disk_usage(folder).free
        if free < size:  # the copy alone would fill the disk, also for others
            raise BackupFailedError("too little space", 2 * size, free)
        try:
            work.mkdir(mode=0o700)
            write_backup(data_dir, work / output.name)
            os.replace(work / output.name, output)  # whole or not there at all
            _sync(folder)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except (OSError, sqlite3.Error) as error:
        reason = getattr(error, "strerror", None) or str(error)
        free = shutil.disk_usage(data_dir).free
        raise BackupFailedError(reason, 2 * size, free) from error
    _log.info(
        "backup_before_update",
        **{"file": str(output), "size": output.stat().st_size},
        **{"from_version": versions[0], "to_version": versions[1]},
    )
    for old in _before_updates(folder)[:-_KEPT]:
        old.unlink(missing_ok=True)
        _log.info("backup_removed", file=str(old))
    return output


def _parts(data_dir: Path) -> list[Path]:
    """The files of the database. The second one holds the last changes after a crash."""
    paths = data_dir / _DATABASE, data_dir / f"{_DATABASE}-wal"
    return [path for path in paths if path.is_file()]


def _has_users(database: Path) -> bool:
    with _opened(database) as db:
        return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def _before_updates(folder: Path) -> list[Path]:
    """Those of the start, the oldest first."""
    found = folder.glob(f"{_BEFORE_UPDATE}*.tar.gz")
    return sorted(path for path in found if _OF_THE_START.fullmatch(path.name))


def _present_backup(data_dir: Path, folder: Path) -> Path | None:
    """The backup of the present state, if the last start has written it. Otherwise a start that
    fails again and again would push out the older ones."""
    known = _before_updates(folder)
    if not known:
        return None
    changed_at = max(path.stat().st_mtime_ns for path in _parts(data_dir))
    return known[-1] if known[-1].stat().st_mtime_ns > changed_at else None


def _opened(database: Path) -> contextlib.closing[sqlite3.Connection]:
    # "rw", not the default "rwc": a missing database is an error, not a new file.
    address = f"{database.resolve().as_uri()}?mode=rw"
    return contextlib.closing(sqlite3.connect(address, uri=True))


def _copy_database(path: Path, target: Path) -> None:
    """SQLite's online backup sees one consistent state while others write."""
    with _opened(path) as db, contextlib.closing(sqlite3.connect(target)) as copy:
        db.backup(copy)
        # The copy inherits WAL mode, which keeps data in a second file while it is open.
        copy.execute("PRAGMA journal_mode=DELETE")


def _add(archive: tarfile.TarFile, path: Path) -> None:
    """Add a file with nothing of its owner or its folder."""
    with path.open("rb") as file:
        member = tarfile.TarInfo(path.name)
        state = os.fstat(file.fileno())
        member.size, member.mtime, member.mode = state.st_size, int(state.st_mtime), 0o600
        archive.addfile(member, file)


def restore_backup(data_dir: Path, source: IO[bytes], now: datetime) -> list[Path]:
    """Replace the data in ``data_dir`` with the backup read from ``source``, and return where
    the replaced files are kept. Nothing changes unless the whole backup is good and all files are
    in place; when the process is killed in between, ``require_whole_data`` finds it. Raises
    ``NotABackupError``, ``NewerBackupError``, or ``DataDirInUseError`` while a harvester uses the
    folder. The logins of that day are over: some may have been ended since for a good reason."""
    with hold_data_dir(data_dir):
        _remove_abandoned(_RESTORE_WORK, data_dir)
        # Inside the data folder, so that the files can be moved into place.
        with _work_folder(_RESTORE_WORK, data_dir) as folder:
            _unpack(source, folder)
            _check(folder)
            _end_logins(folder / _DATABASE)
            return _replace(data_dir, folder, f".before-restore-{file_stamp(now)}")


def _unpack(source: IO[bytes], folder: Path) -> None:
    """Write the two files of the archive into ``folder``. Only their content is taken; an entry
    with another name or of another kind makes the archive a foreign one."""
    seen: set[str] = set()
    try:
        # Both read from front to back, so they take a pipe too. gzip on its own, since tarfile
        # does not look at the checksum.
        with (
            gzip.GzipFile(fileobj=source, mode="rb") as unzipped,
            tarfile.open(fileobj=unzipped, mode="r|") as archive,
        ):
            for member in archive:
                content = archive.extractfile(member) if member.isreg() else None
                if content is None or member.name not in _MEMBERS or member.name in seen:
                    raise NotABackupError
                if member.name == KEY_FILE and member.size > _MAX_KEY_BYTES:
                    raise NotABackupError
                seen.add(member.name)
                handle = os.open(folder / member.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(handle, "wb") as file:
                    while piece := content.read(_PIECE):
                        file.write(piece)
                    file.flush()
                    os.fsync(file.fileno())
            while unzipped.read(_PIECE):
                pass  # the checksum is at the end
    except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError):
        raise NotABackupError from None
    if seen != set(_MEMBERS):
        raise NotABackupError


def _check(folder: Path) -> None:
    """The database is whole and one of the harvester, and the key is a key."""
    if not is_key((folder / KEY_FILE).read_bytes()):
        raise NotABackupError
    try:
        with contextlib.closing(sqlite3.connect(folder / _DATABASE)) as db:
            whole = db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            db.execute("SELECT version_num FROM alembic_version").fetchall()
    except sqlite3.Error:
        raise NotABackupError from None
    if not whole:
        raise NotABackupError
    if is_newer(folder / _DATABASE):
        raise NewerBackupError


def _end_logins(database: Path) -> None:
    with _opened(database) as db, db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sessions'").fetchone():
            db.execute("DELETE FROM sessions")


def _replace(data_dir: Path, folder: Path, suffix: str) -> list[Path]:
    """Set the present files aside, if any, and move those in ``folder`` into their place: all of
    them or none. After a crash the -wal file holds the last changes; it keeps to its database, so
    that SQLite finds it there. The -shm file is only an index of it."""
    for number in itertools.count(1):
        name = suffix if number == 1 else f"{suffix}-{number}"  # another one in the same second
        aside = {
            data_dir / f"{_DATABASE}-wal": data_dir / f"{_DATABASE}{name}-wal",
            data_dir / _DATABASE: data_dir / f"{_DATABASE}{name}",
            data_dir / KEY_FILE: data_dir / f"{KEY_FILE}{name}",
        }
        if not any(kept.exists() for kept in aside.values()):
            break
    present = [(old, kept) for old, kept in aside.items() if old.exists()]
    moves = present + [(folder / member, data_dir / member) for member in _MEMBERS]
    marker = data_dir / _MARKER
    again = marker.exists()  # after a killed one the marker is right until a restore succeeds
    marker.touch(mode=0o600)
    _sync(data_dir)
    done: list[tuple[Path, Path]] = []
    try:
        (data_dir / f"{_DATABASE}-shm").unlink(missing_ok=True)
        for source, target in moves:
            os.replace(source, target)
            done.append((source, target))
        _sync(data_dir)
    except BaseException:
        for source, target in reversed(done):
            target.rename(source)
        _sync(data_dir)
        if not again:
            marker.unlink()
        raise
    marker.unlink()
    _sync(data_dir)
    return [kept for _, kept in present]


def replaced_files(data_dir: Path) -> list[Path]:
    """What every restore has set aside so far."""
    return sorted(
        path
        for name in _MEMBERS
        for path in data_dir.glob(f"{name}.before-restore-*")
        if path.is_file()
    )


def _sync(folder: Path) -> None:
    """Have the names in ``folder`` on the disk, so that a power failure does not undo a move."""
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)

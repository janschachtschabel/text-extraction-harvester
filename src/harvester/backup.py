"""Write a backup and put one back.

A backup is one ``.tar.gz`` with the database and the secret key, which belong together: without
the key the stored keys of the workers cannot be read.
"""

import contextlib
import gzip
import itertools
import os
import sqlite3
import tarfile
import tempfile
import zlib
from datetime import datetime
from pathlib import Path
from typing import IO, Final

from harvester.db import hold_data_dir
from harvester.secrets import KEY_FILE, is_key

_DATABASE: Final = "harvester.db"
_MEMBERS: Final = (_DATABASE, KEY_FILE)
_MAX_KEY_BYTES: Final = 1000
_PIECE: Final = 1 << 20
# It lies in the data folder while the files are being replaced.
_MARKER: Final = "restore.unfinished"


class NotABackupError(Exception):
    """The file is not a whole backup of the harvester."""


class UnfinishedRestoreError(Exception):
    """A restore was killed while it replaced the files; the text says what to do."""

    def __init__(self, data_dir: Path) -> None:
        super().__init__(
            f"a restore of the data in {data_dir} was interrupted. Run it again: "
            "harvester-admin restore FILE. The files from before are kept as *.before-restore-*"
        )


def require_whole_data(data_dir: Path) -> None:
    """Raise ``UnfinishedRestoreError`` when a restore has been killed halfway. The files may be
    missing or not belong together, and without a database anybody could create the main admin."""
    if (data_dir / _MARKER).exists():
        raise UnfinishedRestoreError(data_dir)


def file_stamp(now: datetime) -> str:
    """The time as it stands in the names of files."""
    return f"{now:%Y%m%dT%H%M%SZ}"


def write_backup(data_dir: Path, output: Path) -> None:
    """Write the state of the last commit and the secret key into the new file ``output``,
    readable only for its owner. This also works while the harvester runs."""
    # O_EXCL: never an existing file, nor the target of a link.
    handle = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with (
            os.fdopen(handle, "wb") as file,
            # Beside the result, which needs the space there anyway; /tmp may be small.
            tempfile.TemporaryDirectory(prefix=".backup-", dir=output.parent) as folder,
        ):
            copy = Path(folder) / _DATABASE
            _copy_database(data_dir / _DATABASE, copy)
            with tarfile.open(fileobj=file, mode="w:gz") as archive:
                for path in (copy, data_dir / KEY_FILE):
                    _add(archive, path)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        output.unlink()
        raise


def _copy_database(path: Path, target: Path) -> None:
    """SQLite's online backup sees one consistent state while others write."""
    with (
        # "rw", not the default "rwc": a missing database is an error, not a new file.
        contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)) as db,
        contextlib.closing(sqlite3.connect(target)) as copy,
    ):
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
    ``NotABackupError``, or ``DataDirInUseError`` while a harvester uses the folder."""
    with (
        hold_data_dir(data_dir),
        # Inside the data folder, so that the files can be moved into place.
        tempfile.TemporaryDirectory(prefix=".restore-", dir=data_dir) as name,
    ):
        folder = Path(name)
        _unpack(source, folder)
        _check(folder)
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


def _sync(folder: Path) -> None:
    """Have the names in ``folder`` on the disk, so that a power failure does not undo a move."""
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)

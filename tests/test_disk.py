"""How much space is left, what takes it, and what is an error of a full disk."""

import errno
import shutil
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from full_disk import DiskOfDatabase, no_space, set_free
from harvester import disk
from harvester.db import Database, create_db_engine


def unreadable(_: object) -> None:
    raise PermissionError(errno.EACCES, "Permission denied")


def test_what_takes_the_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = {
        "harvester.db": 1,
        "harvester.db-wal": 10,
        "harvester.db.before-restore-20260101T000000Z": 100,
        "secret.key.before-restore-20260101T000000Z": 200,
        "backups/before-update-20260101T000000Z.tar.gz": 1_000,
        "previews/ab/abcd.webp": 20_000,
        "exports/1.csv": 300_000,
        "feeds/1-1.csv": 400_000,
        "uploads/x.json": 5_000_000,
    }
    for name, size in sizes.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    set_free(monkeypatch, 600, 10_000)
    space = disk.free(tmp_path)
    assert space == disk.Space(
        free=600, total=10_000, database=11, previews=20_000, files=5_700_000, backups=1_300
    )


def test_a_new_folder_has_nothing_yet(tmp_path: Path) -> None:
    space = disk.free(tmp_path)
    assert space is not None
    assert (space.database, space.previews, space.files, space.backups) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    ("free", "total", "low", "full"),
    [
        (10**9, 10**10, False, False),
        (10**9 - 1, 10**10, True, False),
        (5 * 10**10, 10**12, False, False),
        (5 * 10**10 - 1, 10**12, True, False),
        (10**8, 10**10, True, False),
        (10**8 - 1, 10**10, True, True),
    ],
)
def test_little_and_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, free: int, total: int, low: bool, full: bool
) -> None:
    set_free(monkeypatch, free, total)
    space = disk.free(tmp_path)
    assert space is not None
    assert (space.is_low, space.is_full) == (low, full)
    assert disk.low(tmp_path) == (space if low else None)
    assert disk.is_full(tmp_path) is full
    assert disk.room_in(tmp_path)() is not full


def test_no_numbers_are_no_reason_to_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", unreadable)
    assert disk.free(tmp_path) is None
    assert disk.low(tmp_path) is None
    assert not disk.is_full(tmp_path)


def test_a_disk_that_says_itself_that_it_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_: object) -> None:
        raise no_space()

    monkeypatch.setattr(shutil, "disk_usage", full)
    assert disk.is_full(tmp_path)


def test_files_that_go_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "previews").mkdir()
    (tmp_path / "previews" / "gone.webp").symlink_to(tmp_path / "nowhere")
    space = disk.free(tmp_path)
    assert space is not None
    assert space.previews == 0


def test_errors_of_a_full_disk(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "harvester.db")
    database = Database(engine)
    with database.write() as session:
        session.execute(text("CREATE TABLE one (x)"))
    DiskOfDatabase(database).full = True
    with pytest.raises(OperationalError) as caught, database.write() as session:
        session.execute(text("INSERT INTO one VALUES (zeroblob(100000))"))
    engine.dispose()
    assert disk.is_full_error(caught.value)

    assert disk.is_full_error(no_space())
    assert disk.is_full_error(disk.full_error())
    assert disk.is_full_error(OSError(errno.EDQUOT, "Quota exceeded"))
    wrapped = RuntimeError("cannot be stored")
    wrapped.__cause__ = caught.value
    assert disk.is_full_error(wrapped)

    assert not disk.is_full_error(None)
    assert not disk.is_full_error(PermissionError(errno.EACCES, "no"))
    assert not disk.is_full_error(sqlite3.OperationalError("locked"))
    assert not disk.is_full_error(ValueError())


def test_the_reserve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reserve = tmp_path / "reserve"
    set_free(monkeypatch, 139_000_000)
    disk.keep_reserve(tmp_path)
    assert not reserve.exists()  # else it would be why nothing is read any more
    assert not disk.give_up_reserve(tmp_path)

    set_free(monkeypatch, 141_000_000)
    disk.keep_reserve(tmp_path)
    assert reserve.stat().st_blocks * 512 >= 20_000_000  # no hole
    disk.make_way(tmp_path)
    assert reserve.exists()
    set_free(monkeypatch, 0)
    disk.make_way(tmp_path)
    assert not reserve.exists()


def test_no_room_for_the_reserve_after_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: object) -> None:
        raise no_space()

    monkeypatch.setattr("os.posix_fallocate", full)
    disk.keep_reserve(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_an_error_that_does_not_name_the_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = OperationalError("COMMIT", None, sqlite3.OperationalError("disk I/O error"))
    assert not disk.is_why(error, tmp_path)
    set_free(monkeypatch, 4096)
    assert disk.is_why(error, tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", unreadable)
    assert not disk.is_why(error, tmp_path)

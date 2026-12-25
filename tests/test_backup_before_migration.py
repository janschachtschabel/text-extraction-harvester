"""Before an update changes the database, the start keeps what was there."""

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from full_disk import no_space, set_free
from harvester import backup
from harvester.backup import BackupFailedError, back_up_before_update, restore_backup
from harvester.db import create_db_engine, migrate, pending_migration
from harvester.secrets import MissingKeyError, SecretBox
from processes import HARVESTER, environment, running, wait_for
from speed import WAIT

NOW = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)
FIRST = "before-update-20261224T103000Z.tar.gz"
OLD = "0011"


def newest_version() -> str:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def make_volume(folder: Path, version: str = OLD) -> Path:
    """The data folder of a harvester of this version, with one user."""
    folder.mkdir(exist_ok=True)
    engine = create_db_engine(folder / "harvester.db")
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, version)
        connection.exec_driver_sql(
            "INSERT INTO users (name, name_key, role, password_hash, must_change_password, "
            "active, created_at) VALUES ('Anna', 'anna', 'admin', 'x', 0, 1, '2026-12-01')"
        )
    engine.dispose()
    SecretBox.open(folder)
    return folder


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    return make_volume(tmp_path / "data")


def version_of(folder: Path) -> str:
    with contextlib.closing(sqlite3.connect(folder / "harvester.db")) as db:
        (row,) = db.execute("SELECT version_num FROM alembic_version")
    return str(row[0])


def files_in(folder: Path) -> list[str]:
    return sorted(path.name for path in (folder / "backups").glob("*"))


def contents(folder: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_an_update_begins_with_a_backup_that_the_old_version_can_use(volume: Path) -> None:
    env = environment(DATA_DIR=str(volume))
    with running(env):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
    assert version_of(volume) == newest_version()
    (name,) = files_in(volume)
    path = volume / "backups" / name
    assert path.stat().st_mode & 0o777 == 0o600

    with running(env):  # there is nothing more to update
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
    assert files_in(volume) == [name]

    with path.open("rb") as file:
        restore_backup(volume, file, NOW)
    assert version_of(volume) == OLD
    with contextlib.closing(sqlite3.connect(volume / "harvester.db")) as db:
        assert db.execute("SELECT name FROM users").fetchall() == [("Anna",)]


def test_changes_that_only_the_second_file_holds_are_in_it(volume: Path, tmp_path: Path) -> None:
    """After a crash the last changes are in the -wal file."""
    with contextlib.closing(sqlite3.connect(volume / "harvester.db")) as db:
        db.execute("UPDATE users SET name = 'Berta'")
        db.commit()
        crashed = tmp_path / "crashed"
        shutil.copytree(volume, crashed)
    assert (crashed / "harvester.db-wal").stat().st_size
    path = back_up_before_update(crashed, NOW)
    assert path is not None
    new = tmp_path / "new"
    new.mkdir()
    with path.open("rb") as file:
        restore_backup(new, file, NOW)
    with contextlib.closing(sqlite3.connect(new / "harvester.db")) as db:
        assert db.execute("SELECT name FROM users").fetchall() == [("Berta",)]


def nothing(folder: Path) -> None:
    pass


def an_empty_file(folder: Path) -> None:
    (folder / "harvester.db").touch()


def an_empty_database(folder: Path) -> None:
    with contextlib.closing(sqlite3.connect(folder / "harvester.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")


def another_file(folder: Path) -> None:
    (folder / "harvester.db").write_bytes(b"no database" * 1000)


def the_present_version(folder: Path) -> None:
    make_volume(folder, "head")


def a_later_version(folder: Path) -> None:
    make_volume(folder, "head")
    with contextlib.closing(sqlite3.connect(folder / "harvester.db")) as db:
        db.execute("UPDATE alembic_version SET version_num = '9999'")
        db.commit()


@pytest.mark.parametrize(
    "prepare",
    [
        nothing,
        an_empty_file,
        an_empty_database,
        another_file,
        the_present_version,
        a_later_version,
    ],
)
def test_no_backup_without_an_update(tmp_path: Path, prepare: Callable[[Path], None]) -> None:
    prepare(tmp_path)
    assert back_up_before_update(tmp_path, NOW) is None
    assert not (tmp_path / "backups").exists()


def test_a_first_start_that_was_broken_off_needs_none(volume: Path) -> None:
    with contextlib.closing(sqlite3.connect(volume / "harvester.db")) as db:
        db.execute("DELETE FROM users")
        db.commit()
    (volume / "secret.key").unlink()
    assert back_up_before_update(volume, NOW) is None


def test_without_the_secret_key_nothing_is_updated(volume: Path) -> None:
    (volume / "secret.key").unlink()
    with pytest.raises(MissingKeyError):
        back_up_before_update(volume, NOW)
    assert version_of(volume) == OLD
    assert not (volume / "backups").exists()


def test_the_newest_three_stay_and_those_of_the_user_all(volume: Path) -> None:
    own = ["before-update-mine.tar.gz", "harvester-20260101T000000Z.tar.gz", "notes.txt"]
    (volume / "backups").mkdir()
    for name in own:
        (volume / "backups" / name).touch()
    written = []
    for day in range(4):
        path = back_up_before_update(volume, NOW + timedelta(days=day))
        assert path is not None
        written.append(path.name)
        os.utime(volume / "harvester.db", (2**32 + day, 2**32 + day))  # used since then
        assert path.exists()
    assert len(set(written)) == 4
    assert files_in(volume) == sorted(own + written[1:])


def test_a_start_that_fails_again_and_again_keeps_the_older_ones(volume: Path) -> None:
    """The container begins again on its own, and the state from before is still the same."""
    first = back_up_before_update(volume, NOW)
    for minute in range(1, 6):
        assert back_up_before_update(volume, NOW + timedelta(minutes=minute)) == first
    assert files_in(volume) == [FIRST]


def test_too_little_space_changes_nothing(volume: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = contents(volume)
    size = (volume / "harvester.db").stat().st_size
    set_free(monkeypatch, size - 1)
    with pytest.raises(BackupFailedError) as caught:
        back_up_before_update(volume, NOW)
    assert (caught.value.needed, caught.value.free) == (2 * size, size - 1)
    assert contents(volume) == before


def test_a_disk_that_becomes_full_changes_nothing(
    volume: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = volume / "backups" / "before-update-20260101T000000Z.tar.gz"
    older.parent.mkdir()
    older.touch()
    os.utime(older, (0, 0))
    before = contents(volume)

    def full(data_dir: Path, output: Path) -> None:
        output.write_bytes(b"half")
        raise no_space()

    monkeypatch.setattr(backup, "write_backup", full)
    with pytest.raises(BackupFailedError, match="No space left on device"):
        back_up_before_update(volume, NOW)
    assert contents(volume) == before
    assert files_in(volume) == [older.name]


def test_the_start_ends_when_there_is_no_backup(volume: Path) -> None:
    (volume / "backups").touch()  # a file where the folder belongs
    before = contents(volume)
    env = environment(DATA_DIR=str(volume))
    result = subprocess.run(  # noqa: S603
        [HARVESTER], env=env, capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert (result.returncode, result.stderr) == (1, "")
    (line,) = [json.loads(line) for line in result.stdout.splitlines()]
    assert line["event"] == "backup_before_update_failed"
    assert line["needed_bytes"] == 2 * (volume / "harvester.db").stat().st_size
    assert line["free_bytes"] > 0
    assert "Make room" in line["message"]
    after = contents(volume)
    assert {name: after[name] for name in before} == before
    assert version_of(volume) == OLD


def test_the_database_after_an_update_waits_for_none(volume: Path) -> None:
    assert pending_migration(volume / "harvester.db") == (OLD, newest_version())
    engine = create_db_engine(volume / "harvester.db")
    migrate(engine)
    engine.dispose()
    assert pending_migration(volume / "harvester.db") is None

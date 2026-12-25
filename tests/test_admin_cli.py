"""`harvester-admin`, on real files and next to a service that has them open."""

import contextlib
import fcntl
import io
import itertools
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import Engine

from conftest import Clock
from harvester import admin_cli, backup
from harvester.accounts.errors import LoginFailedError
from harvester.accounts.service import AccountService
from harvester.admin_cli import main
from harvester.db import Database, create_db_engine
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.secrets import SecretBox
from harvester.workers.service import WorkerService
from processes import HARVESTER, environment, running, wait_for
from speed import WAIT

PASSWORD = "correct horse"  # noqa: S105
WORKER_KEY = "the-key-of-the-worker"


@pytest.fixture(autouse=True)
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def token(service: AccountService) -> str:
    """The session of the only user, the admin "Anna"."""
    return service.complete_setup("Anna", PASSWORD, None)


def names_in(path: Path) -> list[str]:
    """The users in a healthy database file."""
    with contextlib.closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return [name for (name,) in connection.execute("SELECT name FROM users ORDER BY id")]


def test_reset_password(
    service: AccountService, token: str, capsys: pytest.CaptureFixture[str]
) -> None:
    second, _ = service.create_user("Ben", "admin")
    ben = service.log_in("Ben", service.reset_password(second.id), "client")
    anna = service.list_users()[0]
    service.set_active(anna.id, False)
    capsys.readouterr()

    assert main(["reset-password", "anna"]) == 0

    start = capsys.readouterr().out.strip()  # nothing but the password, so a script can use it
    assert re.fullmatch(r"(\w{4}-){3}\w{4}", start)
    with pytest.raises(LoginFailedError):
        service.log_in("Anna", PASSWORD, "client")
    user = service.user_for(service.log_in("Anna", start, "client"))
    assert user is not None
    assert user.must_change_password
    assert service.user_for(ben)


def test_reset_password_ends_the_sessions(service: AccountService, token: str) -> None:
    assert service.user_for(token)

    assert main(["reset-password", "Anna"]) == 0

    assert service.user_for(token) is None


def test_the_help_says_that_login_limits_stay(capsys: pytest.CaptureFixture[str]) -> None:
    """The limits are in the memory of the service, which is another process."""
    with pytest.raises(SystemExit):
        main(["reset-password", "--help"])

    text = " ".join(capsys.readouterr().out.split())
    assert "wait up to an hour" in text
    assert "restart the service" in text


@pytest.mark.parametrize("name", ["ben", "not a name", "\udcff"])
def test_an_unknown_name(
    service: AccountService, token: str, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    capsys.readouterr()

    assert main(["reset-password", name]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert "no such user" in err
    assert service.user_for(token)


def members_of(path: Path, folder: Path) -> list[str]:
    """Unpack a backup into the new ``folder``; the names in it."""
    with tarfile.open(path, "r:gz") as archive:
        archive.extractall(folder, filter="data")
        return archive.getnames()


def test_backup_while_another_connection_is_writing(
    database: Database,
    secrets: SecretBox,
    token: str,
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()
    with database.write() as session:
        session.connection().exec_driver_sql("UPDATE users SET name = 'Changed'")
        assert main(["backup"]) == 0

    path = Path(capsys.readouterr().out.strip())
    assert path.parent == data_dir / "backups"
    assert re.fullmatch(r"harvester-\d{8}T\d{6}Z\.tar\.gz", path.name)
    assert [file.name for file in path.parent.iterdir()] == [path.name]  # one complete file
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    copy = data_dir / "copy"
    assert members_of(path, copy) == ["harvester.db", "secret.key"]
    assert (copy / "harvester.db").read_bytes()[18:20] == b"\x01\x01"  # not in WAL mode
    assert names_in(copy / "harvester.db") == ["Anna"]
    assert (copy / "secret.key").read_bytes() == (data_dir / "secret.key").read_bytes()


def test_backup_output(token: str, secrets: SecretBox, tmp_path: Path) -> None:
    path = tmp_path / "my copy?.tgz"

    assert main(["backup", "--output", str(path)]) == 0
    members_of(path, tmp_path / "copy")
    assert names_in(tmp_path / "copy" / "harvester.db") == ["Anna"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_backup_never_overwrites(
    token: str, secrets: SecretBox, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "notes.txt"
    file.write_text("keep me")
    link = tmp_path / "link.tar.gz"
    link.symlink_to(tmp_path / "missing.tar.gz")

    for path in (file, link, tmp_path, tmp_path / "harvester.db"):
        assert main(["backup", "--output", str(path)]) == 1
        assert str(path) in capsys.readouterr().err

    assert file.read_text() == "keep me"
    assert not (tmp_path / "missing.tar.gz").exists()
    assert names_in(tmp_path / "harvester.db") == ["Anna"]


def test_a_failed_backup_leaves_no_file(
    data_dir: Path, secrets: SecretBox, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (data_dir / "harvester.db").write_bytes(b"this is not a database " * 100)

    assert main(["backup"]) == 1

    assert "not a database" in capsys.readouterr().err
    assert list((data_dir / "backups").iterdir()) == []


def test_a_backup_without_the_secret_key_is_none(
    token: str, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    assert main(["backup"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert str(data_dir / "secret.key") in err
    assert not (data_dir / "secret.key").exists()
    assert list((data_dir / "backups").iterdir()) == []


# Restore


def write_archive(path: Path, *members: tuple[str, bytes], kind: bytes = tarfile.REGTYPE) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.type = kind
            archive.addfile(member, io.BytesIO(content))


@pytest.fixture
def archive(
    database: Database,
    secrets: SecretBox,
    clock: Clock,
    token: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """A backup, outside the data folder, with the user Anna and one worker."""
    WorkerService(database, secrets, clock).add("One", "https://example.org", WORKER_KEY)
    path = tmp_path_factory.mktemp("elsewhere") / "harvester.tar.gz"
    assert main(["backup", "--output", str(path)]) == 0
    return path


def test_restore_brings_back_data_and_keys(
    archive: Path,
    engine: Engine,
    data_dir: Path,
    clock: Clock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Another installation has begun since; its last change is still in the -wal file, since the
    # service was killed.
    with Database(engine).write() as session:
        session.connection().exec_driver_sql("UPDATE users SET name = 'Later'")
    saved = {name: (data_dir / name).read_bytes() for name in ("harvester.db", "harvester.db-wal")}
    engine.dispose()
    for name, content in saved.items():
        (data_dir / name).write_bytes(content)
    (data_dir / "harvester.db-shm").touch()
    (data_dir / "secret.key").write_bytes(Fernet.generate_key())
    capsys.readouterr()

    assert main(["restore", str(archive)]) == 0

    out = capsys.readouterr().out
    names = {file.name for file in data_dir.iterdir()}
    (kept,) = (name for name in names if re.fullmatch(r"harvester\.db\.before-restore-\w+", name))
    stamp = kept.removeprefix("harvester.db")
    assert re.fullmatch(r"\.before-restore-\d{8}T\d{6}Z", stamp)
    assert names == {
        "harvester.db",
        "secret.key",
        "harvester.lock",
        kept,
        f"{kept}-wal",
        f"secret.key{stamp}",
    }
    assert kept in out
    for name in ("harvester.db", "secret.key"):
        assert stat.S_IMODE((data_dir / name).stat().st_mode) == 0o600
    assert names_in(data_dir / "harvester.db") == ["Anna"]
    assert names_in(data_dir / kept) == ["Later"]  # with the change from the -wal file

    restored = create_db_engine(data_dir / "harvester.db")
    workers = WorkerService(Database(restored), SecretBox.open(data_dir), clock)
    (worker,) = workers.list_workers()
    assert workers.client_data(worker.id).key == WORKER_KEY
    restored.dispose()


def test_restore_into_a_new_folder(
    archive: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "new" / "data"
    monkeypatch.setenv("DATA_DIR", str(folder))

    assert main(["restore", str(archive)]) == 0

    assert names_in(folder / "harvester.db") == ["Anna"]
    assert {file.name for file in folder.iterdir()} == {
        "harvester.db",
        "secret.key",
        "harvester.lock",
    }


def test_restore_from_standard_input(archive: Path, tmp_path: Path) -> None:
    """The way from the host into the container, where the file has another owner."""
    folder = tmp_path / "new"
    with archive.open("rb") as file:
        done = subprocess.run(  # noqa: S603
            [Path(sys.executable).with_name("harvester-admin"), "restore", "-"],
            env={**os.environ, "DATA_DIR": str(folder)},
            stdin=file,
            capture_output=True,
            text=True,
            timeout=WAIT,
            check=False,
        )

    assert (done.returncode, done.stderr) == (0, "")
    assert names_in(folder / "harvester.db") == ["Anna"]


def snapshot(folder: Path) -> dict[str, bytes]:
    return {
        file.name: file.read_bytes()
        for file in folder.iterdir()
        if file.is_file() and file.name != "harvester.lock"
    }


def test_an_archive_with_other_content_is_refused(
    archive: Path, data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "unpacked"
    members_of(archive, source)
    db = ("harvester.db", (source / "harvester.db").read_bytes())
    key = ("secret.key", (source / "secret.key").read_bytes())
    bad = tmp_path.parent / f"{tmp_path.name}-bad.tar.gz"

    for case in (
        [db, key, ("../x", b"x")],
        [("../harvester.db", db[1]), key],
        [("./harvester.db", db[1]), key],
        [("/harvester.db", db[1]), key],
        [db, key, ("notes.txt", b"x")],
        [db, key, key],
        [db],
        [key],
        [],
        [("harvester.db", b"not a database" * 100), key],
        [("harvester.db", b""), key],
        [db, ("secret.key", b"not a key")],
        [db, ("secret.key", key[1] * 10_000)],
    ):
        write_archive(bad, *case)
        before = snapshot(data_dir)
        capsys.readouterr()

        assert main(["restore", str(bad)]) == 1, [name for name, _ in case]

        assert "is not a backup of the harvester" in capsys.readouterr().err
        assert snapshot(data_dir) == before
        assert not list(data_dir.glob(".restore-*"))
        assert not (data_dir.parent / "x").exists()


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE])
def test_an_archive_with_a_link_is_refused(
    archive: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: bytes
) -> None:
    write_archive(tmp_path / "bad.tar.gz", ("harvester.db", b""), kind=kind)

    assert main(["restore", str(tmp_path / "bad.tar.gz")]) == 1
    assert "is not a backup" in capsys.readouterr().err


def test_a_damaged_archive_is_refused(
    archive: Path, data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    whole = archive.read_bytes()
    bad = tmp_path / "bad.tar.gz"
    for content in (b"", b"text", whole[: len(whole) // 2], whole[:-12]):
        bad.write_bytes(content)
        before = snapshot(data_dir)
        capsys.readouterr()

        assert main(["restore", str(bad)]) == 1

        assert "is not a backup" in capsys.readouterr().err
        assert snapshot(data_dir) == before


def test_restore_of_a_missing_file(
    archive: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert main(["restore", str(tmp_path / "missing.tar.gz")]) == 1
    assert "missing.tar.gz: No such file" in capsys.readouterr().err


def test_restore_beside_a_running_server_is_refused(
    archive: Path, engine: Engine, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    engine.dispose()
    env = environment(DATA_DIR=str(data_dir))
    with running(env) as process:
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        capsys.readouterr()

        assert main(["restore", str(archive)]) == 1

        assert "stop" in capsys.readouterr().err
        assert not list(data_dir.glob("*.before-restore-*"))
        assert main(["backup"]) == 0  # that is possible
        process.kill()
        process.wait(WAIT)
        assert main(["restore", str(archive)]) == 0  # the lock ends with the process


class Interrupted(BaseException):
    """What a KeyboardInterrupt is like."""


@pytest.mark.parametrize("fails_at", range(1, 6))
def test_a_restore_that_fails_changes_nothing(
    archive: Path, engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch, fails_at: int
) -> None:
    engine.dispose()
    (data_dir / "harvester.db-wal").write_bytes(b"the last changes")
    before = snapshot(data_dir)
    replace, calls = os.replace, itertools.count(1)

    def failing(source: Path, target: Path) -> None:
        if next(calls) == fails_at:
            raise Interrupted
        replace(source, target)

    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(Interrupted):
        main(["restore", str(archive)])

    assert snapshot(data_dir) == before


def test_a_restore_that_fails_leaves_an_empty_folder_empty(
    archive: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "new"
    monkeypatch.setenv("DATA_DIR", str(folder))
    replace = os.replace

    def failing(source: Path, target: Path) -> None:
        if target.name == "secret.key":
            raise Interrupted
        replace(source, target)

    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(Interrupted):
        main(["restore", str(archive)])

    assert snapshot(folder) == {}


def test_two_restores_in_the_same_second(
    archive: Path, engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.dispose()
    monkeypatch.setattr(admin_cli, "utcnow", lambda: datetime(2026, 12, 24, 10, 30, tzinfo=UTC))

    for _ in range(3):
        assert main(["restore", str(archive)]) == 0

    kept = sorted(path.name for path in data_dir.glob("*.before-restore-*"))
    stamp = "before-restore-20261224T103000Z"
    assert kept == [
        f"{name}.{stamp}{number}"
        for name in ("harvester.db", "secret.key")
        for number in ("", "-2", "-3")
    ]


def test_after_a_killed_restore_nothing_starts(
    archive: Path, engine: Engine, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty folder would let any visitor create the main admin."""
    engine.dispose()
    # Killed at the third move: the database is set aside, no new one is there.
    code = (
        "import os, sys; from harvester.admin_cli import main; real = os.replace; left = [2]\n"
        "def replace(*paths):\n"
        "    if not left[0]: os.kill(os.getpid(), 9)\n"
        "    left[0] -= 1; real(*paths)\n"
        "os.replace = replace; main(['restore', sys.argv[1]])"
    )
    env = environment(DATA_DIR=str(data_dir))
    killed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, archive], env=env, timeout=WAIT, check=False
    )
    assert killed.returncode == -9
    assert not (data_dir / "harvester.db").exists()

    start = subprocess.run(  # noqa: S603
        [HARVESTER], env=env, capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert start.returncode == 1
    assert '"restore_unfinished"' in start.stdout
    assert "harvester-admin restore" in start.stdout
    capsys.readouterr()
    assert main(["backup"]) == 1
    assert "harvester-admin restore" in capsys.readouterr().err

    assert main(["restore", str(archive)]) == 0
    assert names_in(data_dir / "harvester.db") == ["Anna"]
    with running(env):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)


def test_nobody_is_logged_in_after_a_restore(
    archive: Path, token: str, service: AccountService, engine: Engine, data_dir: Path
) -> None:
    """A session that was ended since the backup must not come back."""
    assert service.user_for(token)
    engine.dispose()

    assert main(["restore", str(archive)]) == 0

    with contextlib.closing(sqlite3.connect(data_dir / "harvester.db")) as connection:
        assert connection.execute("SELECT count(*) FROM sessions").fetchone() == (0,)


def test_a_backup_of_a_newer_version_is_refused(
    archive: Path, engine: Engine, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    engine.dispose()
    with contextlib.closing(sqlite3.connect(data_dir / "harvester.db", autocommit=True)) as db:
        db.execute("UPDATE alembic_version SET version_num = '9999'")
    newer = archive.with_name("newer.tar.gz")
    assert main(["backup", "--output", str(newer)]) == 0
    assert main(["restore", str(archive)]) == 0
    before = snapshot(data_dir)
    capsys.readouterr()

    assert main(["restore", str(newer)]) == 1

    assert "newer version of the harvester" in capsys.readouterr().err
    assert snapshot(data_dir) == before


def killed_at(call: str, *arguments: str | Path, data_dir: Path) -> None:
    """Run `harvester-admin` and kill it when it calls ``call``."""
    module, name = call.rsplit(".", 1)
    code = (
        f"import os, sys, {module}; from harvester.admin_cli import main\n"
        f"{module}.{name} = lambda *_, **__: os.kill(os.getpid(), 9)\n"
        "main(sys.argv[1:])"
    )
    killed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, *arguments],
        env=environment(DATA_DIR=str(data_dir)),
        timeout=WAIT,
        check=False,
    )
    assert killed.returncode == -9


def test_what_a_killed_backup_leaves(
    token: str, secrets: SecretBox, engine: Engine, data_dir: Path
) -> None:
    """Nothing with the name of a backup, and no copy for ever."""
    backups = data_dir / "backups"
    killed_at("tarfile.open", "backup", data_dir=data_dir)
    assert [one.name[:8] for one in backups.iterdir()] == [".backup-"]

    assert main(["backup"]) == 0
    (whole,) = backups.iterdir()
    assert whole.name.startswith("harvester-")


def test_a_backup_elsewhere_removes_nothing(
    token: str, secrets: SecretBox, engine: Engine, data_dir: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    foreign = elsewhere / ".backup-photos" / "a.jpg"
    foreign.parent.mkdir(parents=True)
    foreign.touch()

    assert main(["backup", "--output", str(elsewhere / "h.tar.gz")]) == 0

    assert foreign.exists()


def test_what_a_killed_restore_leaves(archive: Path, engine: Engine, data_dir: Path) -> None:
    engine.dispose()
    killed_at("harvester.backup._replace", "restore", archive, data_dir=data_dir)
    assert len(list(data_dir.glob(".restore-*"))) == 1
    in_use = data_dir / "backups" / ".backup-in-use"
    in_use.mkdir(parents=True)
    handle = os.open(in_use, os.O_RDONLY)
    fcntl.flock(handle, fcntl.LOCK_EX)

    backup.remove_leftovers(data_dir)  # as each start does

    assert list(data_dir.glob(".restore-*")) == []
    assert in_use.exists()  # somebody writes a backup now
    os.close(handle)
    backup.remove_leftovers(data_dir)
    assert not in_use.exists()


def test_delete_what_a_restore_has_set_aside(
    archive: Path, engine: Engine, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    engine.dispose()
    assert main(["delete-replaced", "--yes"]) == 0
    assert "nothing to delete" in capsys.readouterr().out
    assert main(["restore", str(archive)]) == 0
    assert "harvester-admin delete-replaced --yes" in capsys.readouterr().out
    kept = {path.name: path.stat().st_size for path in data_dir.glob("*.before-restore-*")}
    others = {path.name for path in data_dir.iterdir()} - kept.keys()
    assert len(kept) == 2

    assert main(["delete-replaced"]) == 2  # names them first
    said = capsys.readouterr()
    assert "--yes" in said.err
    assert all(name in said.err for name in kept)
    assert len(list(data_dir.glob("*.before-restore-*"))) == 2

    assert main(["delete-replaced", "--yes"]) == 0
    said = capsys.readouterr()
    assert all(name in said.out for name in kept)
    assert not list(data_dir.glob("*.before-restore-*"))
    assert {path.name for path in data_dir.iterdir()} == others
    assert names_in(data_dir / "harvester.db")


def test_forget_worker_keys(
    archive: Path, engine: Engine, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The way out when the key file is lost and there is no backup."""
    engine.dispose()
    (data_dir / "secret.key").unlink()
    capsys.readouterr()

    assert main(["forget-worker-keys"]) == 2
    assert "--yes" in capsys.readouterr().err
    assert not (data_dir / "secret.key").exists()

    assert main(["forget-worker-keys", "--yes"]) == 0
    assert "1 " in capsys.readouterr().out
    first = (data_dir / "secret.key").read_bytes()
    assert stat.S_IMODE((data_dir / "secret.key").stat().st_mode) == 0o600
    env = environment(DATA_DIR=str(data_dir))
    with running(env):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        assert main(["forget-worker-keys", "--yes"]) == 1  # the server holds the key in memory
        assert "stop it first" in capsys.readouterr().err
    assert (data_dir / "secret.key").read_bytes() == first

    (data_dir / "secret.key").write_bytes(b"damaged")
    assert main(["forget-worker-keys", "--yes"]) == 0
    assert SecretBox.open(data_dir)


def test_forget_the_key_of_a_language_model(
    database: Database, secrets: SecretBox, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    profiles = ProfileService(database, secrets, clock)
    profiles.create(ProfileData("One"), "key")
    assert main(["forget-worker-keys", "--yes"]) == 0
    assert "1 language models" in capsys.readouterr().out
    assert profiles.list()[0].state == "no_key"


def test_reset_password_makes_no_secret_key(token: str, data_dir: Path) -> None:
    assert main(["reset-password", "Anna"]) == 0

    assert not (data_dir / "secret.key").exists()


@pytest.mark.parametrize("command", [["backup"], ["reset-password", "anna"]])
def test_without_a_database_none_is_created(
    data_dir: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    assert main(command) == 1

    assert str(data_dir / "harvester.db") in capsys.readouterr().err
    assert list(data_dir.iterdir()) == []


def test_a_database_without_tables(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (data_dir / "harvester.db").touch()

    assert main(["reset-password", "anna"]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert "no such table" in err
    assert len(err.splitlines()) == 1


def test_an_invalid_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SESSION_DAYS", "0")

    assert main(["backup"]) == 2
    assert "SESSION_DAYS" in capsys.readouterr().err


def test_the_installed_command(token: str, data_dir: Path) -> None:
    command = Path(sys.executable).with_name("harvester-admin")

    def run(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [command, *arguments],
            env={**os.environ, "DATA_DIR": str(data_dir)},
            capture_output=True,
            text=True,
            timeout=WAIT,
            check=False,
        )

    assert run("reset-password", "nobody").returncode == 1
    reset = run("reset-password", "anna")
    assert reset.returncode == 0
    assert len(reset.stdout.splitlines()) == 1
    assert run().returncode == 2  # no command

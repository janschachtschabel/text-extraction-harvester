"""`harvester-admin`, on real files and next to a service that has them open."""

import contextlib
import os
import re
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harvester.accounts.errors import LoginFailedError
from harvester.accounts.service import AccountService
from harvester.admin_cli import main
from harvester.db import Database

PASSWORD = "correct horse"  # noqa: S105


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


def test_backup_while_another_connection_is_writing(
    database: Database, token: str, data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    with database.write() as session:
        session.connection().exec_driver_sql("UPDATE users SET name = 'Changed'")
        assert main(["backup"]) == 0

    path = Path(capsys.readouterr().out.strip())
    assert path.parent == data_dir / "backups"
    assert path.read_bytes()[18:20] == b"\x01\x01"  # not in WAL mode, so it is one file
    assert re.fullmatch(r"harvester-\d{8}T\d{6}Z\.db", path.name)
    assert names_in(path) == ["Anna"]
    assert [file.name for file in path.parent.iterdir()] == [path.name]  # one complete file
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_backup_output(token: str, tmp_path: Path) -> None:
    path = tmp_path / "my copy?.db"

    assert main(["backup", "--output", str(path)]) == 0
    assert names_in(path) == ["Anna"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_backup_never_overwrites(
    token: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "notes.txt"
    file.write_text("keep me")
    link = tmp_path / "link.db"
    link.symlink_to(tmp_path / "missing.db")

    for path in (file, link, tmp_path, tmp_path / "harvester.db"):
        assert main(["backup", "--output", str(path)]) == 1
        assert str(path) in capsys.readouterr().err

    assert file.read_text() == "keep me"
    assert not (tmp_path / "missing.db").exists()
    assert names_in(tmp_path / "harvester.db") == ["Anna"]


def test_a_failed_backup_leaves_no_file(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (data_dir / "harvester.db").write_bytes(b"this is not a database " * 100)

    assert main(["backup", "--output", str(tmp_path / "copy.db")]) == 1

    assert "not a database" in capsys.readouterr().err
    assert not (tmp_path / "copy.db").exists()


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
            timeout=15,
            check=False,
        )

    assert run("reset-password", "nobody").returncode == 1
    reset = run("reset-password", "anna")
    assert reset.returncode == 0
    assert len(reset.stdout.splitlines()) == 1
    assert run().returncode == 2  # no command

"""The real process: start, readiness, shutdown, and starts that must fail."""

import contextlib
import json
import signal
import sqlite3
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import Clock
from full_disk import no_space_in_the_database
from harvester import server
from harvester.db import Database
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.secrets import SecretBox
from harvester.workers.service import WorkerService
from processes import HARVESTER, environment, running, status_of, wait_for
from speed import WAIT


def test_start_ready_and_stop(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path / "data"))

    with running(env) as process:
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        assert status_of(env["PUBLIC_PORT"], "/health") == 404
        assert (tmp_path / "data" / "harvester.db").is_file()
        assert (tmp_path / "data" / "secret.key").is_file()

        process.send_signal(signal.SIGTERM)
        out, _ = process.communicate(timeout=WAIT)

    assert process.returncode == 0
    events = [json.loads(line)["event"] for line in out.splitlines()]
    assert "request" in events
    assert "shutdown_requested" in events


def test_draining_serves_until_a_second_signal(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path), SHUTDOWN_DRAIN_SECONDS="60")

    with running(env) as process:
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        process.send_signal(signal.SIGTERM)
        wait_for(env["INTERNAL_PORT"], "/ready", 503)
        assert status_of(env["PUBLIC_PORT"], "/") == 200  # still served: the setup

        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=WAIT)

    assert process.returncode == 0


def failed_start(env: dict[str, str]) -> tuple[int, dict[str, str]]:
    """The exit code and the only error line of a start that fails; every line is JSON."""
    result = subprocess.run(  # noqa: S603
        [HARVESTER], env=env, capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert result.stderr == ""
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    (error,) = [line for line in lines if line["level"] != "info"]
    return result.returncode, error


def test_an_invalid_setting_ends_the_start(tmp_path: Path) -> None:
    code, line = failed_start(
        environment(DATA_DIR=str(tmp_path), SETUP_WINDOW_MINUTES="0", SETUP_CODE="geheim")
    )

    assert code == 2
    assert (line["event"], line["level"]) == ("invalid_configuration", "error")
    assert "SETUP_WINDOW_MINUTES" in line["message"]
    assert "geheim" not in json.dumps(line)


def test_a_domain_with_a_scheme_ends_the_start(tmp_path: Path) -> None:
    code, line = failed_start(environment(DATA_DIR=str(tmp_path), DOMAIN="https://example.org"))

    assert code == 2
    assert line["event"] == "invalid_configuration"
    assert "DOMAIN: write only the bare host name, for example srv123456" in line["message"]


@pytest.mark.parametrize("name", ["file", "file/data"])
def test_an_unusable_data_folder_ends_the_start(tmp_path: Path, name: str) -> None:
    (tmp_path / "file").touch()

    code, line = failed_start(environment(DATA_DIR=str(tmp_path / name)))

    assert code == 2
    assert str(tmp_path / name) in line["message"]


def garbage(path: Path) -> None:
    path.write_bytes(b"this is not a database " * 100)


def newer_version(path: Path) -> None:
    with contextlib.closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        connection.execute("INSERT INTO alembic_version VALUES ('9999')")


@pytest.mark.parametrize("spoil", [garbage, Path.mkdir])
def test_an_unusable_database_ends_the_start(tmp_path: Path, spoil: Callable[[Path], None]) -> None:
    path = tmp_path / "harvester.db"
    spoil(path)

    code, line = failed_start(environment(DATA_DIR=str(tmp_path)))

    assert code == 1
    assert (line["event"], line["level"]) == ("database_start_failed", "error")
    assert line["path"] == str(path)
    assert line["exception"]


def test_data_of_a_newer_version_end_the_start_with_the_way_out(tmp_path: Path) -> None:
    path = tmp_path / "harvester.db"
    newer_version(path)
    before = path.read_bytes()
    env = environment(DATA_DIR=str(tmp_path))

    code, line = failed_start(env)

    assert code == 1
    assert (line["event"], line["level"]) == ("database_from_newer_version", "error")
    assert "newer version of the harvester" in line["message"]
    assert "Nothing was changed" in line["message"]
    assert "Start the newer version again" in line["message"]
    assert "harvester-admin restore FILE" in line["message"]

    (tmp_path / "backups").mkdir()
    for day in ("20261223", "20261224"):
        (tmp_path / "backups" / f"before-update-{day}T103000Z.tar.gz").touch()
    _, line = failed_start(env)
    file = tmp_path / "backups" / "before-update-20261224T103000Z.tar.gz"
    assert f"harvester-admin restore {file}" in line["message"]
    assert path.read_bytes() == before


def test_the_data_are_for_nobody_else(tmp_path: Path) -> None:
    """Neither those of an older version, which let every account of the server read them."""
    env = environment(DATA_DIR=str(tmp_path))
    (tmp_path / "harvester.db.gone").symlink_to("nothing")  # whose rights cannot be set
    for _ in range(2):
        with running(env) as process:
            wait_for(env["INTERNAL_PORT"], "/ready", 200)
            files = [one for one in tmp_path.iterdir() if one.is_file()]
            assert "harvester.db-wal" in {one.name for one in files}
            modes = {one.name: stat.S_IMODE(one.stat().st_mode) for one in files}
            assert set(modes.values()) == {0o600}, modes
            process.kill()  # so that the write-ahead log stays
            process.wait(WAIT)
        for one in files:
            one.chmod(0o644)
        (tmp_path / "secret.key").chmod(0o600)
        (tmp_path / "harvester.lock").chmod(0o600)
        (tmp_path / "reserve").unlink(missing_ok=True)


def test_a_full_disk_ends_the_start_with_a_clear_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """What is written before anybody can log in finds no room."""

    def full(*_: object, **__: object) -> None:
        raise no_space_in_the_database()

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "create_public_app", full)
    with pytest.raises(SystemExit) as caught:
        server.main()
    assert caught.value.code == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    (error,) = [line for line in lines if line["level"] == "error"]
    assert (error["event"], str(tmp_path) in error["message"]) == ("disk_full", True)


def test_a_second_process_on_the_same_data_does_not_start(tmp_path: Path) -> None:
    """Two would send every page twice and could replace each other's data."""
    env = environment(DATA_DIR=str(tmp_path))
    with running(env):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        code, line = failed_start(environment(DATA_DIR=str(tmp_path)))
        assert status_of(env["INTERNAL_PORT"], "/ready") == 200

    assert code == 1
    assert line["event"] == "data_folder_in_use"
    assert str(tmp_path) in line["message"]


def test_an_unusable_lock_file_ends_the_start(tmp_path: Path) -> None:
    (tmp_path / "harvester.lock").mkdir()

    code, line = failed_start(environment(DATA_DIR=str(tmp_path)))

    assert (code, line["event"]) == (2, "invalid_configuration")
    assert str(tmp_path / "harvester.lock") in line["message"]


@pytest.mark.parametrize("of", ["worker", "model"])
def test_a_lost_secret_key_ends_the_start(
    database: Database, secrets: SecretBox, clock: Clock, tmp_path: Path, of: str
) -> None:
    if of == "worker":
        WorkerService(database, secrets, clock).add("One", "https://example.org", "key")
    else:
        ProfileService(database, secrets, clock).create(ProfileData("One"), "key")
    (tmp_path / "secret.key").unlink()

    code, line = failed_start(environment(DATA_DIR=str(tmp_path)))

    assert code == 1
    assert line["event"] == "secret_key_unusable"
    assert str(tmp_path / "secret.key") in line["message"]
    assert "harvester-admin restore" in line["message"]
    assert "harvester-admin forget-worker-keys" in line["message"]
    assert not (tmp_path / "secret.key").exists()


def test_an_unreadable_secret_key_ends_the_start(tmp_path: Path) -> None:
    (tmp_path / "secret.key").mkdir()

    code, line = failed_start(environment(DATA_DIR=str(tmp_path)))

    assert (code, line["event"]) == (1, "secret_key_unusable")

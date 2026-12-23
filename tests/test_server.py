"""The real process: start, readiness, shutdown, and starts that must fail."""

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

HARVESTER = Path(sys.executable).with_name("harvester")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def environment(**values: str) -> dict[str, str]:
    return {
        **os.environ,
        "PUBLIC_HOST": "127.0.0.1",
        "INTERNAL_HOST": "127.0.0.1",
        "PUBLIC_PORT": str(free_port()),
        "INTERNAL_PORT": str(free_port()),
        **values,
    }


def status_of(port: str, path: str) -> int | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return None  # not listening


def wait_for(port: str, path: str, status: int, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while (seen := status_of(port, path)) != status:
        assert time.monotonic() < deadline, f"{path} answered {seen}, not {status}"
        time.sleep(0.05)


@contextlib.contextmanager
def running(env: dict[str, str]) -> Iterator[subprocess.Popen[str]]:
    process = subprocess.Popen([HARVESTER], env=env, stdout=subprocess.PIPE, text=True)  # noqa: S603
    try:
        yield process
    finally:
        process.kill()
        process.communicate()


def test_start_ready_and_stop(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path / "data"))

    with running(env) as process:
        wait_for(env["INTERNAL_PORT"], "/ready", 200, 15)
        assert status_of(env["PUBLIC_PORT"], "/health") == 404
        assert (tmp_path / "data" / "harvester.db").is_file()

        process.send_signal(signal.SIGTERM)
        out, _ = process.communicate(timeout=10)

    assert process.returncode == 0
    events = [json.loads(line)["event"] for line in out.splitlines()]
    assert "request" in events
    assert "shutdown_requested" in events


def test_draining_serves_until_a_second_signal(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path), SHUTDOWN_DRAIN_SECONDS="60")

    with running(env) as process:
        wait_for(env["INTERNAL_PORT"], "/ready", 200, 15)
        process.send_signal(signal.SIGTERM)
        wait_for(env["INTERNAL_PORT"], "/ready", 503, 5)
        assert status_of(env["PUBLIC_PORT"], "/") == 404  # still served

        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=10)

    assert process.returncode == 0


def failed_start(env: dict[str, str]) -> tuple[int, dict[str, str]]:
    """The exit code and the only log line of a start that fails."""
    result = subprocess.run(  # noqa: S603
        [HARVESTER], env=env, capture_output=True, text=True, timeout=15, check=False
    )
    assert result.stderr == ""
    (line,) = result.stdout.splitlines()
    return result.returncode, json.loads(line)


def test_an_invalid_setting_ends_the_start(tmp_path: Path) -> None:
    code, line = failed_start(
        environment(DATA_DIR=str(tmp_path), SETUP_WINDOW_MINUTES="0", SETUP_CODE="geheim")
    )

    assert code == 2
    assert (line["event"], line["level"]) == ("invalid_configuration", "error")
    assert "SETUP_WINDOW_MINUTES" in line["message"]
    assert "geheim" not in json.dumps(line)


@pytest.mark.parametrize("name", ["file", "file/data"])
def test_an_unusable_data_folder_ends_the_start(tmp_path: Path, name: str) -> None:
    (tmp_path / "file").touch()

    code, line = failed_start(environment(DATA_DIR=str(tmp_path / name)))

    assert code == 2
    assert str(tmp_path / name) in line["message"]

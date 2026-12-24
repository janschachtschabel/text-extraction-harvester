"""Run the real service as a process."""

import contextlib
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO

from speed import WAIT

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
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return None  # not listening


def wait_for(port: str, path: str, status: int, seconds: float = WAIT) -> None:
    deadline = time.monotonic() + seconds
    while (seen := status_of(port, path)) != status:
        assert time.monotonic() < deadline, f"{path} answered {seen}, not {status}"
        time.sleep(0.05)


@contextlib.contextmanager
def running(
    env: dict[str, str],
    stdout: IO[str] | int = subprocess.PIPE,
    command: Sequence[str | Path] = (HARVESTER,),
) -> Iterator[subprocess.Popen[str]]:
    """The service as a process of its own. A pipe that nobody reads is full after some hundred
    requests; a longer test gives a file."""
    process = subprocess.Popen(command, env=env, stdout=stdout, text=True)  # noqa: S603
    try:
        yield process
    finally:
        process.kill()
        process.communicate()

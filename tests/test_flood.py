"""A flood of logins without an account must not take the service away from everybody else."""

import contextlib
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
from statistics import median
from threading import Event
from urllib.parse import urlencode

import pytest

from processes import environment, running, status_of, wait_for
from speed import WAIT

PARALLEL = 100
# Without a flood both answer within milliseconds. Docker's health check gives up after 3 s.
MOST_SECONDS = 2.0


@contextlib.contextmanager
def flood(port: str) -> Iterator[list[int]]:
    """Keep 100 visitors trying to log in, each with an invented name and from another address,
    so that no limit on failed attempts ends the flood. Yields the statuses seen so far."""
    origin = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    numbers = count()
    statuses: list[int] = []
    stop = Event()

    def attack(_: int) -> None:
        while not stop.wait(0.2):
            number = next(numbers)
            request = urllib.request.Request(  # noqa: S310
                f"{origin}/login",
                urlencode({"name": f"nobody-{number}", "password": "wrong horse"}).encode(),
                {"Origin": origin, "X-Forwarded-For": f"10.0.{number // 256 % 256}.{number % 256}"},
            )
            try:
                opener.open(request, timeout=WAIT).close()
            except urllib.error.HTTPError as error:
                statuses.append(error.code)
                error.close()

    with ThreadPoolExecutor(PARALLEL) as pool:
        attackers = [pool.submit(attack, number) for number in range(PARALLEL)]
        try:
            yield statuses
        finally:
            stop.set()
    for attacker in attackers:
        attacker.result()


def seconds_for(port: str, path: str) -> float:
    started = time.monotonic()
    assert status_of(port, path) == 200, path
    return time.monotonic() - started


@pytest.mark.xdist_group("measured")
def test_a_login_flood_stalls_neither_the_probe_nor_the_pages(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path / "data"))
    with (tmp_path / "log").open("w") as log, running(env, log):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        with flood(env["PUBLIC_PORT"]) as statuses:
            deadline = time.monotonic() + WAIT
            while len(statuses) < PARALLEL:
                assert time.monotonic() < deadline, "the flood does not get answers"
                time.sleep(0.05)
            took = [
                (path, seconds_for(env[port], path))
                for _ in range(5)
                for port, path in (("INTERNAL_PORT", "/ready"), ("PUBLIC_PORT", "/login"))
            ]

    # The one in the middle: the computer may be busy for a moment, but a flood that stalls them
    # stalls each.
    usual = {path: median(t for one, t in took if one == path) for path, _ in took}
    print(took, {status: statuses.count(status) for status in set(statuses)})
    assert max(usual.values()) < MOST_SECONDS, took
    assert set(statuses) == {401, 503}

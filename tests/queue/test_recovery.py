"""The real process is killed in the middle of a run and started again."""

import json
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from fakes.worker import FakeWorker
from harvester.db import Database, utcnow
from harvester.queue.store import QueueStore
from harvester.secrets import SecretBox
from harvester.workers.service import WorkerService
from processes import environment, running, status_of, wait_for
from queue_tools import OPTIONS, tasks_of
from speed import WAIT


def until(condition: Callable[[], bool], seconds: float = WAIT) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        threading.Event().wait(0.02)


def test_a_killed_server_loses_no_page(
    database: Database, secrets: SecretBox, tmp_path: Path
) -> None:
    store = QueueStore(database, utcnow)
    pages = [f"https://h{n % 12}.example/{n}" for n in range(60)]
    env = environment(DATA_DIR=str(tmp_path))
    with FakeWorker(latency=0.3) as fake:
        WorkerService(database, secrets, utcnow).add("One", fake.url, fake.key)
        run_id = store.create_run("Run", pages, OPTIONS, pages_per_minute=600)

        with (tmp_path / "first.log").open("w") as log, running(env, log) as process:
            until(lambda: 0 < store.runs(run_id=run_id)[0].counts["done"] < 60)
            fake.hold()
            until(lambda: store.runs(run_id=run_id)[0].counts["sent"] > 0)
            process.kill()
            process.wait(WAIT)
        before = store.runs(run_id=run_id)[0]
        assert before.state == "active"
        assert before.counts["sent"] > 0

        fake.release()
        with (tmp_path / "second.log").open("w") as log, running(env, log) as process:
            wait_for(env["INTERNAL_PORT"], "/ready", 200)
            until(lambda: store.runs(run_id=run_id)[0].state == "finished")
            process.terminate()
            assert process.wait(WAIT) == 0

    after = store.runs(run_id=run_id)[0]
    assert after.counts["done"] == 60
    tasks = tasks_of(database)
    assert {task.attempts for task in tasks} == {1}  # each one ended exactly once
    assert set(Counter(visit.url for visit in fake.visits)) == set(pages)
    events = [json.loads(line) for line in (tmp_path / "second.log").read_text().splitlines()]
    names = [event["event"] for event in events]
    assert "dispatcher_started" in names
    assert "dispatcher_stopped" in names
    assert not [event for event in events if event["level"] in ("error", "critical")]
    assert fake.key not in (tmp_path / "second.log").read_text()


def test_a_dispatcher_that_does_not_run_is_seen(
    database: Database, secrets: SecretBox, tmp_path: Path
) -> None:
    """The database lacks a table of the queue: the pages are served, but /ready says no."""
    env = environment(DATA_DIR=str(tmp_path))
    with database.write() as session:
        session.connection().exec_driver_sql("DROP TABLE site_pauses")
        session.connection().exec_driver_sql("ALTER TABLE worker_jobs RENAME TO gone")
    with (tmp_path / "log").open("w") as log, running(env, log) as process:
        wait_for(env["PUBLIC_PORT"], "/", 200)
        until(lambda: "dispatcher_crashed" in (tmp_path / "log").read_text())
        assert status_of(env["INTERNAL_PORT"], "/ready") == 503
        assert status_of(env["INTERNAL_PORT"], "/health") == 200
        process.terminate()
        assert process.wait(WAIT) == 0

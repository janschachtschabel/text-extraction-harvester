import threading
import time
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from conftest import Clock
from harvester import internal
from harvester.app import create_public_app
from harvester.db import Database, create_db_engine
from harvester.internal import Readiness, create_internal_app
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.workers.service import WorkerService
from queue_tools import OPTIONS
from speed import WAIT


def client_for(database: Database, readiness: Readiness | None = None) -> TestClient:
    return TestClient(create_internal_app(database, readiness=readiness or Readiness()))


def test_health_answers_without_the_public_server(database: Database) -> None:
    response = client_for(database).get("/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_ready_follows_the_public_server(database: Database) -> None:
    readiness = Readiness()
    client = client_for(database, readiness)

    assert client.get("/ready").status_code == 503
    readiness.mark_listening()
    assert client.get("/ready").status_code == 200
    readiness.mark_draining()
    assert client.get("/ready").status_code == 503


def test_ready_is_503_without_the_database(tmp_path: Path) -> None:
    readiness = Readiness()
    readiness.mark_listening()
    broken = Database(create_db_engine(tmp_path / "missing" / "harvester.db"))

    assert client_for(broken, readiness).get("/ready").status_code == 503


def test_ready_does_not_wait_long_for_the_database(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    readiness = Readiness()
    readiness.mark_listening()
    client = client_for(database, readiness)
    go_on = threading.Event()
    read = database.read

    def stuck_read() -> AbstractContextManager[Session]:
        go_on.wait(WAIT)
        return read()

    monkeypatch.setattr(database, "read", stuck_read)
    monkeypatch.setattr(internal, "DATABASE_WAIT_SECONDS", 0.1)
    try:
        started = time.monotonic()
        # The second one finds the only thread for these checks still in use.
        assert [client.get("/ready").status_code for _ in range(2)] == [503, 503]
        assert time.monotonic() - started < 20
    finally:
        go_on.set()

    monkeypatch.setattr(internal, "DATABASE_WAIT_SECONDS", 5)
    assert client.get("/ready").status_code == 200


@pytest.mark.xdist_group("measured")
def test_ready_while_a_write_takes_long(database: Database) -> None:
    """Readers do not wait for the write lock, also when other writers already do."""
    readiness = Readiness()
    readiness.mark_listening()
    client = client_for(database, readiness)

    def write() -> None:
        with database.write():
            pass

    waiting = [threading.Thread(target=write) for _ in range(4)]
    with database.write():
        for thread in waiting:
            thread.start()
        time.sleep(0.2)
        # One that waits for the lock, which nobody gives back, would answer 503.
        assert client.get("/ready").status_code == 200
        assert all(thread.is_alive() for thread in waiting)
    for thread in waiting:
        thread.join()


def test_ready_needs_the_dispatcher(database: Database) -> None:
    running = [True]
    readiness = Readiness(lambda: running[0])
    readiness.mark_listening()
    client = client_for(database, readiness)

    assert client.get("/ready").status_code == 200
    running[0] = False
    assert client.get("/ready").status_code == 503


def test_the_metrics_of_the_queue(database: Database, secrets: SecretBox, clock: Clock) -> None:
    store, workers = QueueStore(database, clock), WorkerService(database, secrets, clock)
    store.create_run("Run", ["https://example.org/1", "https://example.org/2", "x"], OPTIONS)
    worker = workers.add("One", "https://one.example", "key")
    app = create_internal_app(database, readiness=Readiness(), queue=store, workers=workers)
    client = TestClient(app)

    text = client.get("/metrics").text
    assert 'harvester_tasks{state="queued"} 2.0' in text
    assert 'harvester_tasks{state="failed"} 1.0' in text
    assert f'harvester_worker_state{{state="unreachable",worker_id="{worker.id}"}} 1.0' in text
    assert 'harvester_pages_total{outcome="retried"}' in text

    workers.set_enabled(worker.id, False)
    text = client.get("/metrics").text
    assert f'harvester_worker_state{{state="off",worker_id="{worker.id}"}} 1.0' in text
    assert 'harvester_worker_state{state="unreachable"' not in text


def test_the_metrics_without_the_database(secrets: SecretBox, clock: Clock, tmp_path: Path) -> None:
    broken = Database(create_db_engine(tmp_path / "missing" / "harvester.db"))
    store, workers = QueueStore(broken, clock), WorkerService(broken, secrets, clock)
    app = create_internal_app(broken, readiness=Readiness(), queue=store, workers=workers)

    response = TestClient(app).get("/metrics")

    assert response.status_code == 200
    assert "python_info" in response.text


def test_metrics(database: Database) -> None:
    response = client_for(database).get("/metrics")

    assert response.status_code == 200
    assert "python_info" in response.text


@pytest.mark.parametrize("path", ["/health", "/ready", "/metrics", "/openapi.json", "/docs"])
def test_the_public_app_has_no_internal_route(
    database: Database, secrets: SecretBox, path: str
) -> None:
    client = TestClient(create_public_app(Settings(), database, secrets))

    assert client.get(path).status_code == 404


def test_the_internal_app_has_no_openapi(database: Database) -> None:
    assert client_for(database).get("/openapi.json").status_code == 404


def test_the_public_app_carries_its_state(database: Database, secrets: SecretBox) -> None:
    settings = Settings()
    moment = datetime(2026, 12, 24, tzinfo=UTC)

    state = create_public_app(settings, database, secrets, now=lambda: moment).state

    assert state.settings is settings
    assert state.database is database
    assert state.now() == moment
    assert state.started_at == moment
    assert isinstance(state.workers, WorkerService)
    assert isinstance(state.queue, QueueStore)
    assert isinstance(state.dispatcher, Dispatcher)

"""Shared pytest fixtures."""

import gc
import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
import structlog
from argon2 import PasswordHasher
from sqlalchemy import Engine

from harvester.accounts import passwords
from harvester.accounts.service import AccountService
from harvester.db import Database, create_db_engine, migrate
from harvester.secrets import SecretBox
from harvester.settings import Settings


class Clock:
    """A clock that only a test moves."""

    def __init__(self) -> None:
        self.time = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.time

    def advance(self, **span: float) -> None:
        self.time += timedelta(**span)


def in_parallel(calls: list[Callable[[], object]]) -> list[object]:
    """Run all calls at the same moment, each in its own thread; an error is its result."""
    barrier = Barrier(len(calls))

    def run(call: Callable[[], object]) -> object:
        barrier.wait()
        try:
            return call()
        except Exception as error:
            return error

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings of the developer's shell must not reach the tests."""
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """An engine on a new, empty database file."""
    engine = create_db_engine(tmp_path / "harvester.db")
    yield engine
    engine.dispose()


@pytest.fixture
def database(engine: Engine) -> Database:
    """A migrated database without rows."""
    migrate(engine)
    return Database(engine)


@pytest.fixture
def secrets(tmp_path: Path) -> SecretBox:
    """The encryption of the installation in ``tmp_path``, beside its database."""
    return SecretBox.open(tmp_path)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def fast_hashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real Argon2 with the smallest parameters, for tests with many logins."""
    hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(passwords, "_HASHER", hasher)
    monkeypatch.setattr(passwords, "_DUMMY_HASH", hasher.hash("nobody"))


type MakeService = Callable[..., AccountService]


@pytest.fixture
def make_service(database: Database, clock: Clock, fast_hashing: None) -> MakeService:
    """Build a service on the test database that has started just now."""

    def make(*, setup_code: str | None = None) -> AccountService:
        return AccountService(
            database,
            setup_code=setup_code,
            setup_window=timedelta(minutes=60),
            session_lifetime=timedelta(days=14),
            started_at=clock(),
            now=clock,
        )

    return make


@pytest.fixture
def service(make_service: MakeService) -> AccountService:
    return make_service()


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """`configure_logging` changes process-wide state; put it back after each test.

    Its handler writes to the `sys.stdout` of the moment, which under `capsys` is a capture
    stream that pytest closes after the test.
    """
    names = (
        *(None, "uvicorn", "uvicorn.error", "uvicorn.access"),
        *("httpx", "httpcore", "httpx2", "httpcore2", "openai"),
    )
    loggers = [logging.getLogger(name) for name in names]
    saved = [(log, list(log.handlers), log.level, log.propagate, log.disabled) for log in loggers]
    yield
    for log, handlers, level, propagate, disabled in saved:
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate
        log.disabled = disabled
    structlog.reset_defaults()


@pytest.fixture(autouse=True)
def only_own_garbage(request: pytest.FixtureRequest) -> Iterator[None]:
    """A test that measures time does not pay for what earlier ones have left: walking through all
    of that takes Python 1 to 2 seconds, whenever it happens to collect its garbage."""
    marker = request.node.get_closest_marker("xdist_group")
    if marker is None or marker.args != ("measured",):
        yield
        return
    gc.collect()
    gc.freeze()
    yield
    gc.unfreeze()

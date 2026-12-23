"""Shared pytest fixtures."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog
from sqlalchemy import Engine

from harvester.db import Database, create_db_engine, migrate
from harvester.settings import Settings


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


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """`configure_logging` changes process-wide state; put it back after each test.

    Its handler writes to the `sys.stdout` of the moment, which under `capsys` is a capture
    stream that pytest closes after the test.
    """
    loggers = [logging.getLogger(n) for n in (None, "uvicorn", "uvicorn.error", "uvicorn.access")]
    saved = [(log, list(log.handlers), log.level, log.propagate, log.disabled) for log in loggers]
    yield
    for log, handlers, level, propagate, disabled in saved:
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate
        log.disabled = disabled
    structlog.reset_defaults()

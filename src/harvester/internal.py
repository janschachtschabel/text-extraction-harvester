"""The internal app (port 9090): probes and metrics. Never published by the compose file."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import structlog
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from harvester.db import Database
from harvester.queue.metrics import read_states
from harvester.queue.store import QueueStore
from harvester.tracing import TraceMiddleware
from harvester.workers.service import WorkerService

DATABASE_WAIT_SECONDS = 2.0  # Docker's health check gives up after 3 s

_log = structlog.get_logger(__name__)


class Readiness:
    """Whether the process may get traffic: the public server listens, the shutdown has not begun
    and the queue is worked on. The server sets the first two; ``/ready`` reads them."""

    def __init__(self, queue_runs: Callable[[], bool] = lambda: True) -> None:
        self._queue_runs = queue_runs
        self._listening = False
        self._draining = False

    def mark_listening(self) -> None:
        """The public server has started and accepts connections."""
        self._listening = True

    def mark_draining(self) -> None:
        """The shutdown has begun: ask for no new traffic, keep serving for now."""
        self._draining = True

    @property
    def ready(self) -> bool:
        return self._listening and not self._draining and self._queue_runs()


def _answers(database: Database) -> bool:
    try:
        with database.read() as session:
            session.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        _log.warning("database_unavailable", error=type(error).__name__)
        return False
    return True


def create_internal_app(
    database: Database,
    *,
    readiness: Readiness,
    queue: QueueStore | None = None,
    workers: WorkerService | None = None,
) -> FastAPI:
    """Build the internal app. It has no OpenAPI spec and no docs. With ``queue`` and ``workers``
    the metrics have their states."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    # A thread of its own: those that serve the pages can all be in use. Only one, so checks of
    # a database that hangs do not pile up.
    checks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ready")
    figures = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics")

    async def database_answers() -> bool:
        check = asyncio.get_running_loop().run_in_executor(
            checks, copy_context().run, _answers, database
        )
        try:
            return await asyncio.wait_for(check, DATABASE_WAIT_SECONDS)
        except TimeoutError:
            _log.warning("database_unavailable", error="no answer in time")
            return False

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness: the process answers. It does not look at the database."""
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(response: Response) -> dict[str, str]:
        """Readiness: 200 when the public server listens, no shutdown has begun, the dispatcher
        of the queue runs and the database answers in time; else 503."""
        if readiness.ready and await database_answers():
            return {"status": "ready"}
        response.status_code = 503
        return {"status": "not_ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        if queue is not None and workers is not None:
            reading = asyncio.get_running_loop().run_in_executor(
                figures, read_states, queue, workers
            )
            try:
                await asyncio.wait_for(reading, DATABASE_WAIT_SECONDS)
            except (TimeoutError, SQLAlchemyError) as error:  # the rest is still worth showing
                _log.warning("metrics_incomplete", error=type(error).__name__)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.add_middleware(TraceMiddleware)
    return app

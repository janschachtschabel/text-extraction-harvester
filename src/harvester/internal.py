"""The internal app (port 9090): probes and metrics. Never published by the compose file."""

import structlog
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from harvester.db import Database
from harvester.tracing import TraceMiddleware

_log = structlog.get_logger(__name__)


class Readiness:
    """Whether the process may get traffic: the public server listens and the shutdown has not
    begun. The server sets both; ``/ready`` reads them."""

    def __init__(self) -> None:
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
        return self._listening and not self._draining


def _answers(database: Database) -> bool:
    try:
        with database.read() as session:
            session.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        _log.warning("database_unavailable", error=type(error).__name__)
        return False
    return True


def create_internal_app(database: Database, *, readiness: Readiness) -> FastAPI:
    """Build the internal app. It has no OpenAPI spec and no docs."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Liveness: the process answers. It does not look at the database."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready(response: Response) -> dict[str, str]:
        """Readiness: 200 when the public server listens, no shutdown has begun and the database
        answers; else 503."""
        if readiness.ready and _answers(database):
            return {"status": "ready"}
        response.status_code = 503
        return {"status": "not_ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.add_middleware(TraceMiddleware)
    return app

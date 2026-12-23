"""The public app (port 8080)."""

from collections.abc import Callable
from datetime import datetime

from fastapi import FastAPI

from harvester.db import Database, utcnow
from harvester.settings import Settings
from harvester.tracing import TraceMiddleware


def create_public_app(
    settings: Settings, database: Database, *, now: Callable[[], datetime] = utcnow
) -> FastAPI:
    """Build the public app. It has no OpenAPI spec and no docs."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.database = database
    app.state.now = now
    app.state.started_at = now()

    # Added last, so it is the outermost middleware and sees every request.
    app.add_middleware(TraceMiddleware)
    return app

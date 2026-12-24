"""The public app (port 8080)."""

from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import FastAPI

from harvester.accounts.service import AccountService
from harvester.db import Database, utcnow
from harvester.exports.service import ExportService
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore
from harvester.records.service import RecordService, store_result
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.service import SourceService
from harvester.tracing import TraceMiddleware
from harvester.ui import add_ui
from harvester.ui.kept_keys import KeptKeys
from harvester.workers.service import WorkerService


def create_public_app(
    settings: Settings,
    database: Database,
    secrets: SecretBox,
    *,
    now: Callable[[], datetime] = utcnow,
) -> FastAPI:
    """Build the public app. It has no OpenAPI spec and no docs."""
    # No redirect for a trailing slash: it would name the scheme, which is wrong behind a proxy.
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.state.settings = settings
    app.state.database = database
    app.state.now = now
    app.state.started_at = now()
    code = settings.setup_code
    app.state.accounts = AccountService(
        database,
        setup_code=None if code is None else code.get_secret_value(),
        setup_window=timedelta(minutes=settings.setup_window_minutes),
        session_lifetime=timedelta(days=settings.session_days),
        started_at=app.state.started_at,
        now=now,
    )
    workers = app.state.workers = WorkerService(database, secrets, now)
    queue = app.state.queue = QueueStore(database, now)
    # The server starts and stops it. Where it does not run, runs only wait.
    app.state.dispatcher = Dispatcher(database, workers, queue, store_result, now=now)
    # The server starts and stops this one, too.
    exports = app.state.exports = ExportService(
        database, settings.data_dir, now, keep=timedelta(days=settings.export_days)
    )
    app.state.sources = SourceService(database, now, on_removed=exports.wake)
    app.state.records = RecordService(database)
    app.state.kept_keys = KeptKeys(now)

    add_ui(app)
    # Added last, so it is the outermost middleware and sees every request.
    app.add_middleware(TraceMiddleware)
    return app

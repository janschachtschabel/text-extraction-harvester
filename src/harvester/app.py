"""The public app (port 8080)."""

from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import FastAPI

from harvester import disk
from harvester.accounts.service import AccountService
from harvester.chat.service import ChatService
from harvester.db import Database, utcnow
from harvester.exports.service import ExportService
from harvester.feeds.service import FeedService
from harvester.jobs.service import JobsService
from harvester.llm.caller import Caller
from harvester.llm.estimate import Estimator
from harvester.llm.figures import LlmFigures
from harvester.llm.jobs import JobService
from harvester.llm.profiles import ProfileService
from harvester.llm.runner import LlmRunner
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.previews.runner import PreviewRunner
from harvester.previews.service import PreviewService
from harvester.proposals.service import ProposalService
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore
from harvester.records.service import RecordService, store_result
from harvester.rules.service import RulesService
from harvester.secrets import SecretBox
from harvester.selection.service import SelectionService
from harvester.settings import Settings
from harvester.sources.discovery import DiscoveryService
from harvester.sources.service import SourceService
from harvester.statistics import Statistics
from harvester.tracing import TraceMiddleware
from harvester.ui import add_ui
from harvester.ui.kept_keys import KeptKeys
from harvester.ui.routes_llm import LlmCheck
from harvester.ui.sent_forms import SentForms
from harvester.ui.set_reports import Reports
from harvester.ui.uploads import KeptFile, Uploads
from harvester.updates.service import UpdateService
from harvester.workers.service import CheckResult as WorkerCheck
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
    has_room = disk.room_in(settings.data_dir)
    queue = app.state.queue = QueueStore(database, now, has_room=has_room)
    # The server starts and stops the dispatcher, the discoveries, the judgements, the jobs for
    # rules, the chats, the updates, the exports, the stable links, and the runners of the metadata,
    # of the language models and of the previews. Where they do not run, work only waits.
    dispatcher = app.state.dispatcher = Dispatcher(
        database, workers, queue, store_result, now=now, has_room=has_room
    )
    exports = app.state.exports = ExportService(
        database, settings.data_dir, now, keep=timedelta(days=settings.export_days)
    )
    feeds = app.state.feeds = FeedService(database, settings.data_dir, now, domain=settings.domain)
    previews = app.state.previews = PreviewService(database, settings.data_dir, now)
    preview_runner = app.state.preview_runner = PreviewRunner(previews, dispatcher, now=now)

    def tidy_files() -> None:
        exports.wake()
        feeds.wake()
        preview_runner.sweep_soon()

    def look_again() -> None:
        dispatcher.wake()
        discoveries.wake()

    sources = app.state.sources = SourceService(
        *(database, now),
        queue=queue,
        on_removed=tidy_files,
        on_agreement=look_again,
        on_workers=look_again,
    )
    metadata = app.state.metadata = MetadataService(database, now)
    metadata.sync_builtin()
    profiles = app.state.llm_profiles = ProfileService(database, secrets, now)
    app.state.records = RecordService(database, metadata, now)
    metadata_runner = app.state.metadata_runner = MetadataRunner(
        database, metadata, now, has_room=has_room
    )
    llm_runner = app.state.llm_runner = LlmRunner(
        database, profiles, metadata_runner, now=now, has_room=has_room
    )
    llm_jobs = app.state.llm_jobs = JobService(database, now, on_change=llm_runner.wake)
    app.state.llm_estimates = Estimator(database, metadata, profiles)
    app.state.llm_figures = LlmFigures(database, metadata, profiles)
    app.state.statistics = Statistics(
        database,
        now,
        zone=settings.zone,
        keep=timedelta(days=settings.keep_tasks_days) or None,
    )
    discoveries = DiscoveryService(database, sources, dispatcher, now=now)
    app.state.discoveries = discoveries
    updates = app.state.updates = UpdateService(
        database,
        sources,
        discoveries,
        llm_jobs,
        now,
        settings.zone,
        keep_tasks=timedelta(days=settings.keep_tasks_days) or None,
        keep_changes=timedelta(days=settings.keep_changes_days) or None,
        on_run=dispatcher.wake,
        has_room=has_room,
    )
    caller = app.state.llm_caller = Caller(database, profiles, now, has_room=has_room)
    proposals = app.state.proposals = ProposalService(
        *(database, now, sources, discoveries, metadata, updates), on_run=dispatcher.wake
    )
    proposals.settle_interrupted()
    judgements = updates.judges = app.state.judgements = SelectionService(
        *(database, sources, dispatcher, caller, proposals, now)
    )
    app.state.rules = RulesService(database, sources, metadata, dispatcher, caller, now)
    app.state.jobs = JobsService(
        *(database, queue, discoveries, updates, judgements, llm_jobs), on_runs=dispatcher.wake
    )
    proposals.jobs, proposals.exports = app.state.jobs, exports
    chats = app.state.chats = ChatService(
        *(database, caller, proposals, judgements, sources, discoveries),
        *(app.state.records, metadata, updates, app.state.statistics, dispatcher),
        *(app.state.llm_estimates, now),
        workers=workers,
        jobs=app.state.jobs,
    )
    proposals.on_decided = chats.note
    app.state.kept_keys = KeptKeys[WorkerCheck](now)
    app.state.kept_llm_keys = KeptKeys[LlmCheck](now)
    app.state.sent_forms = SentForms()
    app.state.uploads = Uploads(settings.data_dir)
    app.state.kept_file = KeptFile(settings.data_dir)
    app.state.set_reports = Reports()

    add_ui(app)
    # Added last, so it is the outermost middleware and sees every request.
    app.add_middleware(TraceMiddleware)
    return app

"""Entry point: run the public and the internal app on two ports in one process.

The start creates ``DATA_DIR``, takes it for this process alone, migrates the database (after a
backup, if that changes anything) and opens the secret key before a port opens. ``/ready``
(internal app) answers 200 only once the public server listens. On SIGTERM or SIGINT:

1. ``/ready`` turns 503 at once, while both servers keep serving for ``SHUTDOWN_DRAIN_SECONDS``
   (a second signal ends this wait early);
2. the public server stops accepting connections and gives requests in flight
   ``GRACEFUL_SHUTDOWN_SECONDS`` to finish; at the same time the updates, the chats, the
   judgements, the jobs for rules, the discoveries and the previews stop (some 2 s at most) and
   then the dispatcher of the queue (at most 8 s), and the jobs at the workers are taken up again at
   the next start. The open calls to language models are broken off (some 4 s at most) and made
   again at the next start; so is the answer of a chat. An export in work is broken off and begins
   again at the next start, as does the file of a stable link, and metadata that wait to be computed
   go on waiting;
3. the internal server stops, so ``/health`` and ``/metrics`` answer until the end.

The compose files give this 30 s (``stop_grace_period``) before Docker kills the container; a
plain ``docker stop`` gives 10 s, enough without a drain.
"""

import asyncio
import contextlib
import os
import signal
import socket
import sys
from collections.abc import Iterator
from pathlib import Path

import structlog
import uvicorn
from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from harvester import disk
from harvester.app import create_public_app
from harvester.backup import (
    BackupFailedError,
    NewerDatabaseError,
    UnfinishedRestoreError,
    back_up_before_update,
    remove_leftovers,
    require_known_version,
    require_whole_data,
)
from harvester.chat.service import ChatService
from harvester.db import (
    Database,
    DataDirInUseError,
    create_db_engine,
    hold_data_dir,
    migrate,
    prepare_data_dir,
    utcnow,
)
from harvester.exports.service import ExportService
from harvester.feeds.service import FeedService
from harvester.internal import Readiness, create_internal_app
from harvester.llm import profiles as llm_profiles
from harvester.llm.runner import LlmRunner
from harvester.logging import configure_logging
from harvester.memory import give_back_large_blocks
from harvester.metadata.runner import MetadataRunner
from harvester.previews.runner import PreviewRunner
from harvester.queue.dispatcher import Dispatcher
from harvester.rules.service import RulesService
from harvester.secrets import SecretBox, SecretKeyError
from harvester.selection.service import SelectionService
from harvester.settings import ConfigError, Settings, load_settings
from harvester.sources.discovery import DiscoveryService
from harvester.ui.uploads import receive_on_disk
from harvester.updates.service import UpdateService
from harvester.workers import service as workers

EXIT_DATA_ERROR = 1
EXIT_CONFIG_ERROR = 2
GRACEFUL_SHUTDOWN_SECONDS = 5

_RESERVE_EVERY = 600.0  # seconds
_HANDLED_SIGNALS = (signal.SIGTERM, signal.SIGINT)

_log = structlog.get_logger(__name__)


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signal handling to `_serve`.

    Two servers in one loop would each replace the other's handlers; `_serve` installs one
    handler that stops both. With ``readiness``, the server marks it listening once it has
    started.
    """

    def __init__(self, config: uvicorn.Config, readiness: Readiness | None = None) -> None:
        super().__init__(config)
        self._readiness = readiness

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and self._readiness is not None:
            self._readiness.mark_listening()


def _server(app: FastAPI, host: str, port: int, readiness: Readiness | None = None) -> _Server:
    # `log_config=None` keeps uvicorn from installing its own plain-text handlers;
    # `TraceMiddleware` writes the access line.
    return _Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_config=None,
            access_log=False,
            server_header=False,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
        ),
        readiness,
    )


async def _serve(
    public: _Server,
    internal: _Server,
    readiness: Readiness,
    dispatcher: Dispatcher,
    discoveries: DiscoveryService,
    judgements: SelectionService,
    rules: RulesService,
    chats: ChatService,
    updates: UpdateService,
    previews: PreviewRunner,
    models: LlmRunner,
    *,
    drain_seconds: float,
) -> None:
    """Run both servers, the dispatcher and what needs it until a signal, then shut down in the
    order the module describes."""

    async def stop_work() -> None:
        async def stop_queue() -> None:
            await updates.stop()  # it would begin new work
            await chats.stop_all()  # they would begin judgements
            # These need the dispatcher.
            await asyncio.gather(
                *(judgements.stop(), rules.stop(), discoveries.stop(), previews.stop())
            )
            await dispatcher.stop()

        await asyncio.gather(stop_queue(), models.stop())

    loop = asyncio.get_running_loop()
    asked = asyncio.Event()  # first signal: begin the shutdown
    hurry = asyncio.Event()  # second signal: end the drain early

    def on_signal() -> None:
        if asked.is_set():
            hurry.set()
        asked.set()

    for sig in _HANDLED_SIGNALS:
        loop.add_signal_handler(sig, on_signal)
    dispatcher.start()
    discoveries.start()
    judgements.start()
    rules.start()
    chats.start()
    updates.start()
    previews.start()
    models.start()
    public_task = asyncio.create_task(public.serve())
    internal_task = asyncio.create_task(internal.serve())
    waiting = asyncio.create_task(asked.wait())
    try:
        await asyncio.wait(
            [public_task, internal_task, waiting], return_when=asyncio.FIRST_COMPLETED
        )
        readiness.mark_draining()
        if asked.is_set():
            _log.info("shutdown_requested", drain_seconds=drain_seconds)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(drain_seconds):
                    await hurry.wait()
        public.should_exit = True
        # Side by side: a plain `docker stop` has 10 s for everything.
        stopping = asyncio.create_task(stop_work())
        try:
            await public_task  # raises a failure of the server itself
        finally:
            await stopping
        internal.should_exit = True
        await internal_task
    finally:
        await stop_work()  # does nothing the second time
        waiting.cancel()
        for sig in _HANDLED_SIGNALS:
            loop.remove_signal_handler(sig)


async def _run(settings: Settings, database: Database, secrets: SecretBox) -> None:
    app = create_public_app(settings, database, secrets)
    dispatcher: Dispatcher = app.state.dispatcher
    exports: ExportService = app.state.exports
    feeds: FeedService = app.state.feeds
    metadata: MetadataRunner = app.state.metadata_runner
    readiness = Readiness(lambda: dispatcher.healthy)
    public = _server(app, settings.public_host, settings.public_port, readiness)
    internal = _server(
        create_internal_app(
            database, readiness=readiness, queue=app.state.queue, workers=app.state.workers
        ),
        settings.internal_host,
        settings.internal_port,
    )
    exports.start()
    feeds.start()
    metadata.start()
    reserve = asyncio.create_task(_keep_reserve(settings.data_dir))
    try:
        await _serve(
            public,
            internal,
            readiness,
            dispatcher,
            app.state.discoveries,
            app.state.judgements,
            app.state.rules,
            app.state.chats,
            app.state.updates,
            app.state.preview_runner,
            app.state.llm_runner,
            drain_seconds=settings.shutdown_drain_seconds,
        )
    finally:
        reserve.cancel()
        metadata.stop()  # nothing else runs any more, so these may block
        exports.stop()
        feeds.stop()


async def _keep_reserve(data_dir: Path) -> None:
    """Set it aside again after it was needed, as soon as there is room."""
    while True:
        await asyncio.to_thread(disk.keep_reserve, data_dir)
        await asyncio.sleep(_RESERVE_EVERY)


def main() -> None:
    """Start the service. An invalid configuration is logged and ends the process with
    ``EXIT_CONFIG_ERROR`` (2). ``EXIT_DATA_ERROR`` (1) is for data that cannot be used: the folder
    belongs to another process, a restore of it was interrupted, the disk is full, also
    for the backup before an update, the database is from a newer version or cannot be opened or
    migrated, or the secret key is lost."""
    give_back_large_blocks()
    os.umask(0o077)  # the data are for nobody else on the server
    configure_logging("INFO", "json")  # until the settings are known
    try:
        settings = load_settings()
        configure_logging(settings.log_level, settings.log_format)
        prepare_data_dir(settings.data_dir)
        with hold_data_dir(settings.data_dir):
            disk.make_way(settings.data_dir)
            remove_leftovers(settings.data_dir)
            require_whole_data(settings.data_dir)
            require_known_version(settings.data_dir)
            back_up_before_update(settings.data_dir, utcnow())
            _start(settings)
    except ConfigError as error:
        _log.error("invalid_configuration", message=str(error))
        sys.exit(EXIT_CONFIG_ERROR)
    except DataDirInUseError as error:
        _log.error("data_folder_in_use", message=str(error))
        sys.exit(EXIT_DATA_ERROR)
    except UnfinishedRestoreError as error:
        _log.error("restore_unfinished", message=str(error))
        sys.exit(EXIT_DATA_ERROR)
    except NewerDatabaseError as error:
        _log.error("database_from_newer_version", message=str(error))
        sys.exit(EXIT_DATA_ERROR)
    except BackupFailedError as error:
        _log.error(
            "backup_before_update_failed",
            **{"message": str(error), "needed_bytes": error.needed, "free_bytes": error.free},
        )
        sys.exit(EXIT_DATA_ERROR)
    except (OSError, SQLAlchemyError) as error:
        if not disk.is_why(error, settings.data_dir):
            raise
        _log.error("disk_full", message=f"there is no space left in {settings.data_dir}")
        sys.exit(EXIT_DATA_ERROR)
    except SecretKeyError as error:
        _log.error("secret_key_unusable", message=str(error))
        sys.exit(EXIT_DATA_ERROR)


def _start(settings: Settings) -> None:
    receive_on_disk(settings.data_dir)
    engine = create_db_engine(settings.database_path)
    try:
        try:
            for path in settings.data_dir.glob(f"{settings.database_path.name}*"):
                with contextlib.suppress(OSError):  # of another owner, or just gone
                    path.chmod(0o600)  # older versions let others read it
            migrate(engine)
        except Exception as error:  # corrupt, locked, not writable, disk full
            if disk.is_why(error, settings.data_dir):
                raise
            _log.exception("database_start_failed", path=str(settings.database_path))
            sys.exit(EXIT_DATA_ERROR)
        database = Database(engine)
        in_use = workers.stores_keys(database) or llm_profiles.stores_keys(database)
        secrets = SecretBox.open(settings.data_dir, may_create=not in_use)
        asyncio.run(_run(settings, database, secrets))
    finally:
        engine.dispose()

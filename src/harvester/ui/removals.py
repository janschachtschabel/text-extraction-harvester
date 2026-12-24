"""Removing sources in the background, since a large one takes up to half a minute."""

import contextlib
from concurrent.futures import Future
from threading import Thread
from typing import Final

import structlog

from harvester.sources.errors import SourceError
from harvester.sources.service import SourceService

_WAIT: Final = 1.0  # seconds; a small source is gone by then

_log = structlog.get_logger(__name__)


def begin_removal(sources: SourceService, source_id: int, by: int) -> None:
    """Remove the source, or go on with a removal that was broken off. Returns when that is done or
    after a second; what the service refuses it refuses at once, and that is raised here. The end of
    the process breaks the removal off, and `SourceView.removing_at` stays."""
    result: Future[None] = Future()

    def remove() -> None:
        try:
            sources.remove(source_id, by)
        except SourceError as error:
            result.set_exception(error)
        except Exception as error:
            _log.exception("source_not_removed", source_id=source_id)
            result.set_exception(error)
        else:
            result.set_result(None)

    # A daemon, so that it does not hold up the end of the process.
    Thread(target=remove, name=f"remove-source-{source_id}", daemon=True).start()
    with contextlib.suppress(TimeoutError):
        result.result(_WAIT)

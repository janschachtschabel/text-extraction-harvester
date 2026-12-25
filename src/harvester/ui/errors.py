"""Pages for errors, in the visitor's language and without any detail of the cause."""

from typing import Final

import structlog
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester import disk
from harvester.accounts.errors import BusyError, UserNotFoundError
from harvester.chat.errors import ChatNotFoundError
from harvester.db import is_locked
from harvester.exports.service import ExportNotFoundError
from harvester.feeds.service import FeedNotFoundError
from harvester.llm.errors import JobNotFoundError, ProfileNotFoundError
from harvester.metadata.errors import (
    BuiltinError,
    SetChangedError,
    SetNotFoundError,
    VocabularyChangedError,
    VocabularyNotFoundError,
)
from harvester.proposals.errors import ProposalNotFoundError
from harvester.queue.store import RunNotFoundError
from harvester.records.service import RecordNotFoundError
from harvester.selection.errors import JudgementNotFoundError
from harvester.sources.errors import AdminNeededError, SourceNotFoundError
from harvester.ui.forms import BUSY_RETRY_SECONDS
from harvester.ui.i18n import CATALOGUES
from harvester.ui.session import for_live_part, settings_of, visitor
from harvester.ui.templating import render
from harvester.updates.service import UpdateNotFoundError
from harvester.workers.errors import WorkerNotFoundError

# The statuses with a text of their own: `error.<status>.title` and `error.<status>.text`.
_KNOWN: Final = frozenset({403, 404, 405, 408, 409, 413, 422, 500, 503, 507})

_log = structlog.get_logger(__name__)


def error_page(request: Request, status: int, reason: str | None = None) -> Response:
    """The page for ``status``; ``reason`` is the key of a better text than the usual one."""
    try:
        visitor(request)
    except SQLAlchemyError:
        request.state.visitor = None  # the page needs no user
    known = status if status in _KNOWN else 500
    return render(
        request,
        "error.html",
        status_code=status,
        headers={"retry-after": str(BUSY_RETRY_SECONDS)} if status == 503 else None,
        title=f"error.{known}.title",
        reason=reason or f"error.{known}.text",
    )


def _http_error(request: Request, error: Exception) -> Response:
    assert isinstance(error, HTTPException)  # noqa: S101 - registered for it
    if error.status_code < 400:  # a redirect of a dependency
        return Response(status_code=error.status_code, headers=error.headers)
    reason = error.detail if error.detail in CATALOGUES["en"] else None
    response = error_page(request, error.status_code, reason)
    response.headers.update(error.headers or {})
    return response


def _database_error(request: Request, error: Exception) -> Response:
    """503 while another writer holds the database for too long, 507 without any space left on
    the disk, else 500."""
    if disk.is_full_error(error):
        _log.error("disk_full", exc_info=error)
        # Before the page, which looks for its user.
        has_reserve = disk.give_up_reserve(settings_of(request).data_dir)
        return error_page(request, 507, "error.507.reserve" if has_reserve else None)
    locked = is_locked(error)
    _log.error("database_error", locked=locked, exc_info=error)
    return error_page(request, 503 if locked else 500)


def _busy(request: Request, _error: Exception) -> Response:
    return error_page(request, 503)


def _admin_needed(request: Request, _error: Exception) -> Response:
    return error_page(request, 403, "error.contract_admin")


def _read_only(request: Request, _error: Exception) -> Response:
    return error_page(request, 403, "error.builtin")


def _not_found(request: Request, _error: Exception) -> Response:
    return error_page(request, 404)


def _no_source(request: Request, error: Exception) -> Response:
    """Of a page that is still open somewhere: it goes to the list, where the source is missing."""
    if for_live_part(request):
        return Response(status_code=204, headers={"hx-redirect": "/sources"})
    return _not_found(request, error)


def add_error_pages(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(OperationalError, _database_error)
    app.add_exception_handler(BusyError, _busy)
    app.add_exception_handler(AdminNeededError, _admin_needed)
    app.add_exception_handler(BuiltinError, _read_only)
    # Others have saved again and again at the same time.
    app.add_exception_handler(SetChangedError, _busy)
    app.add_exception_handler(VocabularyChangedError, _busy)
    app.add_exception_handler(SourceNotFoundError, _no_source)
    for error in (
        *(UserNotFoundError, WorkerNotFoundError, RunNotFoundError),
        *(RecordNotFoundError, ExportNotFoundError, ProfileNotFoundError),
        *(SetNotFoundError, VocabularyNotFoundError, JobNotFoundError, FeedNotFoundError),
        *(UpdateNotFoundError, ProposalNotFoundError, JudgementNotFoundError),
        ChatNotFoundError,
    ):
        app.add_exception_handler(error, _not_found)

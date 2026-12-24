"""What was read of a source: the list, a page with its text, and the files to download."""

from dataclasses import dataclass, replace
from typing import Any, Final, get_args
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from harvester.exports.service import ExportFormat, ExportNotFoundError, ExportService, ExportView
from harvester.exports.writers import ExportOptions
from harvester.records.service import (
    RecordFilter,
    RecordNotFoundError,
    RecordService,
    RecordState,
    RecordStatus,
)
from harvester.ui.forms import RowId, SecondId, SentForm, incomplete, whole_number
from harvester.ui.session import CurrentUser, for_live_part, see_other
from harvester.ui.source_page import head_values, source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_MAX_TEXT: Final = 200
_MOST_SHOWN: Final = 200_000  # letters of a text on its page; the files have all of it
FORMATS: Final[tuple[ExportFormat, ...]] = ("csv", "json", "jsonl", "zip")
STATUSES: Final[tuple[RecordStatus, ...]] = get_args(RecordStatus.__value__)
STATES: Final[tuple[RecordState, ...]] = get_args(RecordState.__value__)


def records_of(request: Request) -> RecordService:
    service: RecordService = request.app.state.records
    return service


def exports_of(request: Request) -> ExportService:
    service: ExportService = request.app.state.exports
    return service


@dataclass(frozen=True)
class Query:
    """The filters and the page number in an address."""

    source_id: int
    filter: RecordFilter
    page: int = 1

    def path(self, part: str = "", *, page: int = 1) -> str:
        values: dict[str, Any] = {
            "text": self.filter.text,
            "status": self.filter.status,
            "state": self.filter.state,
            "page": page if page > 1 else None,
        }
        query = urlencode({name: value for name, value in values.items() if value is not None})
        base = f"/sources/{self.source_id}/results{part}"
        return f"{base}?{query}" if query else base


def _query(request: Request, source_id: int) -> Query:
    values = request.query_params
    return Query(
        source_id,
        RecordFilter(
            text=values.get("text", "").strip()[:_MAX_TEXT] or None,
            status=next((one for one in STATUSES if one == values.get("status")), None),
            state=next((one for one in STATES if one == values.get("state")), None),
        ),
        max(whole_number(values.get("page", "")) or 1, 1),
    )


def _record_values(request: Request, query: Query) -> dict[str, Any]:
    records = records_of(request).records(query.source_id, query.filter, query.page)
    card = sources_of(request).card(query.source_id)
    return {
        "records": records,
        "counts": records_of(request).counts(query.source_id),
        "query": replace(query, page=records.page),
        "reading": card.last_run is not None and card.last_run.state == "active",
    }


def _file_values(request: Request, source_id: int) -> dict[str, Any]:
    files: list[ExportView] = exports_of(request).list_exports(source_id)
    return {
        "files": files,
        "pending": any(one.state in ("waiting", "running") for one in files),
        "source_id": source_id,
    }


@router.get("/sources/{source_id}/results")
def results(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    query = _query(request, source_id)
    values = (
        head_values(request, source_id, "results")
        | _record_values(request, query)
        | _file_values(request, source_id)
    )
    values |= {
        "formats": FORMATS,
        "statuses": STATUSES,
        "states": STATES,
        "return_to": values["query"].path(page=values["records"].page),
    }
    return source_page(request, "source_results.html", values)


@router.get("/sources/{source_id}/results/live")
def results_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    query = _query(request, source_id)
    if not for_live_part(request):
        return see_other(query.path(page=query.page))
    return render(request, "_records.html", **_record_values(request, query))


@router.get("/sources/{source_id}/results/{record_id}")
def result(request: Request, _user: CurrentUser, source_id: RowId, record_id: SecondId) -> Response:
    record = records_of(request).get(record_id)
    if record.source_id != source_id:
        raise RecordNotFoundError
    return render(
        request,
        "record.html",
        record=record,
        source=sources_of(request).get(source_id),
        content=record.content[:_MOST_SHOWN],
        cut=len(record.content) > _MOST_SHOWN,
    )


# The files


@router.get("/sources/{source_id}/files")
def files(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part with the files of a source."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/results#files")
    sources_of(request).get(source_id)
    return render(request, "_files.html", **_file_values(request, source_id))


@router.post("/sources/{source_id}/files")
def order_file(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    format_ = next((one for one in FORMATS if one == form["format"]), None)
    if format_ is None:
        values = head_values(request, source_id, "results")
        query = Query(source_id, RecordFilter())
        values |= _record_values(request, query) | _file_values(request, source_id)
        values |= {"formats": FORMATS, "statuses": STATUSES, "states": STATES}
        return source_page(request, "source_results.html", values, incomplete(request))
    options = ExportOptions(
        content=form["content"] == "on",
        separator="," if form["separator"] == "," and format_ == "csv" else ";",
        only="all" if form["only"] == "all" else "selected",
    )
    exports_of(request).begin(source_id, format_, options, user.id)
    return see_other(f"/sources/{source_id}/results#files")


@router.get("/exports/{export_id}/file")
def download(request: Request, _user: CurrentUser, export_id: RowId) -> Response:
    path, name = exports_of(request).file(export_id)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/exports/{export_id}/remove")
def remove_file(request: Request, _user: CurrentUser, export_id: RowId) -> Response:
    service = exports_of(request)
    source_id = next((one.source_id for one in service.list_exports() if one.id == export_id), None)
    if source_id is None:
        raise ExportNotFoundError
    service.remove(export_id)
    return see_other(f"/sources/{source_id}/results#files")

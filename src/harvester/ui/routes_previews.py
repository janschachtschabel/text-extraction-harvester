"""The pictures of the previews, and what a user may do about them."""

from dataclasses import dataclass
from typing import Any, Final

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from harvester.metadata.runner import MetadataRunner
from harvester.previews.paths import SCREENSHOTS
from harvester.previews.runner import PreviewRunner
from harvester.previews.service import PreviewCounts, PreviewService
from harvester.sources.errors import AdminNeededError
from harvester.sources.service import SourceView
from harvester.ui.forms import RowId, SentForm
from harvester.ui.i18n import CATALOGUES, translate, translate_count
from harvester.ui.metadata_words import ask
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other, visitor
from harvester.ui.source_page import able_workers, may_change, sources_of
from harvester.ui.templating import error_text, render

router = APIRouter()

_PUBLIC: Final = "public, max-age=86400"
_PRIVATE: Final = "private, max-age=3600"


def previews_of(request: Request) -> PreviewService:
    service: PreviewService = request.app.state.previews
    return service


def preview_runner_of(request: Request) -> PreviewRunner:
    runner: PreviewRunner = request.app.state.preview_runner
    return runner


@router.get("/previews/{name}.webp")
def picture(request: Request, name: str) -> Response:
    """A screenshot, for everybody unless its source says no. A stranger does not learn then that
    there is one."""
    found = previews_of(request).find(name)
    if found is None:
        raise HTTPException(404)
    if not found.public:
        user = visitor(request)
        if user is None or user.must_change_password:
            raise HTTPException(404)
    try:
        there = found.path.stat()
    except FileNotFoundError:  # it has just been removed
        raise HTTPException(404) from None
    # `SecurityMiddleware` lets this header through and makes the others.
    headers = {
        "cache-control": _PUBLIC if found.public else _PRIVATE,
        "x-robots-tag": "noindex",
    }
    response = FileResponse(found.path, media_type="image/webp", headers=headers, stat_result=there)
    etag = response.headers["etag"]
    known = [
        one.strip().removeprefix("W/")
        for one in request.headers.get("if-none-match", "").split(",")
    ]
    if etag in known or "*" in known:
        return Response(status_code=304, headers=headers | {"etag": etag})
    return response


# The card of a source


@dataclass(frozen=True)
class PreviewCard:
    counts: PreviewCounts
    wanted: bool  # the source has screenshots taken
    missing: int = 0  # screenshots that nobody has ordered
    # Why nothing goes on, or slowly: "disk_full", "worker_trouble", "reading" or `WaitReason`.
    obstacle: str | None = None
    reason: str = ""  # why some have failed, mostly
    may_remove: bool = False

    @property
    def shown(self) -> bool:
        return self.wanted or self.counts.pictures > 0

    @property
    def waiting(self) -> int:
        return self.counts.waiting if self.wanted else 0

    @property
    def failed(self) -> int:
        return self.counts.failed if self.wanted else 0


def preview_values(request: Request, source: SourceView) -> dict[str, Any]:
    service, user = previews_of(request), visitor(request)
    counts, wanted = service.counts(source.id), source.preview in SCREENSHOTS
    obstacle: str | None = None
    if wanted and counts.waiting:
        able, obstacle = able_workers(
            request, browser=True, contract=source.contract, chosen=source.worker_ids
        )
        if service.is_disk_full():
            obstacle = "disk_full"
        elif obstacle is None and preview_runner_of(request).in_trouble([one.id for one in able]):
            obstacle = "worker_trouble"
        elif obstacle is None and service.is_reading():
            obstacle = "reading"
    card = PreviewCard(
        counts,
        wanted,
        # It looks at all records, so not each time that a page asks for the numbers again.
        service.missing(source.id) if wanted and not counts.waiting else 0,
        obstacle,
        _reason(request, counts.error) if counts.error else "",
        user is not None and may_change(source, user),
    )
    return {"source": source, "previews": card}


def _reason(request: Request, code: str) -> str:
    language = language_of(request)
    key = f"preview_error.{'worker' if code.startswith('worker_') else code}"
    known = key in CATALOGUES[language]
    return translate(language, key) if known else error_text(language, code, "what")


@router.get("/sources/{source_id}/previews")
def previews(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part with the numbers."""
    if not for_live_part(request):
        return _back(source_id)
    source = sources_of(request).get(source_id)
    return render(request, "_previews.html", **preview_values(request, source))


@router.post("/sources/{source_id}/previews/renew")
def renew(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """Have the screenshots taken that are missing."""
    if sources_of(request).get(source_id).preview in SCREENSHOTS:  # else the page is an old one
        previews_of(request).renew(source_id)
        preview_runner_of(request).wake()
    return _back(source_id)


@router.post("/sources/{source_id}/previews/remove")
def remove(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Remove the screenshots of a source that has none taken any more."""
    source = sources_of(request).get(source_id)
    if not may_change(source, user):
        raise AdminNeededError
    if source.preview not in SCREENSHOTS:
        if form["sure"] != "yes":
            language, count = language_of(request), previews_of(request).counts(source_id).pictures
            return ask(
                request,
                changed=False,
                question=translate_count(language, "previews.remove_title", count),
                consequence=translate(language, "previews.remove_text"),
                yes=translate(language, "previews.remove"),
                action=f"/sources/{source_id}/previews/remove",
                return_to=f"/sources/{source_id}/results#previews",
            )
        previews_of(request).remove(source_id)
        preview_runner_of(request).sweep_soon()
        metadata: MetadataRunner = request.app.state.metadata_runner
        metadata.wake()
    return _back(source_id)


def _back(source_id: int) -> Response:
    return see_other(f"/sources/{source_id}/results#previews")

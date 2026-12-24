"""The stable links of a source, and what other programs get at their addresses."""

from email.utils import format_datetime, parsedate_to_datetime
from typing import Final

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, Response, StreamingResponse

from harvester.accounts.errors import TooManyAttemptsError
from harvester.feeds.service import (
    MAX_FEEDS,
    FeedFormat,
    FeedNotFoundError,
    FeedNotReadyError,
    Served,
    TooManyFeedsError,
    changes,
    read_since,
)
from harvester.sources.errors import AdminNeededError
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm, incomplete, missing
from harvester.ui.i18n import translate
from harvester.ui.metadata_words import ask
from harvester.ui.routes_results import feeds_of, options_of
from harvester.ui.session import CurrentUser, base_url, language_of, see_other
from harvester.ui.source_page import head_values, may_change, source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_FORMATS: Final[tuple[FeedFormat, ...]] = ("json", "jsonl", "csv")
_LONGEST_NAME: Final = 100
_MEDIA: Final[dict[FeedFormat, str]] = {
    "json": "application/json",
    "jsonl": "application/x-ndjson",
    "csv": "text/csv",
}


# The page


def _feeds_page(
    request: Request, user: CurrentUser, source_id: int, form: Form, problem: Problem | None = None
) -> Response:
    values = head_values(request, source_id, "results")
    values |= {
        "feeds": feeds_of(request).list(source_id),
        "most": MAX_FEEDS,
        "may_change": may_change(values["source"], user),
        "formats": [
            (one, translate(language_of(request), f"feed_format.{one}")) for one in _FORMATS
        ],
        "form": form,
    }
    return source_page(request, "source_feeds.html", values, problem)


@router.get("/sources/{source_id}/feeds")
def feeds(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    return _feeds_page(request, user, source_id, Form())


@router.post("/sources/{source_id}/feeds")
def create(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Make a link. The answer is the only page that ever shows its address, so this is no redirect
    and nothing for the history of the browser."""
    language = language_of(request)
    format_ = next((one for one in _FORMATS if one == form["format"]), None)
    problem = missing(request, form, "name")
    if len(form["name"]) > _LONGEST_NAME:
        text = translate(language, "feeds.name_long", most=_LONGEST_NAME)
        problem = Problem(422, text, "name")
    if problem is not None or format_ is None:
        return _feeds_page(request, user, source_id, form, problem or incomplete(request))
    options = options_of(request, form, format_)
    try:
        view, token = feeds_of(request).create(source_id, form["name"], format_, options, user.id)
    except TooManyFeedsError:
        problem = Problem(409, translate(language, "feeds.full", count=MAX_FEEDS))
        return _feeds_page(request, user, source_id, form, problem)
    address = f"{base_url(request)}/feeds/{token}"
    return render(
        request,
        "feed_created.html",
        name=view.name,
        address=address,
        is_encrypted=address.startswith("https:"),
        source_id=source_id,
    )


@router.post("/sources/{source_id}/feeds/{feed_id}/revoke")
def revoke(
    request: Request, user: CurrentUser, source_id: RowId, feed_id: SecondId, form: SentForm
) -> Response:
    if not may_change(sources_of(request).get(source_id), user):
        raise AdminNeededError
    if form["sure"] != "yes":
        language = language_of(request)
        known = feeds_of(request).list(source_id)
        name = next((one.name for one in known if one.id == feed_id), None)
        if name is None:
            raise FeedNotFoundError
        return ask(
            request,
            changed=False,
            question=translate(language, "feeds.revoke_title", name=name),
            consequence=translate(language, "feeds.revoke_text"),
            yes=translate(language, "feeds.revoke"),
            action=f"/sources/{source_id}/feeds/{feed_id}/revoke",
            return_to=f"/sources/{source_id}/feeds",
        )
    feeds_of(request).revoke(source_id, feed_id, user.id)
    return see_other(f"/sources/{source_id}/feeds")


# The address


def _refuse(status: int, text: str, retry_after: int | None = None) -> Response:
    headers = {"x-robots-tag": "noindex"}
    if retry_after is not None:
        headers["retry-after"] = str(retry_after)
    return PlainTextResponse(f"{text}\n", status, headers)


@router.get("/feeds/{token}")
def feed(request: Request, token: str) -> Response:
    """The data, for everybody who knows the address. Neither a session nor a language counts, so
    the answers to mistakes are one line for the programmer."""
    try:
        served = feeds_of(request).open(token)
    except FeedNotFoundError:
        return _refuse(404, "There is no such link, or it was switched off.")
    except TooManyAttemptsError as error:
        return _refuse(429, "Too many requests for this link.", error.retry_after)
    except FeedNotReadyError as error:
        return _refuse(503, "The file is being prepared.", error.retry_after)
    text = request.query_params.get("since")
    since = None if text is None else read_since(text)
    if text is not None and since is None:
        return _refuse(400, "since: write a day or a moment, 2026-12-01 or 2026-12-01T10:30:00Z.")
    # `SecurityMiddleware` lets this header through and makes the others.
    headers = {
        "cache-control": "private, no-cache",  # it may be kept, but ask each time
        "etag": f'"{served.etag}{f"-{since.timestamp():.6f}" if since else ""}"',
        "last-modified": format_datetime(served.as_of, usegmt=True),
        "x-robots-tag": "noindex",
    }
    if _is_known(request, headers["etag"], served):
        return Response(status_code=304, headers=headers)
    media_type = _MEDIA[served.format]
    if since is not None:
        headers["content-disposition"] = f'attachment; filename="{served.file_name}"'
        return StreamingResponse(changes(served, since), headers=headers, media_type=media_type)
    return FileResponse(
        served.path, headers=headers, media_type=media_type, filename=served.file_name
    )


def _is_known(request: Request, etag: str, served: Served) -> bool:
    """Whether the program has this file already. An ``If-None-Match`` decides alone."""
    known = request.headers.get("if-none-match")
    if known is not None:
        tags = [one.strip().removeprefix("W/") for one in known.split(",")]
        return etag in tags or "*" in tags
    try:
        moment = parsedate_to_datetime(request.headers.get("if-modified-since", ""))
        return moment >= served.as_of.replace(microsecond=0)
    except (ValueError, TypeError):  # none, no date, or one without a time zone
        return False

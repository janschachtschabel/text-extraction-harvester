"""Orders: what is read once. Their list, the page for a new one, and the way to a source, which is
kept up to date, and back."""

import hashlib
import secrets
from typing import cast

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.sources.errors import (
    AdminNeededError,
    FileError,
    SourceBusyError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.files import found_pages
from harvester.sources.service import SourceView
from harvester.ui.forms import Form, Problem, RowId, SentForm, SentUpload, Upload
from harvester.ui.i18n import translate
from harvester.ui.routes_sources import (
    file_problem,
    list_live,
    list_page,
    list_problem,
    make_order,
    name_of_list,
    settings_page,
    table_of,
    uploads_of,
    way_to_order,
)
from harvester.ui.sent_forms import SentForms
from harvester.ui.session import CurrentUser, language_of, see_other
from harvester.ui.source_page import head_values, may_change, source_page, sources_of
from harvester.ui.templating import render
from harvester.ui.update_words import schedule_of, schedule_problem, schedule_values, set_schedule
from harvester.ui.uploads import OrderWish
from harvester.updates.schedule import Schedule, ScheduleInputError

router = APIRouter()


@router.get("/orders")
def orders(request: Request, _user: CurrentUser) -> Response:
    return list_page(request, "once")


@router.get("/orders/live")
def orders_live(request: Request, _user: CurrentUser) -> Response:
    return list_live(request, "once")


# A new one


def _new_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    mark = secrets.token_urlsafe(16)
    return render(request, "order_new.html", form=form, problem=problem, mark=mark)


@router.get("/orders/new")
def new_order(request: Request, _user: CurrentUser) -> Response:
    return _new_page(request, Form(format="markdown", metadata="no"))


@router.post("/orders")
def add_order(request: Request, user: CurrentUser, upload: SentUpload) -> Response:
    """Read the list at once. Only when nobody can tell where the addresses stand it waits for that
    answer."""
    if problem := list_problem(request, upload):
        return _new_page(request, upload.form, problem)
    try:
        with uploads_of(request).reading:
            return _take(request, user, upload)
    except FileError as error:
        return _new_page(request, upload.form, file_problem(request, upload, error))
    except SourceInputError:  # the name of the file is none for a source
        text = translate(language_of(request), "source_input.name_invalid")
        return _new_page(request, upload.form, Problem(422, text, "file"))


def _take(request: Request, user: UserView, upload: Upload) -> Response:
    form, table = upload.form, table_of(upload)
    name, url_column = name_of_list(request, upload), table.url_column
    wish = OrderWish(
        "text" if form["format"] == "text" else "markdown", with_metadata=form["metadata"] == "yes"
    )
    if url_column is None and len(table.columns) > 1:
        token = uploads_of(request).keep(user.id, name, None, table, wish)
        return see_other(f"/sources/upload/{token}")
    # Every other column comes along, so that it stands in the finished file, too.
    others = [one for one in range(len(table.columns)) if one != (url_column or 0)]
    pages, without = found_pages(table, url_column or 0, table.title_column, others)
    if not pages:
        text = translate(language_of(request), "order_new.no_address")
        return _new_page(request, form, Problem(422, text, "file" if upload.name else "text"))
    way = ""

    def make() -> int:
        nonlocal way
        source_id, added = make_order(request, user, name, pages, wish)
        way = way_to_order(source_id, wish, added, without)
        return source_id

    def is_there(source_id: int) -> bool:
        try:
            return sources_of(request).get(source_id).removing_at is None
        except SourceNotFoundError:
            return False

    sent = cast(SentForms, request.app.state.sent_forms)
    # Another file under the same mark is another wish.
    content = hashlib.sha256(upload.content).hexdigest()
    source_id = sent.once(user.id, Form(form, file=content), make, is_there)
    return see_other(way or f"/sources/{source_id}/results")


# From an order to a source, and back


def _keep_page(
    request: Request, source: SourceView, form: Form, problem: Problem | None = None
) -> Response:
    values = head_values(request, source.id, "settings")
    values |= schedule_values(request, source, form) | {"schedule": form}
    return source_page(request, "source_keep.html", values, problem)


def _changeable(request: Request, user: UserView, source_id: int) -> SourceView:
    source = sources_of(request).get(source_id)
    if not may_change(source, user):
        raise AdminNeededError
    return source


@router.get("/sources/{source_id}/keep")
def ask_how_often(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    source = _changeable(request, user, source_id)
    if not source.is_order:
        return see_other(f"/sources/{source_id}/settings#schedule")
    form = Form(every="weekly", at="06:00", weekday="0", monthday="1", month="1")
    return _keep_page(request, source, form)


@router.post("/sources/{source_id}/keep")
def keep(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    source, language = _changeable(request, user, source_id), language_of(request)
    try:
        set_schedule(request, user, source_id, schedule_of(form), "keep")
    except ScheduleInputError as error:
        return _keep_page(request, source, form, schedule_problem(language, form, error))
    except SourceBusyError:
        text = translate(language, "problem.source_in_use")
        return _keep_page(request, source, form, Problem(409, text))
    return see_other(f"/sources/{source_id}/results?note=kept")


@router.post("/sources/{source_id}/once")
def read_once(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    source, language = _changeable(request, user, source_id), language_of(request)
    if form["sure"] != "yes":
        return render(
            request,
            "confirm.html",
            question=translate(language, "order.make_title", name=source.name),
            consequence=translate(language, "order.make_text"),
            yes=translate(language, "order.make_yes"),
            action=f"/sources/{source_id}/once",
            return_to=f"/sources/{source_id}/settings",
        )
    try:
        set_schedule(request, user, source_id, Schedule(), "once")
    except SourceBusyError:
        text = translate(language, "problem.source_in_use")
        return settings_page(request, source_id, problem=Problem(409, text))
    return see_other(f"/sources/{source_id}/results?note=once")

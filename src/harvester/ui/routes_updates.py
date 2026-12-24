"""Updates of a source: the button, one update with its steps, and the schedule."""

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.sources.errors import AdminNeededError, SourceBusyError
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm
from harvester.ui.i18n import translate
from harvester.ui.lists import place_of
from harvester.ui.routes_selection import pages_page
from harvester.ui.routes_sources import settings_page
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import (
    head_values,
    may_change,
    source_page,
    sources_of,
    updates_of,
)
from harvester.ui.templating import render
from harvester.ui.update_words import (
    schedule_of,
    schedule_problem,
    schedule_values,
    update_card,
    update_values,
)
from harvester.updates.schedule import ScheduleInputError
from harvester.updates.service import OPEN, UpdateOpenError, UpdateView

router = APIRouter()


def _update(request: Request, source_id: int, update_id: int) -> UpdateView:
    view = updates_of(request).get(update_id)
    if view.source_id != source_id:
        raise HTTPException(404)
    return view


def _back(source_id: int, form: Form) -> Response:
    """The tab where the button was."""
    runs = f"/sources/{source_id}/runs"
    return see_other(runs if form["next"] == runs else f"/sources/{source_id}")


@router.post("/sources/{source_id}/update")
def begin_update(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    try:
        updates_of(request).begin(source_id, user.id, read_all=form["read_all"] == "on")
    except UpdateOpenError:  # the second one of two clicks, or the schedule was quicker
        pass
    except SourceBusyError:
        text = translate(language_of(request), "problem.source_in_use")
        return pages_page(request, source_id, Problem(409, text))
    return _back(source_id, form)


@router.post("/sources/{source_id}/update/{update_id}/cancel")
def cancel_update(
    request: Request, _user: CurrentUser, source_id: RowId, update_id: SecondId, form: SentForm
) -> Response:
    updates_of(request).cancel(_update(request, source_id, update_id).id)
    return _back(source_id, form)


@router.get("/sources/{source_id}/runs/updates")
def updates_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part of the tab with the runs."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/runs")
    source = sources_of(request).get(source_id)
    values = update_values(request, source, place_of(request, request.query_params))
    return render(request, "_updates.html", source=source, **values)


@router.get("/sources/{source_id}/updates/{update_id}")
def source_update(
    request: Request, _user: CurrentUser, source_id: RowId, update_id: SecondId
) -> Response:
    """One that is over. An open one is on the tab, which is live."""
    view = _update(request, source_id, update_id)
    if view.state in OPEN:
        return see_other(f"/sources/{source_id}/runs")
    values = head_values(request, source_id, "runs")
    values["one"] = update_card(request, values["source"], view)
    return source_page(request, "source_update.html", values)


@router.get("/sources/{source_id}/schedule")
def schedule_part(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """What the schedule in the address would mean. Only htmx asks for it."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/settings#schedule")
    source = sources_of(request).get(source_id)
    values = schedule_values(request, source, Form(request.query_params))
    return render(request, "_schedule_next.html", **values)


@router.post("/sources/{source_id}/schedule")
def change_schedule(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    if not may_change(sources_of(request).get(source_id), user):
        raise AdminNeededError
    language = language_of(request)
    try:
        wanted = schedule_of(form)
        updates_of(request).set_schedule(source_id, wanted.every, wanted.at, wanted.day, user.id)
    except ScheduleInputError as error:
        problem = schedule_problem(language, form, error)
        return settings_page(request, source_id, problem=problem, schedule=form)
    except SourceBusyError:
        text = translate(language, "problem.source_in_use")
        return settings_page(request, source_id, problem=Problem(409, text), schedule=form)
    return see_other(f"/sources/{source_id}/settings?saved=schedule#schedule")

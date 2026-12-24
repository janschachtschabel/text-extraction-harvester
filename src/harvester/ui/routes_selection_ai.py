"""The language model suggests a selection: it is asked on the page of a source, and what comes of
it is a proposal, see `routes_proposals`."""

import contextlib

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.selection.errors import JudgementOpenError
from harvester.sources.errors import SourceBusyError
from harvester.ui.change_cards import chats_of
from harvester.ui.forms import Problem, RowId, SentForm, whole_number
from harvester.ui.i18n import translate
from harvester.ui.judgements import usual_wish
from harvester.ui.proposal_cards import judgements_of
from harvester.ui.routes_selection import pages_page
from harvester.ui.security import is_local_path
from harvester.ui.session import CurrentUser, language_of, see_other
from harvester.ui.source_page import sources_of

router = APIRouter()


@router.post("/sources/{source_id}/suggest")
def suggest(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Have the pages judged, or with ``among`` "selected" those that are ticked. ``goes_on``: the
    judgement that has left something out, and ``chat_id`` the chat that it belongs to."""
    language, source = language_of(request), sources_of(request).get(source_id)
    is_misfits = form["among"] == "selected"
    wish = form["misfit" if is_misfits else "wish"].strip()
    if not is_misfits:
        usual = usual_wish(language, source)
        if source.search is not None and not source.wish and wish == usual:
            wish = ""  # the terms of the order, which are no wish of their own
        elif source.search is None:
            wish = wish or usual
    chat_id = whole_number(form["chat_id"])
    if chat_id is not None:
        chats_of(request).get(chat_id, user.id)  # else 404
    try:
        judgements_of(request).begin(
            source_id,
            user.id,
            wish,
            among="selected" if is_misfits else "all",
            chat_id=chat_id,
            goes_on=whole_number(form["goes_on"]),
        )
    except JudgementOpenError:
        pass  # two clicks, or somebody else was quicker: the page shows it at work
    except SourceBusyError:
        text = translate(language, "problem.source_in_use")
        return pages_page(request, source_id, Problem(409, text))
    if chat_id is not None:
        path = form["next"] if is_local_path(form["next"]) else f"/chats/{chat_id}"
        return see_other(f"{path}#chat-end")
    return see_other(f"/sources/{source_id}#suggestion")


@router.post("/sources/{source_id}/suggest/cancel")
def cancel_suggestion(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    sources_of(request).get(source_id)
    latest = judgements_of(request).latest(source_id)
    if latest is not None and latest.chat_id is None:
        judgements_of(request).cancel(latest.id)
    return see_other(f"/sources/{source_id}#suggestion")


@router.post("/sources/{source_id}/check-fit")
def check_fit(request: Request, _user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Whether the model also says of each page that is read if it fits."""
    with contextlib.suppress(SourceBusyError):  # it is being removed
        sources_of(request).check_fit(source_id, form["on"] == "on")
    return see_other(f"/sources/{source_id}#suggestion")

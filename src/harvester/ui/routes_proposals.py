"""The cards of the proposals: correct them, confirm or decline them, bring them up to date.

Every button works as a plain form that leads back to the page with the card (``next``). Asked by
htmx the answer is the card alone; after a decision it brings the event ``selection-changed``, so
that a page which shows the tree beside the chat can load it again. A card of a chat always leads
back to this chat, where it says itself why something was refused.
"""

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

import structlog
from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.proposals.errors import (
    ProposalNotFoundError,
    ProposalOverError,
    UserInactiveError,
)
from harvester.proposals.kinds import TAKES, Line, LineChoice, Selection, SinglePage
from harvester.proposals.service import ProposalView
from harvester.sources.errors import SourceBusyError
from harvester.sources.service import PageView
from harvester.ui.errors import error_page
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm, whole_number
from harvester.ui.lists import keep_rows, other_rows, pager_of, place_of, sheet_of
from harvester.ui.proposal_cards import Tick, card_of, line_name, lines_path, proposals_of
from harvester.ui.proposal_words import origin_text, problem_text, state_text, title_of
from harvester.ui.routes_selection import pages_page
from harvester.ui.security import is_local_path
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import sources_of
from harvester.ui.templating import render

router = APIRouter()

_ROWS: Final = 50  # single pages, for a reader who has not chosen
_CHOICES: Final[dict[str, LineChoice]] = {one: one for one in TAKES}

_log = structlog.get_logger(__name__)


def _next_of(form: Form) -> str:
    return form["next"] if is_local_path(form["next"]) else ""


def _back(view: ProposalView, form: Form, **query: Any) -> Response:
    """To the page with the card."""
    if view.chat_id is not None:
        path = _next_of(form) or f"/chats/{view.chat_id}"
        return see_other(f"{path}#proposal-{view.id}")
    if path := _next_of(form):
        return see_other(path)
    if view.source_id is None:
        return see_other("/")
    text = "&".join(f"{name}={value}" for name, value in query.items())
    return see_other(f"/sources/{view.source_id}{'?' if text else ''}{text}#suggestion")


def _card(request: Request, view: ProposalView, form: Form, *, changed: bool = False) -> Response:
    headers = {"hx-trigger": "selection-changed"} if changed else None
    card = card_of(request, view, _next_of(form), in_chat=view.chat_id is not None)
    return render(request, "_proposal.html", card=card, headers=headers)


def _refused(request: Request, view: ProposalView, form: Form, status: int, text: str) -> Response:
    """The page with the reason above; the card says it by itself."""
    if for_live_part(request):
        return _card(request, view, form)
    if view.chat_id is not None:
        return _back(view, form)
    if view.source_id is None:
        return error_page(request, status, "proposal_problem.source_gone")
    return pages_page(request, view.source_id, Problem(status, text))


def _decide(
    request: Request,
    user: UserView,
    proposal_id: int,
    form: Form,
    action: Callable[[], object],
) -> Response | None:
    """None: it went well. `ProposalNotFoundError` becomes a 404."""
    service, language = proposals_of(request), language_of(request)
    try:
        action()
    except ProposalNotFoundError:
        raise
    except UserInactiveError as error:
        raise HTTPException(403) from error
    except ProposalOverError as error:
        problem = error.problem
        text = state_text(language, error.state)
        if problem is not None:
            text = problem_text(language, problem)
        view = service.get(proposal_id, user.id)
        return _refused(request, view, form, 409, text)
    except Exception:
        # What a service refuses is noted with the proposal, which stays open.
        view = service.get(proposal_id, user.id)
        if view.state != "open" or view.problem is None:
            raise
        if view.problem == "internal_error":
            _log.exception("proposal_failed", proposal_id=proposal_id)
        status = {"admin_needed": 403, "internal_error": 500}.get(view.problem, 409)
        return _refused(request, view, form, status, problem_text(language, view.problem))
    return None


@router.post("/proposals/{proposal_id}/confirm")
def confirm(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    service = proposals_of(request)
    if answer := _decide(
        request, user, proposal_id, form, lambda: service.confirm(proposal_id, user.id)
    ):
        return answer
    view = service.get(proposal_id, user.id)
    if form["asks_fit"] and view.source_id is not None:
        source, on = sources_of(request).get(view.source_id), form["check_fit"] == "on"
        # Without the model of the source nobody could choose it, so an empty box says nothing.
        if on or source.llm_enabled or source.check_fit is not None:
            with contextlib.suppress(SourceBusyError):  # it is being removed
                sources_of(request).check_fit(view.source_id, on)
    if for_live_part(request):
        return _card(request, view, form, changed=True)
    return _back(view, form, decided=proposal_id)


@router.post("/proposals/{proposal_id}/decline")
def decline(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    service = proposals_of(request)
    if answer := _decide(
        request, user, proposal_id, form, lambda: service.decline(proposal_id, user.id)
    ):
        return answer
    view = service.get(proposal_id, user.id)
    return _card(request, view, form) if for_live_part(request) else _back(view, form)


@router.post("/proposals/{proposal_id}/refresh")
def refresh(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    """The same verdicts for the pages that are there now, without asking the model."""
    service = proposals_of(request)
    try:
        answer = _decide(
            request, user, proposal_id, form, lambda: service.refresh(proposal_id, user.id)
        )
    except SourceBusyError:  # somebody corrects it at the same time
        answer = None
    if answer is not None:
        return answer
    view = service.get(proposal_id, user.id)
    return _card(request, view, form) if for_live_part(request) else _back(view, form)


@router.post("/proposals/{proposal_id}/choose")
def choose(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    """Correct a line (``choice``: its number and what to do) or one of its pages (``page``: the
    id, and ``line`` where it is shown). It is stored at once."""
    service = proposals_of(request)
    line = whole_number(form["line"])
    name = "page" if form["page"] else "choice"
    number, _, word = form[name].partition(" ")
    wanted, choice = whole_number(number), _CHOICES.get(word)
    if wanted is None or choice is None:
        raise HTTPException(404)

    def action() -> None:
        if name == "page":
            service.choose_page(proposal_id, wanted, TAKES[choice], user.id)
        else:
            service.choose(proposal_id, wanted, choice, user.id)

    if answer := _decide(request, user, proposal_id, form, action):
        return answer
    view = service.get(proposal_id, user.id)
    if line is not None:
        if for_live_part(request):
            values = _pages_values(request, view, line, form)
            return render(request, "_proposal_pages.html", **values)
        page = whole_number(form["at"]) or 1
        return see_other(f"{lines_path(view.id, line, page, _next_of(form))}#pages")
    if for_live_part(request):
        return _card(request, view, form)
    return _back(view, form)


# The single pages of a line


@dataclass(frozen=True)
class SingleRow:
    page: PageView
    tick: Tick
    next: LineChoice
    reason: str


def _single_row(line: Line, single: SinglePage, page: PageView) -> SingleRow:
    take = single.take
    if take is None and line.is_rule:
        take = TAKES[line.choice]
    tick: Tick = "mixed" if take is None else "true" if take else "false"
    return SingleRow(page, tick, "leave" if take else "take", single.reason)


def _pages_values(request: Request, view: ProposalView, number: int, form: Form) -> dict[str, Any]:
    payload, language = view.payload, language_of(request)
    if not isinstance(payload, Selection) or view.source_id is None:
        raise ProposalNotFoundError
    line = next((one for one in payload.lines if one.number == number), None)
    if line is None or not line.singles:
        raise ProposalNotFoundError
    asked = {"page": form["at"], "rows": form["rows"]}
    place = place_of(request, asked, _ROWS)
    back = _next_of(form)
    sheet = sheet_of(line.singles, place)
    known = sources_of(request).pages_by_id(view.source_id, [one.page_id for one in sheet.items])
    return {
        "proposal": view,
        "line": line,
        "name": line_name(language, line),
        "rows": [
            _single_row(line, one, known[one.page_id])
            for one in sheet.items
            if one.page_id in known  # else it has gone in the meantime
        ],
        "sheet": sheet,
        "place": place,
        "pager": pager_of(
            sheet,
            place.rows,
            lambda page: lines_path(view.id, number, page, back),
            card="pages",
        ),
        "title_of": title_of,
        "origin_of": lambda page: origin_text(language, page.origin),
        "is_misfits": payload.among == "selected",
        "return_to": f"{back or f'/sources/{view.source_id}'}#proposal-{view.id}",
        "next": back,
    }


@router.get("/proposals/{proposal_id}/lines/{line}")
def line_pages(request: Request, user: CurrentUser, proposal_id: RowId, line: SecondId) -> Response:
    """The pages that the model has judged one by one, each with its reason."""
    query = request.query_params
    asked = Form(at=query.get("page", ""), rows=query.get("rows", ""), next=query.get("next", ""))
    view = proposals_of(request).get(proposal_id, user.id)
    if view.state != "open":
        return _back(view, asked)
    values = _pages_values(request, view, line, asked)
    address = lines_path(proposal_id, line, values["sheet"].page, values["next"])
    if elsewhere := other_rows(request, values["place"], address, _ROWS):
        return elsewhere
    return keep_rows(
        request, render(request, "proposal_pages.html", **values), values["place"], _ROWS
    )

"""The cards of the proposals: correct them, confirm or decline them, bring them up to date.

Every button works as a plain form that leads back to the page with the card (``next``). Asked by
htmx the answer is the card alone, with an event for what stands beside it. ``selection-changed``:
what was confirmed has changed the source or something else. ``proposal-changed``: the card itself
is another one, and the tree of the same proposal follows its short card, and the other way round.
A card of a chat always leads back to this chat, where it says itself why something was refused.
"""

import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Final, cast, get_args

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
from harvester.proposals.service import ProposalService, ProposalView
from harvester.sources.errors import SourceBusyError, SourceInputError
from harvester.sources.extent import Extent
from harvester.sources.search import MAX_TERMS
from harvester.sources.service import PageView
from harvester.ui.errors import error_page
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm, whole_number
from harvester.ui.i18n import translate
from harvester.ui.lists import keep_rows, other_rows, pager_of, place_of, sheet_of
from harvester.ui.proposal_cards import card_id, card_of, proposals_of
from harvester.ui.proposal_tree import has_choice, line_name, lines_below, lines_path
from harvester.ui.proposal_words import origin_text, problem_text, state_text, title_of
from harvester.ui.routes_results import options_of
from harvester.ui.routes_selection import pages_page
from harvester.ui.security import is_local_path
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import sources_of
from harvester.ui.templating import render
from harvester.ui.tree_rows import Tick

router = APIRouter()

_ROWS: Final = 50  # single pages, for a reader who has not chosen
_CONFIRMED: Final = "selection-changed"
_CORRECTED: Final = "proposal-changed"
_CHOICES: Final[dict[str, LineChoice]] = {one: one for one in TAKES}

# With all that a file from the chat can have in it; a table has what a person reads.
_WHOLE_FILE: Final = Form({"content": "on", "origins": "on", "uris": "on"})

_log = structlog.get_logger(__name__)


def _next_of(form: Form) -> str:
    return form["next"] if is_local_path(form["next"]) else ""


def _back(view: ProposalView, form: Form, **query: Any) -> Response:
    """To the page with the card."""
    if view.chat_id is not None:
        path = _next_of(form) or f"/chats/{view.chat_id}"
        return see_other(f"{path}#{card_id(view, in_chat=form['shown'] != 'page')}")
    if path := _next_of(form):
        return see_other(path)
    if view.source_id is None:
        return see_other("/")
    text = "&".join(f"{name}={value}" for name, value in query.items())
    return see_other(f"/sources/{view.source_id}{'?' if text else ''}{text}#suggestion")


def _card(
    request: Request,
    view: ProposalView,
    form: Form,
    *,
    event: str = "",
    is_live: bool = False,
) -> Response:
    headers = {"hx-trigger": event} if event else None
    card = card_of(
        request,
        view,
        _next_of(form),
        in_chat=view.chat_id is not None and form["shown"] != "page",
        compact=form["shown"] == "compact",
        is_live=is_live,
    )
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
    mistakes: tuple[type[Exception], ...] = (),
) -> Response | None:
    """None: it went well. `ProposalNotFoundError` becomes a 404. ``mistakes`` are those in the
    words of this form: they are raised, whatever has gone wrong with the card before."""
    service, language = proposals_of(request), language_of(request)
    try:
        action()
    except ProposalNotFoundError:
        raise
    except mistakes:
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


@router.get("/proposals/{proposal_id}")
def show(request: Request, user: CurrentUser, proposal_id: RowId) -> Response:
    """The card as it is now, such as one that makes a file."""
    view, query = proposals_of(request).get(proposal_id, user.id), Form(request.query_params)
    return _card(request, view, query) if for_live_part(request) else _back(view, query)


@router.post("/proposals/{proposal_id}/confirm")
def confirm(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    service = proposals_of(request)
    options = partial(options_of, request, _WHOLE_FILE, for_people=True)
    if answer := _decide(
        *(request, user, proposal_id, form),
        lambda: service.confirm(proposal_id, user.id, options),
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
        return _card(request, view, form, event=_CONFIRMED)
    return _back(view, form, decided=proposal_id)


@router.post("/proposals/{proposal_id}/decline")
def decline(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    service = proposals_of(request)
    if answer := _decide(
        request, user, proposal_id, form, lambda: service.decline(proposal_id, user.id)
    ):
        return answer
    view = service.get(proposal_id, user.id)
    if for_live_part(request):
        return _card(request, view, form, event=_CORRECTED)
    return _back(view, form)


@router.post("/proposals/{proposal_id}/extent")
def set_extent(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    """How much of its website a new source is about."""
    service, language = proposals_of(request), language_of(request)
    extent = form["extent"]
    if extent not in get_args(Extent.__value__):
        raise HTTPException(404)

    def action() -> None:
        service.set_extent(
            *(proposal_id, cast(Extent, extent), user.id),
            words=form["words"],
            address=form["address"],
        )

    try:
        answer = _decide(request, user, proposal_id, form, action, (SourceInputError,))
    except SourceInputError as error:
        view = service.get(proposal_id, user.id)
        if not for_live_part(request):  # the browser has not let an empty field pass
            return _back(view, form)
        card = card_of(request, view, _next_of(form), in_chat=view.chat_id is not None)
        text = translate(language, f"source_input.{error.problem}", most_terms=MAX_TERMS)
        return render(request, "_proposal.html", card=replace(card, text=text))
    if answer is not None:
        return answer
    view = service.get(proposal_id, user.id)
    if for_live_part(request):
        return _card(request, view, form, event=_CORRECTED)
    return _back(view, form)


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
    if for_live_part(request):
        return _card(request, view, form, event=_CORRECTED)
    return _back(view, form)


def _choice_of(word: str) -> LineChoice:
    if word not in _CHOICES:
        raise HTTPException(404)
    return _CHOICES[word]


def _correction(
    service: ProposalService, proposal_id: int, lines: Sequence[Line], form: Form, by: int
) -> Callable[[], None]:
    """What the pressed button means. 404 if it makes no sense."""
    every = [one.number for one in lines if has_choice(one)]
    if form["page"] or form["choice"]:
        text, _, word = form["page" if form["page"] else "choice"].partition(" ")
        choice = _choice_of(word)
        if (number := whole_number(text)) is None:
            raise HTTPException(404)
        if form["page"]:
            return lambda: service.choose_page(proposal_id, number, TAKES[choice], by)
        return lambda: service.choose(proposal_id, number, choice, by)
    if form["branch"]:
        word, _, place = form["branch"].partition(" ")
        node, _, origin = place.partition(" ")
        choice, some = _choice_of(word), lines_below(lines, node, origin)
        return lambda: service.choose_all(proposal_id, some, choice, by)
    if form["only"]:
        node, _, origin = form["only"].partition(" ")
        line = whole_number(node)
        some = lines_below(lines, node, origin) if line is None else [line]
        if not set(some) <= set(every):
            raise HTTPException(404)
        others = [one for one in every if one not in some]
        return lambda: service.choose_all(proposal_id, some, "take", by, leave=others)
    choice = _choice_of(form["tree"])
    return lambda: service.choose_all(proposal_id, every, choice, by)


@router.post("/proposals/{proposal_id}/choose")
def choose(request: Request, user: CurrentUser, proposal_id: RowId, form: SentForm) -> Response:
    """Correct a line (``choice``: its number and what to do), one of its pages (``page``: the id,
    and ``line`` where it is shown), what lies below a row of the tree (``branch``: what to do, the
    node and the origin) or all (``tree``). ``only``: take a line or a row and leave the others. It
    is stored at once."""
    service = proposals_of(request)
    line = whole_number(form["line"])
    view = service.get(proposal_id, user.id)
    if not isinstance(view.payload, Selection):
        raise HTTPException(404)
    action = _correction(service, view.id, view.payload.lines, form, user.id)
    if answer := _decide(request, user, proposal_id, form, action):
        return answer
    view = service.get(proposal_id, user.id)
    if line is not None:
        if for_live_part(request):
            values = _pages_values(request, view, line, form)
            headers = {"hx-trigger": _CORRECTED}
            return render(request, "_proposal_pages.html", headers=headers, **values)
        page = whole_number(form["at"]) or 1
        return see_other(f"{lines_path(view.id, line, page, _next_of(form))}#pages")
    if for_live_part(request):
        event = _CORRECTED if form["shown"] == "page" else ""  # else it has its own tree
        return _card(request, view, form, event=event, is_live=True)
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
        "return_to": (
            f"{back or f'/sources/{view.source_id}'}#{card_id(view, in_chat=bool(back))}"
        ),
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

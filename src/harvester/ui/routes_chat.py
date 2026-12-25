"""The chats: alone at ``/chats``, or beside the pages of a source.

Every form works without a script and leads back to the page with the chat. Asked by htmx the
answer is what is new: the messages after the last one that the page has, and what the chat does
now. While a chat works, its page asks for that every second. The field to write in stands outside
of all that is replaced.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Final

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.chat.errors import ChatBusyError, ChatInputError
from harvester.chat.service import MAX_MESSAGE, PAGE_SIZE, ChatLine
from harvester.ui.change_cards import chats_of
from harvester.ui.chat_jobs import steer
from harvester.ui.chat_words import (
    Talk,
    chat_path,
    chat_values,
    first_questions,
    new_talk,
    refusal_of,
    talk_of,
)
from harvester.ui.forms import Form, Problem, RowId, SentForm, whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.job_rows import jobs_service
from harvester.ui.lists import Pager
from harvester.ui.metadata_words import ask
from harvester.ui.proposal_cards import caller_of, judgements_of
from harvester.ui.routes_selection import values_beside
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_END: Final = "#chat-end"
_OTHERS: Final = 12  # chats that stand beside an open one


def _number(request: Request, name: str) -> int | None:
    return whole_number(request.query_params.get(name, ""))


def _beside(form: Form) -> int | None:
    return whole_number(form["beside"])


def _back(request: Request, user: UserView, chat_id: int, form: Form) -> Response:
    """To the page with the chat: beside the pages of a source only as long as it is about this
    one, which may have been removed."""
    beside = _beside(form)
    if chats_of(request).get(chat_id, user.id).source_id != beside:
        beside = None
    return see_other(chat_path(chat_id, beside) + _END)


def _running(request: Request, chat: ChatLine) -> int:
    """How many jobs of its source are not over."""
    if chat.source_id is None:
        return 0
    return jobs_service(request).open_of([chat.source_id]).get(chat.source_id, 0)


# The pages


def _chats_page(
    request: Request, user: UserView, text: str = "", problem: Problem | None = None
) -> Response:
    found = chats_of(request).list(user.id, page=_number(request, "page") or 1)
    pager = Pager(
        *(found.page, found.pages, PAGE_SIZE, found.pages > 1),
        lambda page: f"/chats?page={page}" if page > 1 else "/chats",
        *("own-chats", ""),
    )
    talk = new_talk(request, first_questions(request))
    values = chat_values(talk, text=text, chat_problem=problem.text if problem else "")
    return render(
        request,
        "chats.html",
        status_code=problem.status if problem else 200,
        found=found,
        pager=pager,
        running=jobs_service(request).open_of(
            one.source_id for one in found.items if one.source_id is not None
        ),
        **values,
    )


def _chat_page(
    request: Request, user: UserView, chat_id: int, text: str = "", problem: Problem | None = None
) -> Response:
    before = _number(request, "before")
    talk = talk_of(request, user, chat_id, before=before)
    return render(
        request,
        "chat.html",
        status_code=problem.status if problem else 200,
        **chat_values(
            talk,
            text=text,
            chat_problem=problem.text if problem else "",
            is_past=before is not None,
        ),
        running=0 if talk.chat is None else _running(request, talk.chat),
        others=chats_of(request).list(user.id).items[:_OTHERS],
    )


def _source_page(
    request: Request,
    user: UserView,
    source_id: int,
    chat_id: int | None,
    text: str = "",
    problem: Problem | None = None,
) -> Response:
    """``chat_id`` None: the place for a new one."""
    values = values_beside(request, source_id)
    before = _number(request, "before")
    if chat_id is None:
        questions = first_questions(request, values["card"])
        talk = new_talk(request, questions, beside=source_id)
    else:
        talk = talk_of(request, user, chat_id, beside=source_id, before=before)
    values |= chat_values(talk, text=text, chat_problem=problem.text if problem else "")
    earlier = chats_of(request).list(user.id, source_id)
    values |= {
        "is_past": before is not None,
        "earlier": [one for one in earlier.items if one.id != chat_id],
        "has_more_chats": earlier.pages > 1,
    }
    response = source_page(request, "source_chat.html", values)
    if problem is not None and response.status_code == 200:
        response.status_code = problem.status
    return response


@router.get("/chats")
def chats_page(request: Request, user: CurrentUser) -> Response:
    """The own chats, and the field for a new one. ``text`` fills it."""
    return _chats_page(request, user, request.query_params.get("text", "")[:MAX_MESSAGE])


@router.get("/chats/{chat_id}")
def chat_page(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    return _chat_page(request, user, chat_id)


@router.get("/sources/{source_id}/chat")
def source_chat(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    """The newest chat of the user about this source; ``chat`` names another one, or "new"."""
    wanted = request.query_params.get("chat", "")
    if (chat_id := whole_number(wanted)) is not None:
        if chats_of(request).get(chat_id, user.id).source_id != source_id:
            return see_other(chat_path(chat_id))
    elif wanted != "new":
        newest = chats_of(request).list(user.id, source_id).items
        chat_id = newest[0].id if newest else None
    return _source_page(request, user, source_id, chat_id)


# To say something


def _problem_of(request: Request, text: str) -> Problem | None:
    """Why this cannot be sent, whatever the chat does."""
    language = language_of(request)
    if refusal := refusal_of(language, caller_of(request).state()):
        return Problem(409, refusal)
    text = text.strip()
    if not text:
        return Problem(422, translate(language, "chat.empty"))
    if len(text.replace("\r\n", "\n")) > MAX_MESSAGE:
        return _too_long(request)
    return None


def _too_long(request: Request) -> Problem:
    language = language_of(request)
    most = format_number(language, MAX_MESSAGE)
    return Problem(422, translate(language, "chat.too_long", most=most))


@router.post("/chats")
def begin_chat(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """A new chat with its first message, about the source ``source_id`` or about none."""
    source_id = whole_number(form["source_id"])
    if source_id is not None:
        sources_of(request).get(source_id)
    problem = _problem_of(request, form["text"])
    if problem is not None and source_id is None:
        return _chats_page(request, user, form["text"], problem)
    if problem is not None and source_id is not None:
        return _source_page(request, user, source_id, None, form["text"], problem)
    chat_id = chats_of(request).begin(user.id, source_id, form["text"], form["once"])
    return see_other(chat_path(chat_id, source_id) + _END)


@router.post("/chats/{chat_id}/messages")
def send_message(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    service, beside = chats_of(request), _beside(form)
    source_id = service.get(chat_id, user.id).source_id
    problem = _problem_of(request, form["text"])
    if problem is None:
        try:
            service.send(chat_id, user.id, form["text"], form["once"])
        except ChatBusyError:
            problem = Problem(409, translate(language_of(request), "chat.busy"))
        except ChatInputError:
            problem = _too_long(request)
    if for_live_part(request):
        return _news(request, user, chat_id, form, problem=problem, sent=problem is None)
    if problem is None:
        return _back(request, user, chat_id, form)
    if beside is not None and beside == source_id:
        return _source_page(request, user, beside, chat_id, form["text"], problem)
    return _chat_page(request, user, chat_id, form["text"], problem)


# What is new


def _news(
    request: Request,
    user: UserView,
    chat_id: int,
    values: Form,
    *,
    problem: Problem | None = None,
    sent: bool = False,
) -> Response:
    """The answer to htmx. A status that says "refused" would not be shown."""
    after = whole_number(values["after"]) or 0
    talk = talk_of(request, user, chat_id, beside=_beside(values), after=after)
    more: dict[str, Any] = {"is_page": False, "sent": sent}
    return render(
        request,
        "_chat_now.html",
        headers={"hx-trigger": "chat-sent"} if sent else None,
        **chat_values(talk, chat_problem=problem.text if problem else "", **more),
    )


@router.get("/chats/{chat_id}/new")
def chat_news(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    """The messages after one, and what the chat does now."""
    query = Form(request.query_params)
    if for_live_part(request):
        return _news(request, user, chat_id, query)
    return _back(request, user, chat_id, query)


@router.get("/chats/{chat_id}/older")
def older_messages(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    query, before = Form(request.query_params), _number(request, "before")
    talk = talk_of(request, user, chat_id, beside=_beside(query), before=before)
    if not for_live_part(request):
        return see_other(_past(talk, before))
    return render(request, "_chat_messages.html", **chat_values(talk))


def _past(talk: Talk, before: int | None) -> str:
    sign = "&" if "?" in talk.path else "?"
    return talk.path if before is None else f"{talk.path}{sign}before={before}"


# What a user can do with an answer


def _after(request: Request, user: UserView, chat_id: int, form: Form) -> Response:
    if for_live_part(request):
        return _news(request, user, chat_id, form)
    return _back(request, user, chat_id, form)


@router.post("/chats/{chat_id}/stop")
def stop_answer(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    service = chats_of(request)
    chat = service.get(chat_id, user.id)
    service.stop(chat_id, user.id)
    if chat.state == "idle" and chat.source_id is not None:
        # The judgement that the user had go on from a card, for which the chat does not wait.
        judgements = judgements_of(request)
        judgement = judgements.latest(chat.source_id)
        if judgement is not None and judgement.chat_id == chat_id:
            judgements.cancel(judgement.id)
    return _after(request, user, chat_id, form)


@router.post("/chats/{chat_id}/job")
def steer_job(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    """Stop what runs for the source of the chat, or have it go on; see `_chat_jobs.html`."""
    steer(request, chats_of(request).get(chat_id, user.id).source_id, form)
    return _after(request, user, chat_id, form)


@router.post("/chats/{chat_id}/again")
def go_on(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    chats_of(request).again(chat_id, user.id)
    return _after(request, user, chat_id, form)


@router.post("/chats/{chat_id}/cap")
def raise_cap(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    """``seen``: the cap that stood on the page, so that two clicks raise it once."""
    service = chats_of(request)
    try:
        seen = Decimal(form["seen"])
    except InvalidOperation:
        seen = Decimal(0)
    if not seen.is_finite():  # NaN compares with nothing
        seen = Decimal(0)
    service.raise_cap(chat_id, user.id, seen)
    return _after(request, user, chat_id, form)


@router.post("/chats/{chat_id}/remove")
def remove_chat(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    """With ``stop_jobs`` also what runs for its source. Whoever has not been asked about that yet,
    since it has begun meanwhile, is asked now."""
    service, language = chats_of(request), language_of(request)
    chat = service.get(chat_id, user.id)
    running = _running(request, chat)
    if form["sure"] != "yes" or (running and not form["stop_jobs"]):
        box = translate_count(language, "chat.stop_jobs", running, name=chat.source_name)
        return ask(
            request,
            changed=False,
            question=translate(language, "chat.remove_title"),
            consequence=translate(language, "chat.remove_text"),
            yes=translate(language, "chat.remove_yes"),
            action=f"/chats/{chat_id}/remove",
            return_to=chat_path(chat.id),
            box=box if running else "",
            box_name="stop_jobs",
        )
    # First the chat, which would go on when its source is found.
    service.remove(chat_id, user.id)
    if chat.source_id is not None and form["stop_jobs"] == "yes":
        jobs_service(request).stop_source(chat.source_id)
    return see_other("/chats")

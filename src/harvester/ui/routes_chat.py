"""The chats. Each has a page of its own: the chat, and in a wide window beside it the pages of its
source, or without one the examples and the other chats. On every other page the chat that is open
is a column, which asks for `/chats/{id}/column`; see `chat_column`.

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
from harvester.sources.errors import SourceNotFoundError
from harvester.ui.change_cards import chats_of
from harvester.ui.chat_column import OpenChat, chat_path, keep_open, open_chat, settle
from harvester.ui.chat_words import (
    Talk,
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
from harvester.ui.security import is_local_path
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_END: Final = "#chat-end"


def _number(request: Request, name: str) -> int | None:
    return whole_number(request.query_params.get(name, ""))


def _back(chat_id: int) -> Response:
    return see_other(chat_path(chat_id) + _END)


def _page_beside(form: Form) -> str:
    """The page that the column stands beside. `ui.js` fills in the field; empty: it does not, or
    this is the page of a chat."""
    path = form["next"]
    return path if is_local_path(path) and not path.startswith("/chats") else ""


def _running(request: Request, chat: ChatLine) -> int:
    """How many jobs of its source are not over."""
    if chat.source_id is None:
        return 0
    return jobs_service(request).open_of([chat.source_id]).get(chat.source_id, 0)


# The pages


def _new_talk(request: Request, source_id: int | None) -> Talk:
    """`SourceNotFoundError`."""
    if source_id is None:
        return new_talk(request, first_questions(request))
    card = sources_of(request).card(source_id)
    return new_talk(request, first_questions(request, card), source_id)


def _talk_page(
    request: Request,
    user: UserView,
    talk: Talk,
    text: str = "",
    problem: Problem | None = None,
    *,
    is_past: bool = False,
) -> Response:
    """The page of a chat, or of a new one, with what it is about beside it."""
    values = _column_values(request, talk, text=text, problem=problem, is_past=is_past)
    values["is_chat_page"] = True
    status = problem.status if problem else 200
    if talk.opened.key != "new":  # that place is there anyway
        keep_open(request, talk.opened)
    if (source := _shown_source(request, talk.source_id)) is not None:
        response = source_page(
            request, "_source_pages.html", values_beside(request, source) | values
        )
        if response.status_code == 200:
            response.status_code = status
        return response
    return _list_page(request, user, talk, status, values)


def _shown_source(request: Request, source_id: int | None) -> int | None:
    """None: there is no page to show of it."""
    if source_id is None:
        return None
    try:
        source = sources_of(request).get(source_id)
    except SourceNotFoundError:
        return None
    return None if source.removing_at is not None else source_id


def _list_page(
    request: Request, user: UserView, talk: Talk | None, status: int, values: dict[str, Any]
) -> Response:
    """The own chats, and for a new one what it could begin with."""
    found = chats_of(request).list(user.id, page=_number(request, "page") or 1)
    pager = Pager(
        *(found.page, found.pages, PAGE_SIZE, found.pages > 1),
        lambda page: f"/chats?page={page}" if page > 1 else "/chats",
        *("own-chats", ""),
    )
    state = caller_of(request).state()
    return render(
        request,
        "chats.html",
        status_code=status,
        found=found,
        pager=pager,
        state=state,
        refusal=refusal_of(language_of(request), state),
        chat_running=jobs_service(request).open_of(
            one.source_id for one in found.items if one.source_id is not None
        ),
        begins=talk is not None and talk.chat is None,
        **({"talk": talk} | values),
    )


def _column_values(
    request: Request,
    talk: Talk,
    *,
    text: str = "",
    problem: Problem | None = None,
    is_past: bool = False,
) -> dict[str, Any]:
    """For `_chat_column.html`."""
    back = request.query_params.get("from", "")
    return chat_values(
        talk,
        text=text,
        chat_problem=problem.text if problem else "",
        is_past=is_past,
        remove_running=0 if talk.chat is None else _running(request, talk.chat),
        way_back=back if _page_beside(Form(next=back)) else "",
    )


@router.get("/chats")
def chats_page(request: Request, user: CurrentUser) -> Response:
    """The own chats, and unless one is open the place for a new one: about ``source`` or about
    none. ``text`` fills its field."""
    text = request.query_params.get("text", "")[:MAX_MESSAGE]
    source_id = _number(request, "source")
    opened = open_chat(request)
    if opened is not None and opened.id is not None and not text and source_id is None:
        return _list_page(request, user, None, 200, {})
    if not caller_of(request).state().ready:  # there is only something to read
        return _list_page(request, user, None, 200, {})
    return _talk_page(request, user, _new_talk(request, source_id), text)


@router.get("/chats/new/column")
def new_column(request: Request, user: CurrentUser) -> Response:
    """The column with the place for a new chat."""
    source_id = _number(request, "source")
    if not for_live_part(request):
        return see_other(OpenChat(None, source_id).path)
    return _column(request, _new_talk(request, source_id))


@router.get("/chats/{chat_id}")
def chat_page(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    before = _number(request, "before")
    talk = talk_of(request, user, chat_id, before=before)
    return _talk_page(request, user, talk, is_past=before is not None)


@router.get("/chats/{chat_id}/column")
def chat_column(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    """What the column loads on every page. ``since``: the message where the reader was."""
    talk = talk_of(request, user, chat_id, since=_number(request, "since"))
    if not for_live_part(request):
        return see_other(chat_path(chat_id))
    return _column(request, talk)


def _column(request: Request, talk: Talk) -> Response:
    return render(request, "_chat_column.html", is_chat_page=False, **_column_values(request, talk))


@router.get("/sources/{source_id}/chat")
def source_chat(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    """The newest chat of the user about this source, or the place for a new one. ``chat`` names
    another one, or "new"."""
    wanted = request.query_params.get("chat", "")
    if (chat_id := whole_number(wanted)) is not None:
        chats_of(request).get(chat_id, user.id)
        return see_other(chat_path(chat_id))
    return see_other(_chat_about(request, user, source_id, is_new=wanted == "new").path)


# Open and close


def _chat_about(
    request: Request, user: UserView, source_id: int, *, is_new: bool = False
) -> OpenChat:
    """The newest one about a source, else a new one. `SourceNotFoundError`."""
    sources_of(request).get(source_id)
    newest = [] if is_new else chats_of(request).list(user.id, source_id).items
    return OpenChat(newest[0].id if newest else None, source_id)


def _opened(request: Request, chat: OpenChat | None, path: str) -> Response:
    keep_open(request, chat)
    if for_live_part(request):
        return settle(request, Response(status_code=204, headers={"hx-redirect": path}))
    return settle(request, see_other(path))


@router.post("/chats/open")
def open_column(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """The chat about ``source_id`` beside the page ``next``, or with ``to`` "chat" on its own page,
    for a window without room for both."""
    chat, page = _chat_about(request, user, whole_number(form["source_id"]) or 0), form["next"]
    is_beside = bool(_page_beside(form)) and caller_of(request).state().ready
    if not is_beside or form["to"] == "chat":
        return _opened(request, chat, chat.from_page(page) if is_beside else chat.path)
    if not for_live_part(request):
        return _opened(request, chat, page)
    keep_open(request, chat)
    return render(request, "_chat_aside.html", column=chat, return_to=page)


@router.post("/chats/new")
def new_chat(request: Request, _user: CurrentUser, form: SentForm) -> Response:
    """The place for a new chat, about ``source_id`` or none. The last one stays in the list."""
    source_id = whole_number(form["source_id"])
    if source_id is not None:
        sources_of(request).get(source_id)
    chat = OpenChat(None, source_id)
    beside = _page_beside(form) if source_id is not None else ""
    return _opened(request, chat, beside or chat.path)


@router.post("/chats/close")
def close_column(request: Request, user: CurrentUser, form: SentForm) -> Response:
    page = _page_beside(form)
    if page and for_live_part(request):
        keep_open(request, None)
        return settle(request, Response())
    if not page:
        opened = open_chat(request)
        source_id = None if opened is None else _shown_source(request, opened.source_id)
        page = "/chats" if source_id is None else f"/sources/{source_id}"
    return _opened(request, None, page)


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
    if problem is not None:
        if not caller_of(request).state().ready:
            return _list_page(request, user, None, problem.status, {})
        return _talk_page(request, user, _new_talk(request, source_id), form["text"], problem)
    chat_id = chats_of(request).begin(user.id, source_id, form["text"], form["once"])
    chat = OpenChat(chat_id, source_id)
    return _opened(request, chat, _page_beside(form) or chat.path + _END)


@router.post("/chats/{chat_id}/messages")
def send_message(request: Request, user: CurrentUser, chat_id: RowId, form: SentForm) -> Response:
    service = chats_of(request)
    service.get(chat_id, user.id)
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
        return _back(chat_id)
    return _talk_page(request, user, talk_of(request, user, chat_id), form["text"], problem)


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
    talk = talk_of(request, user, chat_id, after=after)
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
    chats_of(request).get(chat_id, user.id)
    return _back(chat_id)


@router.get("/chats/{chat_id}/older")
def older_messages(request: Request, user: CurrentUser, chat_id: RowId) -> Response:
    before = _number(request, "before")
    talk = talk_of(request, user, chat_id, before=before)
    if not for_live_part(request):
        return see_other(talk.path if before is None else f"{talk.path}?before={before}")
    return render(request, "_chat_messages.html", **chat_values(talk))


# What a user can do with an answer


def _after(request: Request, user: UserView, chat_id: int, form: Form) -> Response:
    if for_live_part(request):
        return _news(request, user, chat_id, form)
    return _back(chat_id)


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
    # The page beside it stays, unless it was that of this chat.
    opened = open_chat(request)
    if opened is not None and opened.id != chat_id:
        return see_other(_page_beside(form) or "/chats")
    return _opened(request, None, _page_beside(form) or "/chats")

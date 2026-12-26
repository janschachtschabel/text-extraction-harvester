"""What the pages say about a chat: its messages, what it does now, what it costs, and the first
questions. See `_chat_column.html`.

A reader sees fewer messages than there are: the steps of an answer are one folded line, and a
result of a tool is only its card.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Final, Literal, cast
from urllib.parse import urlsplit
from uuid import uuid4

from starlette.requests import Request

from harvester.accounts.service import Language, UserView
from harvester.chat.caps import CAP, CAP_TOKENS
from harvester.chat.service import ChatView, Doing, EventCode, MessageView
from harvester.chat.specs import BY_NAME
from harvester.jobs.views import Job
from harvester.llm.caller import ChatState
from harvester.llm.errors import AskReason
from harvester.proposals.errors import ProposalNotFoundError
from harvester.proposals.kinds import Kind
from harvester.selection.service import JudgementView
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.service import SourceCard, SourceView
from harvester.ui.change_cards import chats_of
from harvester.ui.chat_column import OpenChat, chat_path
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.job_rows import JobTable, job_table, jobs_service
from harvester.ui.judgements import nothing_text, progress_of
from harvester.ui.llm_words import set_for_ai
from harvester.ui.metadata_words import metadata_of, set_name
from harvester.ui.proposal_cards import (
    ProposalCard,
    caller_of,
    card_of,
    judgements_of,
    proposals_of,
)
from harvester.ui.proposal_words import ask_error_text, title_of
from harvester.ui.session import language_of
from harvester.ui.source_page import (
    OPEN_DISCOVERY,
    TABS,
    discoveries_of,
    may_have_http,
    sources_of,
)
from harvester.ui.templating import error_text, limit_text, usd_text
from harvester.ui.update_report import figure_texts

SHOWN: Final = 30  # items at once
_READ: Final = 200  # messages that are looked through for them
_BEFORE: Final = 60  # messages: more than one answer has
_MOST_SAID: Final = 300  # characters of an answer for a screen reader
_MOST_TERMS: Final = 80
_MOST_QUESTIONS: Final = 3
_MOST_JOBS: Final = 3
# What a card says itself, or a button that the user has just pressed.
SILENT: Final[frozenset[EventCode]] = frozenset(
    {"proposal_accepted", "proposal_declined", "proposal_expired", "again", "cap_raised"}
)
# Those with several texts. None of them ends an answer.
WITH_MORE: Final[frozenset[EventCode]] = frozenset(
    {"search_over", "judging_stopped", "reading_over"}
)
_GO_ON: Final = ("limit", "stopped")  # there the answer goes on, and does not begin again
# With this event a card of this kind, which has begun it, says something else.
_BEGINS: Final[Mapping[str, Kind]] = {"search_over": "source", "reading_over": "reading"}
_DECIDED: Final = ("proposal_accepted", "proposal_declined", "proposal_expired")

type _Titles = Callable[[int], str]


@dataclass(frozen=True)
class Offer:
    """What the user can do about an event, without asking for it."""

    action: str
    fields: Mapping[str, str]
    text: str
    note: str = ""


@dataclass(frozen=True)
class Item:
    """What a reader sees of a message."""

    id: int
    kind: Literal["user", "answer", "event", "card"]
    text: str = ""
    steps: Sequence[str] = ()  # that led to this answer
    card: ProposalCard | None = None
    results: str = ""  # the page with what was read
    offer: Offer | None = None
    name: str = ""  # of its place on the page; a message can have a sentence and a card


@dataclass(frozen=True)
class Now:
    """What the chat does at this moment, or why its last answer has no end."""

    text: str  # empty: nothing
    can_stop: bool
    is_over: bool  # the user can have it go on
    asks_cap: bool  # but only with a higher cap
    was_cut: bool = False  # the answer was good so far, so it only has to go on
    problem: str = ""  # of a judgement that was to go on
    total: int = 0  # 0: nobody knows how much there is
    done: int = 0
    is_job: bool = False  # what stops is the judgement itself
    waits_for_job: bool = False  # whose line says it all

    @property
    def is_at_work(self) -> bool:
        return bool(self.text)


@dataclass(frozen=True)
class Question:
    """To begin with. It sends itself, or with ``fills`` it is the beginning of a sentence."""

    text: str
    fills: str = ""


@dataclass(frozen=True)
class Talk:
    """A chat, or the place for a new one."""

    chat: ChatView | None
    source_id: int | None  # what it is about
    items: Sequence[Item]
    changed: Sequence[ProposalCard]  # cards further up that are over by now
    older: int | None  # the first message that is shown, if there are earlier ones
    last: int  # the last message that there is
    now: Now
    said: str  # the last answer, for a screen reader
    state: ChatState
    refusal: str  # why nothing can be sent
    cost: str
    raise_text: str
    once: str  # names the form
    questions: Sequence[Question]
    jobs: JobTable | None = None  # what runs for its source beside ``now``

    @property
    def opened(self) -> OpenChat:
        return OpenChat(None if self.chat is None else self.chat.id, self.source_id)

    @property
    def path(self) -> str:
        """The page with this chat."""
        return self.opened.path


def refusal_of(language: Language, state: ChatState) -> str:
    return "" if state.problem is None else ask_error_text(language, state.problem)


# The page


def new_talk(
    request: Request, questions: Sequence[Question] = (), source_id: int | None = None
) -> Talk:
    """The place for a chat that begins with what the user sends, about a source or about none."""
    language, state = language_of(request), caller_of(request).state()
    return Talk(
        chat=None,
        source_id=source_id,
        items=(),
        changed=(),
        older=None,
        last=0,
        now=_NOTHING,
        said="",
        state=state,
        refusal=refusal_of(language, state),
        cost="",
        raise_text="",
        once=uuid4().hex,
        questions=questions if state.ready else (),
    )


def talk_of(
    request: Request,
    user: UserView,
    chat_id: int,
    *,
    after: int | None = None,
    before: int | None = None,
    since: int | None = None,
) -> Talk:
    """The last messages of a chat, or those ``after`` or ``before`` one. ``since``: the one that
    the reader has seen last, which is there again if it is not too far up. `ChatNotFoundError`."""
    language, service = language_of(request), chats_of(request)
    # First the chat: what it says after this look is brought by the next one.
    chat = service.get(chat_id, user.id)
    state = caller_of(request).state()
    older, changed = None, list[ProposalCard]()
    next = chat_path(chat_id)
    if after is None:
        messages = service.messages(chat_id, user.id, before=before, most=_READ)
        found = list(_items(request, user, chat_id, messages, next))
        most = SHOWN if since is None else max(SHOWN, sum(one.id >= since for one in found))
        if len(found) > most or len(messages) == _READ:
            found = found[-most:]
            older = found[0].id if found else messages[0].id
        news = messages
    else:
        news, found = service.messages(chat_id, user.id, after), []
        if news:
            # The steps of an answer may have been told before, so they are read again.
            messages = [
                *service.messages(chat_id, user.id, before=after + 1, most=_BEFORE),
                *news,
            ]
            items = list(_items(request, user, chat_id, messages, next, above=after))
            found = [one for one in items if one.id > after]
            changed = _over_now(request, user, messages, news, next)
    answers = [one for one in found if one.kind != "user"]
    jobs = _jobs(request, chat)
    now = _now(
        request, language, chat, user, is_searching=any(one.kind == "search" for one in jobs)
    )
    if now.is_job:
        jobs = [one for one in jobs if one.kind != "choosing"]
    return Talk(
        chat=chat,
        source_id=chat.source_id,
        items=found,
        changed=changed,
        older=older,
        last=max([one.id for one in news], default=after or 0),
        now=now,
        said="" if now.is_at_work or not answers else _said(language, answers[-1]),
        state=state,
        refusal=refusal_of(language, state),
        cost=_cost(language, chat, state),
        raise_text=_raise(language, state),
        once=uuid4().hex,
        questions=(),
        jobs=_job_rows(request, jobs, next, chat.source_id),
    )


def _jobs(request: Request, chat: ChatView) -> Sequence[Job]:
    if chat.source_id is None:
        return ()
    found = jobs_service(request).list(source_id=chat.source_id, is_open=True).items
    return found[:_MOST_JOBS]


def _job_rows(
    request: Request, jobs: Sequence[Job], next: str, source_id: int | None
) -> JobTable | None:
    """One line where the page of the source is beside the chat and tells the rest."""
    if not jobs:
        return None
    is_line = _is_beside(request, source_id)
    if is_line:  # what somebody waits for: the model follows the reading
        jobs = sorted(jobs, key=lambda one: one.kind == "describing")
    table = job_table(
        request,
        jobs[:1] if is_line else jobs,
        next,
        with_source=False,
        with_workers=False,
        prefix="chat",
    )
    return replace(table, open=len(jobs) if is_line else 0)


def _is_beside(request: Request, source_id: int | None) -> bool:
    """Whether the head of the source with all that runs is on the page of the chat."""
    path = urlsplit(request.headers.get("hx-current-url", request.url.path)).path
    base = f"/sources/{source_id}"
    return path == base or path in {f"{base}/{one}" for one in (*TABS, "start")}


def _items(
    request: Request,
    user: UserView,
    chat_id: int,
    messages: Sequence[MessageView],
    next: str,
    above: int = 0,
) -> Iterable[Item]:
    """``above``: the cards of earlier messages are not wanted."""
    language = language_of(request)
    titles = _titles(request, user, chat_id)
    steps = list[str]()
    searches = [one.id for one in messages if one.event == "search_over"]
    for one in messages:
        if one.role == "user":
            steps = []
            yield Item(one.id, "user", one.text)
        elif one.role == "assistant":
            # That it has made a card is seen: the card is there.
            steps += [
                _step(language, step, titles, is_over=True)
                for step in one.steps
                if not step.tool.startswith("suggest_")
            ]
            if one.text:
                led = () if one.steps else tuple(steps)
                yield Item(one.id, "answer", one.text, led)
            if not one.steps:
                steps = []
        elif one.role == "event":
            text = event_text(language, one, is_admin=user.role == "admin")
            if text and one.event in WITH_MORE:
                results, offer = _results(request, one), None
                if one.id == max(searches, default=0):
                    offer = _http_offer(request, user, chat_id, one, next)
                yield Item(one.id, "event", text, results=results, offer=offer)
            elif text:
                yield Item(one.id, "event", text, tuple(steps))
                steps = []
        if one.proposal_id is None or one.id <= above:
            continue
        if (card := _card(request, user, one.proposal_id, next)) is not None:
            name = f"{one.id}-card" if one.role == "event" else str(one.id)
            yield Item(one.id, "card", card=card, name=name)


def _results(request: Request, one: MessageView) -> str:
    source_id = one.values.get("source_id")
    if one.event != "reading_over" or source_id is None:
        return ""
    try:
        sources_of(request).get(source_id)
    except SourceNotFoundError:
        return ""
    return f"/sources/{source_id}/results"


def _http_offer(
    request: Request, user: UserView, chat_id: int, one: MessageView, next: str
) -> Offer | None:
    """For a website that has nothing at https://, as on the page of the source."""
    source_id = chats_of(request).get(chat_id, user.id).source_id
    if one.values["state"] != "failed" or source_id is None:
        return None
    try:
        source = sources_of(request).get(source_id)
    except SourceNotFoundError:
        return None
    if not may_have_http(source, one.values.get("error")):
        return None
    if source.contract and user.role != "admin":
        return None
    language = language_of(request)
    return Offer(
        action=f"/sources/{source_id}/discover/http",
        fields={"chat": str(chat_id), "next": next},
        text=translate(language, "search.use_http"),
        note=translate(language, "search.try_http"),
    )


def _card(request: Request, user: UserView, proposal_id: int, next: str) -> ProposalCard | None:
    try:
        view = proposals_of(request).get(proposal_id, user.id)
    except ProposalNotFoundError:
        return None
    return card_of(request, view, next, in_chat=True, compact=True)


def _over_now(
    request: Request,
    user: UserView,
    messages: Sequence[MessageView],
    news: Sequence[MessageView],
    next: str,
) -> list[ProposalCard]:
    """The cards further up that a new one has replaced, that another tab has decided, or that say
    something else now."""
    decided = {one.values["proposal_id"] for one in news if one.event in _DECIDED}
    # The one about reading has new figures after a change of the source.
    decided |= {one.values["renewed"] for one in news if "renewed" in one.values}
    new = {one.proposal_id for one in news if one.proposal_id is not None}
    known = {one.proposal_id for one in messages if one.proposal_id is not None} - new
    # What a new source or a reading has begun is over.
    has_ended = {kind for one in news if (kind := _BEGINS.get(one.event or ""))}
    wanted = (known if new or has_ended else set()) | (decided - new)
    cards = [_card(request, user, one, next) for one in sorted(wanted)]
    return [
        one
        for one in cards
        if one
        and (
            one.view.id in decided
            or one.view.state == "replaced"
            or (one.view.state == "accepted" and one.view.kind in has_ended)
        )
    ]


def _titles(request: Request, user: UserView, chat_id: int) -> _Titles:
    """The titles of pages by their numbers in the chat, looked up only when one is needed."""
    numbers: dict[int, tuple[int, int]] | None = None

    def title(number: int) -> str:
        nonlocal numbers
        if numbers is None:
            numbers = dict(chats_of(request).pages(chat_id, user.id))
        source_id, page_id = numbers.get(number, (0, 0))
        page = sources_of(request).pages_by_id(source_id, [page_id]).get(page_id)
        return "" if page is None else title_of(page)

    return title


# In words


def _step(language: Language, doing: Doing, titles: _Titles, *, is_over: bool) -> str:
    """A step at work, or one that ``is_over``. The model has written the name and the arguments,
    so they can be anything."""
    tool = doing.tool if doing.tool in BY_NAME else "other"
    key = f"chat_did.{tool}" if is_over else f"chat_doing.{tool}"
    text = translate(language, key)
    about = ""
    if tool == "search_web":
        about = str(doing.arguments.get("terms") or "")
    elif tool == "read_page" and isinstance(number := doing.arguments.get("page"), int):
        about = titles(number)
    about = " ".join(about.split())
    if not about:
        return text
    about = about if len(about) <= _MOST_TERMS else f"{about[:_MOST_TERMS]}…"
    return f"{text}: {about}"


def event_text(language: Language, one: MessageView, *, is_admin: bool = False) -> str:
    """Empty: the reader sees it in another way."""
    if one.event is None or one.event in SILENT:
        return ""
    if one.event == "ask_error":
        return ask_error_text(language, cast(AskReason, one.values["reason"]))
    match one.event:
        case "search_over":
            return _search_text(language, one.values, is_admin=is_admin)
        case "reading_over":
            return _reading_text(language, one.values)
        case "proposal_added" | "judging_stopped" if one.values.get("left_out"):
            return _judged_text(language, one)
    return translate(language, f"chat_event.{one.event}")


def _failure(language: Language, code: str | None) -> str:
    return " ".join(error_text(language, code or "unknown", part) for part in ("what", "do"))


def _search_text(language: Language, values: Mapping[str, Any], *, is_admin: bool) -> str:
    state = values["state"]
    if state != "finished":
        text = translate(language, f"chat_search.{state}")
        return f"{text} {_failure(language, values.get('error'))}" if state == "failed" else text
    parts = [translate_count(language, "chat_search.finished", values["found"])]
    limits = values.get("limits", ())
    if "page_limit_reached" in limits:
        parts.append(translate(language, "search_note.page_limit_reached"))
    elif limits:
        who = "admin" if is_admin else "user"
        parts += [
            translate(language, "search.more_pages"),
            translate(language, f"search.more_pages_{who}"),
        ]
    return " ".join(parts)


def _judged_text(language: Language, one: MessageView) -> str:
    """The judging that went on has left something out again."""
    why = one.values["left_out"]
    has_card = one.event == "proposal_added"
    parts = ["some" if has_card else "none"]
    if why in ("chat_cap", "untried"):
        parts.append(why)
    elif not has_card:
        parts.append("cap")
    return " ".join(translate(language, f"chat_judged.{part}") for part in parts)


def _reading_text(language: Language, values: Mapping[str, Any]) -> str:
    state = values["state"]
    if values["what"] == "run":
        text = translate_count(language, f"chat_read.{state}", values["read"])
        if not values["failed"]:
            return text
        return f"{text} {translate_count(language, 'start.failed', values['failed'])}"
    if state != "done":
        text = translate(language, f"chat_update.{state}")
        return f"{text} {_failure(language, values.get('error'))}" if state == "failed" else text
    shown = ", ".join(figure_texts(language, values["figures"]).values())
    return translate(
        language, "chat_update.done", figures=shown or translate(language, "update.nothing_new")
    )


def _said(language: Language, one: Item) -> str:
    text = " ".join(one.text.split())
    if not text:
        return translate(language, "chat.card_is_there")
    if len(text) > _MOST_SAID:
        text = f"{text[:_MOST_SAID]}…"
    return translate(language, "chat.said", text=text)


_NOTHING: Final = Now("", can_stop=False, is_over=False, asks_cap=False)


def _now(
    request: Request,
    language: Language,
    chat: ChatView,
    user: UserView,
    *,
    is_searching: bool,
) -> Now:
    judgement = None
    if chat.source_id is not None:
        judgement = judgements_of(request).latest(chat.source_id)
        if judgement is not None and judgement.chat_id != chat.id:
            judgement = None
    if chat.state != "idle":
        if chat.waits == "judgement" and judgement is not None and judgement.finished_at is None:
            return _judging(request, language, judgement)
        text = translate(language, "chat.thinks")
        if chat.waits == "discovery" and is_searching:
            return replace(_NOTHING, text=text, can_stop=True, waits_for_job=True)
        if chat.doing is not None:
            text = _step(language, chat.doing, _titles(request, user, chat.id), is_over=False)
            text += " …"
        return Now(text, can_stop=True, is_over=False, asks_cap=False)
    problem = ""
    if judgement is not None:  # one that a user had go on, so the chat does not wait for it
        if judgement.finished_at is None:
            return _judging(request, language, judgement)
        if judgement.proposal_id is None and judgement.finished_at > chat.active_at:
            if judgement.state == "done":
                problem = nothing_text(language, judgement)
            elif judgement.state == "failed":  # one that was cancelled is no news
                problem = ask_error_text(language, judgement.reason or "internal_error")
    return Now(
        "",
        can_stop=False,
        is_over=chat.ended is not None and not chat.cap_reached,
        asks_cap=chat.cap_reached,
        was_cut=chat.ended in _GO_ON,
        problem=problem,
    )


def _judging(request: Request, language: Language, one: JudgementView) -> Now:
    search = discoveries_of(request).latest(one.source_id)
    is_searching = search is not None and search.state in OPEN_DISCOVERY
    progress = progress_of(language, one, is_searching=is_searching)
    return Now(
        progress.text,
        can_stop=True,
        is_over=False,
        asks_cap=False,
        total=progress.total,
        done=progress.done,
        is_job=True,
    )


def _cost(language: Language, chat: ChatView, state: ChatState) -> str:
    if state.has_prices or not state.ready:
        used, cap = usd_text(language, chat.used.cost), limit_text(language, chat.cap)
        return translate(language, "chat.cost", used=used, most=cap)
    return translate(
        language,
        "chat.cost_tokens",
        used=format_number(language, chat.used.tokens),
        most=format_number(language, int(CAP_TOKENS * chat.cap / CAP)),
    )


def _raise(language: Language, state: ChatState) -> str:
    if state.has_prices:
        return translate(language, "chat.raise", amount=limit_text(language, Decimal(CAP)))
    return translate(language, "chat.raise_tokens", count=format_number(language, CAP_TOKENS))


# The first questions


def first_questions(request: Request, card: SourceCard | None = None) -> Sequence[Question]:
    """At most three, by what the source needs next; ``card`` None: there is no source yet."""
    language = language_of(request)
    if card is None:
        return (
            Question(
                translate(language, "chat_first.new_source"),
                translate(language, "chat_first.new_source_fills") + " ",
            ),
            _question(language, "recipes"),
            _question(language, "needs"),
        )
    is_search = card.source.kind == "search"
    found = []
    if card.failed:
        found.append(_question(language, "failed"))
    if card.selected:
        found.append(_question(language, "misfits"))
    else:
        names = ["hits"] if is_search else ["articles", "areas"]
        found += [_question(language, one) for one in names]
    if len(found) < _MOST_QUESTIONS and (name := _other_set(request, card.source)):
        found.append(_question(language, "set", name=name))
    if card.selected and not is_search:
        found.append(_question(language, "areas"))
    return found[:_MOST_QUESTIONS]


def _other_set(request: Request, source: SourceView) -> str:
    """The name of a set that this source could have instead of its own; empty: it has the default
    already, or there is none with fields for an AI."""
    one, set_id = set_for_ai(request), source.metadata_set_id
    has_default = set_id is not None and metadata_of(request).get_set(set_id).is_default
    if one is None or has_default or set_id == one.id:
        return ""
    return set_name(language_of(request), one.name)


def _question(language: Language, key: str, **values: str) -> Question:
    return Question(translate(language, f"chat_first.{key}", **values))


def chat_values(talk: Talk | None, **more: Any) -> dict[str, Any]:
    """For `_chat_column.html` and its parts."""
    usual = {"text": "", "chat_problem": "", "is_page": True, "sent": False, "is_past": False}
    return {"talk": talk} | usual | more

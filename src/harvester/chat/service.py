"""Chats: the model reads through tools, and proposes what a user then confirms.

    service = ChatService(...)
    service.start()                              # in the event loop, after the dispatcher
    service.send(chat_id, user_id, text, once)   # from any thread, as are all methods for pages
    await service.stop_all()                     # before the dispatcher is stopped

An answer is a loop of steps: a call of the model, then the tools that it asks for, one after the
other. Each step is stored before the next one begins, and what is to be done next follows from
the stored messages alone. So after a restart a chat goes on where it was, and asks at most the
open call again.

``state`` of a chat: "working" owes the user an answer, "waiting" does so once something else is
over that takes its time (``waits_for``), and "idle" waits for the user.

What a card of a chat has had read may take hours, so no answer waits for it. Once it is over, the
chat gets an event with the figures, and the model reads about it with the next message.

Only its user sees a chat, whatever role others have. What was said in it is never logged.
"""

import asyncio
import contextlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Any, Final, Literal, cast
from uuid import uuid4

import structlog
from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from harvester import disk
from harvester.accounts.models import User
from harvester.chat import dialog, prompt
from harvester.chat.caps import CAP, cap_of
from harvester.chat.dialog import Answer, Call, Message, Role, Way, content, message_of, pending
from harvester.chat.errors import ChatBusyError, ChatInputError, ChatNotFoundError
from harvester.chat.groups import ListedGroups, judged_groups
from harvester.chat.models import Chat, ChatMessage
from harvester.chat.specs import BY_NAME
from harvester.chat.tools import (
    SEARCH_LIMITS,
    Context,
    Numbers,
    Result,
    SelectionJudge,
    Toolbox,
    problem_of,
    reading_text,
)
from harvester.db import Database
from harvester.exports.service import ExportFormat
from harvester.jobs.service import JobsService
from harvester.llm.caller import Caller, Used
from harvester.llm.errors import AskError
from harvester.llm.estimate import Estimator
from harvester.llm.models import LlmJob
from harvester.logging import place_of
from harvester.metadata.service import MetadataService
from harvester.proposals.errors import ProposalNotFoundError
from harvester.proposals.kinds import Line, Selection
from harvester.proposals.models import Proposal
from harvester.proposals.service import ProposalService, ProposalView
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore
from harvester.queue.timing import Alarm, Sleep
from harvester.records.service import RecordService
from harvester.selection.errors import JudgementNotFoundError
from harvester.selection.models import Judgement
from harvester.sources.discovery import DiscoveryService
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Source
from harvester.sources.service import SourceService
from harvester.statistics import Statistics
from harvester.updates.service import OPEN, UpdateNotFoundError, UpdateService
from harvester.workers.service import WorkerService

type ChatRunState = Literal["idle", "working", "waiting"]
# What has happened in a chat beside the messages; the texts belong to the pages. The first three
# come from a decision about a card, see `ProposalView`. Those about judging: "left_out" says why
# pages are left, and with "chat_cap" "cap" is the one that was reached.
type EventCode = Literal[
    "proposal_accepted",
    "proposal_declined",
    "proposal_expired",
    "proposal_added",  # a judgement that a user had go on has made it; "proposal_id" is the card
    "judging_stopped",  # one that a user had go on could ask nothing: the card from before stays
    "search_over",  # for the pages of a source: "state", "found", "error", "limits", and
    # with "is_selected" nobody has to choose what was found
    # What a card has had read: "what" (a run or an update), "state", "source_id", "read" and
    # "failed"; of an update "figures" and "error", too. With a "file" that the user has asked for
    # its card: "proposal_id"; "is_made": the harvester makes it already.
    "reading_over",
    "source_removed",  # while the chat waited for this search
    "stopped",  # by the user
    "limit",  # of calls or tools in one answer
    "ask_error",  # "reason" as in `AskError`
    "interrupted",  # by restarts or an error of the harvester
    "again",  # the user wants it to go on
    "cap_raised",
]

MAX_MESSAGE: Final = 4000  # characters
MOST_CALLS: Final = 12  # of the model, in one answer
MOST_TOOLS: Final = 20
MAX_ANSWER: Final = 1500  # tokens
PAGE_SIZE: Final = 25
_MAX_TITLE: Final = 80
_MAX_ARGUMENTS: Final = 20_000  # characters
_STARTS: Final = 2  # of the service, that one answer survives
_LOOK_EVERY: Final = 1.0  # seconds, at what a chat waits for
_LOOK_AT_READINGS: Final = 5.0
_TRY_AGAIN: Final = 5.0  # seconds, after an error of the database
# Cards after which there is nothing to add, so the model is not asked.
_SAY_IT_ALL: Final = ("stop", "file")
_WITH_CARD: Final = ("proposal_added", "reading_over")  # events that bring one
_THREADS: Final = 4
_REPEATS: Final = 2  # of the same call in one answer; the next one gets nothing new
_MOST_LINES: Final = 15  # of a selection, that the model gets
# An answer ends with these, and goes on when the user wants it to.
_ENDS: Final = frozenset({"stopped", "limit", "ask_error", "interrupted"})
_GOES_ON: Final = frozenset({"again", "cap_raised"})
_JUDGING: Final = ("waiting", "judging")
_SEARCHING: Final = ("waiting", "running")
_READS: Final = (  # cards whose reading nobody has seen the end of
    *(Proposal.kind == "reading", Proposal.state == "accepted"),
    func.json_extract(Proposal.result, "$.reads").is_not(None),
)

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Doing:
    """A step of an answer."""

    tool: str
    arguments: Mapping[str, Any]  # as the model wrote them, so any text can stand in them


@dataclass(frozen=True)
class ChatLine:
    """A chat in a list."""

    id: int
    title: str  # the beginning of the first message; empty: there is none
    source_id: int | None  # None: it is about no source, or this was removed
    source_name: str | None  # stays when the source is removed
    state: ChatRunState
    created_at: datetime
    active_at: datetime


@dataclass(frozen=True)
class ChatView(ChatLine):
    doing: Doing | None  # the tool that is at work; None: the model thinks, or nothing is done
    waits: Literal["judgement", "discovery"] | None  # what it waits for
    ended: EventCode | None  # why the last answer has no end; `ChatService.again` goes on with it
    cap: Decimal  # USD, for `raise_cap`
    cap_reached: bool
    is_reading: bool  # what a card of it has begun, and nothing waits for
    used: Used


@dataclass(frozen=True)
class ChatPage:
    items: Sequence[ChatLine]
    total: int
    page: int  # from 1
    pages: int  # at least 1


@dataclass(frozen=True)
class MessageView:
    """A message as its user sees it. A result of a tool has no text here, since that is written
    for the model."""

    id: int
    role: Role
    text: str  # of the user or the model, to be shown as it is, without links
    at: datetime
    steps: Sequence[Doing] = ()  # the tools that this answer asks for
    tool: str | None = None  # of a result
    proposal_id: int | None = None  # the card to show here
    foreign_address: bool = False  # the address on this card is not from the user
    event: EventCode | None = None
    values: Mapping[str, Any] = field(default_factory=dict)  # of the event


@dataclass(frozen=True)
class _Look:
    """A chat at one moment, with all that the next step needs."""

    context: Context
    barrier: int  # see `_barrier`
    last_id: int
    calls: int  # of the model, in this answer
    tools: int
    has_misfit: bool  # arguments that did not fit, in this answer
    done: Sequence[Call]  # calls that have a result, in this answer
    cap: Decimal


class _OverError(Exception):
    """The answer that somebody works at is not wanted any more."""


class _ChangedError(Exception):
    """Another number was given in between, so the tool has to look again."""


def _title_of(text: str) -> str:
    """One line with the beginning of a message. It says so when it is not all."""
    line = " ".join(text.split())
    return line if len(line) <= _MAX_TITLE else f"{line[: _MAX_TITLE - 1].rstrip()}…"


class ChatService:
    def __init__(
        self,
        database: Database,
        caller: Caller,
        proposals: ProposalService,
        selection: SelectionJudge,
        sources: SourceService,
        discoveries: DiscoveryService,
        records: RecordService,
        metadata: MetadataService,
        updates: UpdateService,
        statistics: Statistics,
        dispatcher: Dispatcher,
        estimates: Estimator,
        now: Callable[[], datetime],
        *,
        workers: WorkerService,
        jobs: JobsService,
        groups: ListedGroups | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """``groups``: how the pages of a source are divided for the model; else as for a
        judgement."""
        self._database = database
        self._caller = caller
        self._proposals = proposals
        self._selection = selection
        self._sources = sources
        self._discoveries = discoveries
        self._updates = updates
        self._queue = QueueStore(database, now)
        self._now = now
        self._sleep = sleep
        self._tools = Toolbox(
            *(database, selection, sources, discoveries, records, metadata, updates),
            *(statistics, dispatcher, estimates, workers, jobs),
            groups or judged_groups(database),
            now,
            sleep,
        )
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._readings: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._tasks: dict[int, asyncio.Task[None]] = {}  # one for each chat that answers

    # For the server

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the chats have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(_THREADS, thread_name_prefix="chat")
        self._main = asyncio.create_task(self._supervise(), name="chats")
        self._readings = asyncio.create_task(self._watch_readings(), name="chats-readings")

    async def stop_all(self) -> None:
        """End at once. Open answers go on after the next start."""
        main, self._main = self._main, None
        if main is None or self._executor is None or self._readings is None:
            return
        tasks = [main, self._readings, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        # Transactions that have begun are finished, and nothing new begins.
        await asyncio.to_thread(self._executor.shutdown, cancel_futures=True)

    # For the pages; these block

    def create(self, user_id: int, source_id: int | None = None) -> int:
        """A new chat, about a source or about none. `SourceNotFoundError`."""
        with self._database.write() as session:
            chat = self._new(session, user_id, source_id)
            session.add(chat)
        _log.info("chat_created", chat_id=chat.id, source_id=source_id)
        return chat.id

    def begin(self, user_id: int, source_id: int | None, text: str, once: str) -> int:
        """A new chat with its first message. ``once`` names the form: sent a second time, it is
        the same chat. `SourceNotFoundError`, `ChatInputError`."""
        text = _checked(text)
        with self._database.read() as session:
            draft = self._new(session, user_id, source_id)
            more = {"facts": self._facts(session, draft), **_subject(session, draft)}
        query = (
            select(Chat.id)
            .join(ChatMessage, ChatMessage.chat_id == Chat.id)
            .where(Chat.user_id == user_id, ChatMessage.once == once)
        )
        with self._database.write() as session:
            if once and (known := session.scalar(query.limit(1))) is not None:
                return known
            chat = self._new(session, user_id, source_id)
            session.add(chat)
            session.flush()
            self._say(session, chat, text, more, once)
        _log.info("chat_created", chat_id=chat.id, source_id=source_id)
        _log.info("chat_asked", chat_id=chat.id, characters=len(text))
        self._ring()
        return chat.id

    def _new(self, session: Session, user_id: int, source_id: int | None) -> Chat:
        now = self._now()
        source = None if source_id is None else session.get(Source, source_id)
        if source_id is not None and source is None:
            raise SourceNotFoundError
        return Chat(
            user_id=user_id,
            source_id=source_id,
            source_name=None if source is None else source.name,
            title="",
            state="idle",
            created_at=now,
            active_at=now,
        )

    def _say(
        self, session: Session, chat: Chat, text: str, more: Mapping[str, Any], once: str
    ) -> None:
        self._add(session, chat, "user", text, more, once=once)
        chat.title = chat.title or _title_of(text)
        chat.state, chat.tries = "working", 0

    def get(self, chat_id: int, user_id: int) -> ChatView:
        with self._database.read() as session:
            chat = _own(session, chat_id, user_id)
            shown, messages = _line(session, chat), _last(session, chat_id)
            reads = exists().where(Proposal.chat_id == chat_id, *_READS)
            is_reading = bool(session.scalar(select(reads)))
        cap = chat.cap or CAP
        at_cap = any(Decimal(one.more.get("cap", 0)) == cap for one in messages)
        waits, end = chat.waits_for or {}, _ended(messages)
        open_calls = pending(messages) if chat.state != "idle" else []
        return ChatView(
            **vars(shown),
            doing=_doing(open_calls[0]) if open_calls else None,
            waits=None if not waits else "judgement" if "judgement" in waits else "discovery",
            ended=None if end is None or chat.state != "idle" else end.more["code"],
            cap=cap,
            cap_reached=at_cap or (end is not None and end.more.get("reason") == "cap"),
            is_reading=is_reading,
            used=self._caller.used(chat_id=chat_id),
        )

    def find(self, chat_id: int, user_id: int) -> ChatLine | None:
        """None: there is no such chat of this user."""
        with self._database.read() as session:
            try:
                return _line(session, _own(session, chat_id, user_id))
            except ChatNotFoundError:
                return None

    def messages(
        self,
        chat_id: int,
        user_id: int,
        after: int = 0,
        *,
        before: int | None = None,
        most: int | None = None,
    ) -> Sequence[MessageView]:
        """Those with an id above ``after`` and below ``before``, in their order; of more than
        ``most`` the last ones."""
        query = select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.id > after)
        if before is not None:
            query = query.where(ChatMessage.id < before)
        with self._database.read() as session:
            _own(session, chat_id, user_id)
            rows = session.scalars(query.order_by(ChatMessage.id.desc()).limit(most)).all()
        return [_view(message_of(row)) for row in reversed(rows)]

    def pages(self, chat_id: int, user_id: int) -> Mapping[int, tuple[int, int]]:
        """What the numbers of pages stand for that the steps of this chat name: the ids of the
        source and of the page."""
        with self._database.read() as session:
            _own(session, chat_id, user_id)
            return Numbers(_messages(session, chat_id)).pages()

    def send(self, chat_id: int, user_id: int, text: str, once: str) -> None:
        """Say something. ``once`` names the form: sent a second time, it does nothing.
        `ChatInputError`; `ChatBusyError` while the chat answers."""
        text = _clean(text)
        with self._database.read() as session:
            chat = _own(session, chat_id, user_id)
            more = {"facts": self._facts(session, chat), **_subject(session, chat)}
        with self._database.write() as session:
            chat = _own(session, chat_id, user_id)
            query = select(ChatMessage.id).where(
                ChatMessage.chat_id == chat_id, ChatMessage.once == once
            )
            if session.scalar(query) is not None:
                return
            _checked(text)
            if chat.state != "idle":
                raise ChatBusyError
            self._say(session, chat, text, more, once)
        _log.info("chat_asked", chat_id=chat_id, characters=len(text))
        self._ring()

    def stop(self, chat_id: int, user_id: int) -> None:
        """End the answer. What is stored of it stays; without one nothing happens."""
        with self._database.write() as session:
            chat = _own(session, chat_id, user_id)
            if chat.state == "idle":
                return
            judgement_id = self._end(session, chat, "stopped")
        self._break_off(chat_id, judgement_id)

    def again(self, chat_id: int, user_id: int) -> None:
        """Go on with an answer that has no end (`ChatView.ended`). Else nothing happens."""
        with self._database.write() as session:
            chat = _own(session, chat_id, user_id)
            if chat.state != "idle" or _ended(_last(session, chat_id)) is None:
                return
            self._go_on(session, chat, "again")
        self._ring()

    def raise_cap(self, chat_id: int, user_id: int, seen: Decimal) -> None:
        """Allow one more `CAP`, and go on if the last answer has ended at the cap. ``seen``: the
        cap that the user has seen; if it is another one by now, nothing happens."""
        with self._database.write() as session:
            chat = _own(session, chat_id, user_id)
            cap = chat.cap or CAP
            if cap != seen:
                return
            chat.cap = cap + CAP
            end = _ended(_last(session, chat_id))
            goes_on = chat.state == "idle" and end is not None and end.more.get("reason") == "cap"
            if goes_on:
                self._go_on(session, chat, "cap_raised")
        _log.info("chat_cap_raised", chat_id=chat_id, cap=float(cap + CAP))
        self._ring()

    def follow_search(self, chat_id: int, user_id: int, source_id: int) -> None:
        """The user had the pages of the source of this chat looked for again. The chat waits for
        them and goes on by itself, as after the first search."""
        search = self._discoveries.latest(source_id)
        with self._database.write() as session:
            chat = _own(session, chat_id, user_id)
            if chat.state != "idle" or chat.source_id != source_id or search is None:
                return
            if search.state not in _SEARCHING:
                return
            chat.state, chat.tries, chat.waits_for = "waiting", 0, {"discovery": search.id}
        self._ring()

    def remove(self, chat_id: int, user_id: int) -> None:
        """Delete the chat with its messages and cards."""
        with self._database.write() as session:
            _own(session, chat_id, user_id)
            # Also one that the chat does not wait for: without it the card would be of the team.
            query = select(Judgement.id).where(
                Judgement.chat_id == chat_id, Judgement.state.in_(_JUDGING)
            )
            judgement_ids = session.scalars(query).all()
            session.execute(delete(Chat).where(Chat.id == chat_id))
        _log.info("chat_removed", chat_id=chat_id)
        self._break_off(chat_id, *judgement_ids)

    def note(self, proposal: ProposalView) -> None:
        """For `ProposalService.on_decided`: a card was confirmed, declined, or found to have
        expired. After a confirmation the chat goes on by itself, and after that of a new source
        it is about this one and waits for its pages."""
        state = proposal.state
        if proposal.chat_id is None or state not in ("accepted", "declined", "expired"):
            return
        more: dict[str, Any] = {"kind": proposal.kind, "proposal_id": proposal.id}
        is_source = state == "accepted" and proposal.kind == "source"
        search = None
        if state == "accepted" and proposal.kind in ("metadata", "settings", "set_change"):
            more |= self._renew_reading(proposal)
        if is_source and proposal.source_id is not None:
            search = self._discoveries.latest(proposal.source_id)
        with self._database.write() as session:
            chat = session.get(Chat, proposal.chat_id)
            if chat is None:
                return
            if state == "accepted":
                more |= {"figures": dict(proposal.figures), "link": proposal.link}
                if is_source:
                    _opens(session, chat, proposal.source_id)
                    if search is not None and search.state in _SEARCHING:
                        more["searches"] = True
                        chat.waits_for = (chat.waits_for or {}) | {"discovery": search.id}
                if proposal.kind in ("set", "set_change") and proposal.link:
                    numbers = Numbers(_messages(session, chat.id))
                    numbers.give("set", int(proposal.link.rpartition("/")[2]))
                    more["numbers"] = numbers.new
                if chat.state == "idle" and proposal.kind not in _SAY_IT_ALL:
                    chat.state, chat.tries = "working", 0
                if chat.waits_for:
                    chat.state = "waiting"
            elif proposal.problem is not None:
                more["problem"] = proposal.problem
            self._event(session, chat, cast(EventCode, f"proposal_{state}"), **more)
        self._ring()

    def _renew_reading(self, proposal: ProposalView) -> dict[str, Any]:
        """The open card about reading follows a change of the metadata or the settings, so the
        user does not have to ask for it again. For the event: which one, and what it says."""
        chat_id, source_id = proposal.chat_id, proposal.source_id
        if chat_id is not None and source_id is None:  # another set changes its sources, too
            with self._database.read() as session:
                chat = session.get(Chat, chat_id)
                source_id = None if chat is None else chat.source_id
        if chat_id is None or source_id is None:
            return {}
        found = self._proposals.open_reading(chat_id, source_id)
        if found is None:
            return {}
        card, before = found
        mark = self._proposals.reading_mark(source_id)
        reading = self._tools.reading(source_id, before)
        if reading is None or not self._proposals.renew_reading(card, reading, mark):
            return {}
        return {"renewed": card, "reading": reading_text(reading)}

    # What is written down

    def _add(
        self,
        session: Session,
        chat: Chat,
        role: Role,
        text: str,
        more: Mapping[str, Any] | None = None,
        **columns: Any,
    ) -> None:
        now = self._now()
        row = ChatMessage(chat_id=chat.id, role=role, content=content(text, more), at=now)
        for name, value in columns.items():
            setattr(row, name, value)
        session.add(row)
        session.flush()
        chat.active_at = now

    def _event(self, session: Session, chat: Chat, code: EventCode, **more: Any) -> None:
        self._add(session, chat, "event", "", {"code": code, **more})

    def _go_on(self, session: Session, chat: Chat, code: EventCode) -> None:
        self._event(session, chat, code)
        chat.state, chat.tries = "working", 0

    def _end(self, session: Session, chat: Chat, code: EventCode | None, **more: Any) -> int | None:
        """The answer is over before its end. Calls without a result get one, which every endpoint
        wants to see. Returns the judgement that nobody waits for any more."""
        judgement_id: int | None = (chat.waits_for or {}).get("judgement")
        for call in pending(_last(session, chat.id)):
            about: dict[str, Any] = {"tool": call.name}
            if judgement_id is not None:
                about["judgement_id"] = judgement_id
            self._add(session, chat, "tool", prompt.ABORTED, about, call_id=call.id)
        chat.state, chat.waits_for = "idle", None
        if code is not None:
            self._event(session, chat, code, **more)
        _log.info("chat_ended", chat_id=chat.id, why=code, reason=more.get("reason"))
        return judgement_id

    def _facts(self, session: Session, chat: Chat) -> str:
        """What the model should know at this moment. It stands in the message of the user and
        never changes, so everything before it stays the same for the cache."""
        user = session.get_one(User, chat.user_id)
        language = {"de": "German", "en": "English"}.get(user.language or "", "as they write")
        lines = [
            f"Today: {self._now():%Y-%m-%d}",
            f"Language of the user: {language}",
            f"The user is {'an admin' if user.role == 'admin' else 'no admin'}",
        ]
        if chat.source_id is not None:
            card = self._sources.card(chat.source_id)
            lines += [
                f"This chat is about the source <data>{prompt.line(card.source.name)}</data>",
                f"It has {card.found} pages, {card.selected} selected, {card.read} read, "
                f"{card.failed} failed",
            ]
        elif chat.source_name is not None:
            name = prompt.line(chat.source_name)
            lines.append(f"The source of this chat was removed: <data>{name}</data>")
        else:
            lines.append("This chat is about no source yet")
        return "\n".join(lines)

    # All chats

    def _ring(self) -> None:
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    def _break_off(self, chat_id: int, *judgement_ids: int | None) -> None:
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._cancel, chat_id)
        for judgement_id in judgement_ids:
            if judgement_id is not None:
                self._cancel_judgement(judgement_id)

    def _cancel_judgement(self, judgement_id: int) -> None:
        with contextlib.suppress(JudgementNotFoundError):  # it has gone with its source
            self._selection.cancel(judgement_id)

    def _cancel(self, chat_id: int) -> None:
        if (task := self._tasks.get(chat_id)) is not None:
            task.cancel()

    async def _in_thread[T](self, function: Callable[[], T]) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(self._executor, function)

    async def _supervise(self) -> None:
        """A task for every chat that owes an answer."""
        is_new = True
        while True:
            try:
                if is_new:
                    await self._in_thread(self._after_start)
                    is_new = False
                chats = await self._in_thread(self._open_chats)
            except Exception as error:  # such as a lock of the database
                _log.error("chats_not_read", **place_of(error))
                await self._sleep(_TRY_AGAIN)
                continue
            for chat_id in chats:
                if chat_id not in self._tasks:
                    task = asyncio.create_task(self._answer_safely(chat_id), name=f"chat-{chat_id}")
                    self._tasks[chat_id] = task
                    task.add_done_callback(partial(self._ended_task, chat_id))
            await self._alarm.wait_until(None)

    def _ended_task(self, chat_id: int, _: asyncio.Task[None]) -> None:
        del self._tasks[chat_id]
        self._alarm.ring()  # the user may have sent something in this very moment

    def _open_chats(self) -> Sequence[int]:
        with self._database.read() as session:
            query = select(Chat.id).where(Chat.state != "idle").order_by(Chat.id)
            return session.scalars(query).all()

    def _after_start(self) -> None:
        """An answer that never gets to its end may be the reason why the process ends."""
        with self._database.write() as session:
            session.execute(
                update(Chat).where(Chat.state == "working").values(tries=Chat.tries + 1),
                execution_options={"synchronize_session": False},
            )
            query = select(Chat).where(Chat.state == "working", Chat.tries > _STARTS)
            for chat in session.scalars(query).all():
                self._end(session, chat, "interrupted")

    # What the cards of the chats have read

    async def _watch_readings(self) -> None:
        while True:
            try:
                await self._in_thread(self.tell_readings)
            except Exception as error:  # such as a lock of the database
                _log.error("readings_not_told", **place_of(error))
            await self._sleep(_LOOK_AT_READINGS)

    def tell_readings(self) -> None:
        """Tell the chats what has been read to its end."""
        query = select(Proposal).where(Proposal.chat_id.is_not(None), *_READS)
        with self._database.read() as session:
            begun = session.scalars(query).all()
        for card in begun:
            reads, options = (card.result or {})["reads"], (card.result or {}).get("file")
            what: Literal["run", "update"] = "run" if "run" in reads else "update"
            end = self._end_of_run(reads["run"]) if what == "run" else self._end_of_update(reads)
            if end is None:
                continue
            source_id, by, export_id = card.source_id, card.decided_by, None
            file = cast(ExportFormat | None, card.payload.get("file"))
            has_read = end and end["state"] != "failed" and (what == "update" or end["read"])
            if file and has_read and options and source_id is not None and by is not None:
                if what == "run" and self._is_described(reads["run"]):
                    continue  # the AI still fills what the file is to hold
                export_id = self._proposals.order_file(source_id, file, options, by)
            with self._database.write() as session:
                row = session.get(Proposal, card.id)
                chat = None if row is None else session.get(Chat, row.chat_id)
                result = {} if row is None else dict(row.result or {})
                if row is None or chat is None or result.pop("reads", None) is None:
                    continue
                result.pop("file", None)
                row.result = result
                if not end or row.source_id is None:
                    continue  # it has gone with its source
                more = {"what": what, "source_id": row.source_id, **end}
                if file:
                    more["file"] = file
                if file and has_read:
                    more["proposal_id"] = self._proposals.add_file(
                        *(session, file, export_id),
                        source_id=row.source_id,
                        chat_id=chat.id,
                        by=row.decided_by,
                    )
                    more["is_made"] = export_id is not None
                self._event(session, chat, "reading_over", **more)

    def _is_described(self, run_id: int) -> bool:
        """Whether an AI is asked about the pages of this run, now or once a user has it go on.
        For anything else that it waits for nobody knows how long that takes."""
        is_asked = LlmJob.reason.in_(("user", "filling"))
        query = select(LlmJob.id).where(
            LlmJob.run_id == run_id, or_(LlmJob.state == "active", is_asked)
        )
        with self._database.read() as session:
            return session.scalar(query.limit(1)) is not None

    def _end_of_run(self, run_id: int) -> dict[str, Any] | None:
        """For the event; empty: it is not there any more. None: it is not over."""
        runs = self._queue.runs(run_id=run_id)
        if not runs:
            return {}
        if runs[0].state in ("active", "paused"):
            return None
        counts = runs[0].counts
        return {
            "state": "cancelled" if runs[0].state == "cancelled" else "done",
            "read": counts["done"] + counts["partial"],
            "failed": counts["failed"],
        }

    def _end_of_update(self, reads: Mapping[str, int]) -> dict[str, Any] | None:
        """As `_end_of_run`."""
        try:
            view = self._updates.get(reads["update"])
        except UpdateNotFoundError:
            return {}
        if view.state in OPEN:
            return None
        read = None if view.run_id is None else self._end_of_run(view.run_id)
        return {
            **{"state": view.state, "error": view.error_code},
            "read": (read or {}).get("read", 0),
            "failed": view.figures.failed,
            "figures": asdict(view.figures),
        }

    # One answer

    async def _answer_safely(self, chat_id: int) -> None:
        try:
            await self._answer(chat_id)
        except _OverError:
            return
        except AskError as error:
            await self._give_up(chat_id, "ask_error", reason=error.reason)
        except Exception as error:
            _log.error("chat_failed", chat_id=chat_id, **place_of(error))
            if disk.is_full_error(error) and not self._caller.has_room():
                await self._sleep(_TRY_AGAIN)
                return  # the supervisor begins it once more
            await self._give_up(chat_id, "interrupted")

    async def _give_up(self, chat_id: int, code: EventCode, **more: Any) -> None:
        def end() -> None:
            with self._database.write() as session:
                chat = session.get(Chat, chat_id)
                if chat is not None and chat.state != "idle":
                    self._end(session, chat, code, **more)

        try:
            await self._in_thread(end)
        except Exception as error:  # the supervisor begins it once more
            _log.error("chat_not_ended", chat_id=chat_id, **place_of(error))
            await self._sleep(_TRY_AGAIN)

    async def _answer(self, chat_id: int) -> None:
        limit, is_second = dialog.HISTORY, False
        while True:
            if await self._in_thread(partial(self._waits, chat_id)):
                await self._sleep(_LOOK_EVERY)
                continue
            look = await self._in_thread(partial(self._look, chat_id))
            context = look.context
            is_full = look.tools >= MOST_TOOLS
            calls = pending(context.messages)
            if calls and not is_full:
                await self._carry_out(look, calls[0])
                continue
            if is_full or look.calls >= MOST_CALLS:
                await self._in_thread(partial(self._stop_at_limit, look))
                return
            try:
                answer = await self._ask(look, limit, is_second=is_second)
            except AskError as error:
                if error.reason != "too_large" or limit < dialog.HISTORY:
                    raise
                limit //= 2
                continue
            if answer is None:
                if is_second:
                    raise AskError("server")  # an endpoint whose answers nobody can read
                is_second = True
                continue
            is_second = False
            if await self._in_thread(partial(self._store_answer, look, answer)):
                return

    def _look(self, chat_id: int) -> _Look:
        with self._database.read() as session:
            chat = session.get(Chat, chat_id)
            if chat is None or chat.state == "idle":
                raise _OverError
            user = session.get_one(User, chat.user_id)
            messages = _messages(session, chat_id)
        begin = max(
            (
                number
                for number, one in enumerate(messages)
                if one.role == "user" or one.more.get("code") in _GOES_ON | {"proposal_accepted"}
            ),
            default=0,
        )
        turn = messages[begin:]
        results = [one for one in turn if one.role == "tool"]
        finished = {one.call_id for one in results}
        return _Look(
            Context(
                chat_id=chat_id,
                user_id=user.id,
                is_admin=user.role == "admin",
                language="en" if user.language == "en" else "de",
                source_id=chat.source_id,
                messages=messages,
                used=Counter(str(one.more.get("tool")) for one in results),
            ),
            barrier=_barrier(messages),
            last_id=messages[-1].id if messages else 0,
            calls=sum(one.role == "assistant" for one in turn),
            tools=len(results),
            has_misfit=any(one.more.get("misfit") for one in results),
            done=[call for one in turn for call in one.calls if call.id in finished],
            cap=chat.cap or CAP,
        )

    def _still(self, session: Session, look: _Look) -> Chat:
        """The chat, if it is still at the answer of this look. The user may have stopped it and
        begun another one while a call was open."""
        chat = session.get(Chat, look.context.chat_id)
        if chat is None or chat.state == "idle":
            raise _OverError
        if _barrier(_last(session, chat.id)) != look.barrier:
            raise _OverError
        return chat

    def _stop_at_limit(self, look: _Look) -> None:
        with self._database.write() as session:
            self._end(session, self._still(session, look), "limit")

    # The model

    async def _ask(self, look: _Look, limit: int, *, is_second: bool) -> Answer | None:
        """The next step of the model; None: it is no use. An endpoint that does not know tools is
        asked in the other way, and that is remembered."""
        state = await self._in_thread(self._caller.state)
        way: Way = "steps" if state.tools == "steps" else "native"
        try:
            answer = await self._ask_by(way, look, limit, state.mode == "schema", is_second)
        except AskError as error:
            is_about_tools = error.about == "tools"
            # Some servers do not say what they do not know.
            is_open = state.tools is None and error.reason == "bad_request" and not error.about
            if way == "steps" or not (is_about_tools or is_open):
                raise
            if is_about_tools:
                await self._in_thread(partial(self._caller.note_tools, "steps"))
            answer = await self._ask_by("steps", look, limit, state.mode == "schema", is_second)
            if not is_about_tools:
                await self._in_thread(partial(self._caller.note_tools, "steps"))
            return answer
        if way == "native" and state.tools is None and answer is not None and answer.calls:
            await self._in_thread(partial(self._caller.note_tools, "native"))
        return answer

    async def _ask_by(
        self, way: Way, look: _Look, limit: int, strict: bool, is_second: bool
    ) -> Answer | None:
        context = look.context
        request = dialog.request(context.messages, way, strict=strict, limit=limit)
        messages = list(request.messages)
        if is_second and way == "steps":
            messages.append({"role": "user", "content": dialog.REPAIR})
        done = await self._caller.ask(
            messages,
            request.schema,
            purpose="chat",
            max_tokens=MAX_ANSWER,
            tools=request.tools,
            chat_id=context.chat_id,
            source_id=context.source_id,
            cap=cap_of(look.cap),
        )
        if way == "steps":
            return dialog.read_step(done.text)
        calls = tuple(Call("", one.name, one.arguments) for one in done.tool_calls)
        text = dialog.without_thoughts(done.text)
        return Answer(text, calls) if text or calls else None

    def _store_answer(self, look: _Look, answer: Answer) -> bool:
        """Returns whether this was the end."""
        # An id of ours, since some servers use the same ones again, and in the form that all take.
        calls = [
            {
                "id": uuid4().hex[:9],
                "name": dialog.plain_name(one.name),
                "arguments": one.arguments[:_MAX_ARGUMENTS],
            }
            for one in answer.calls
        ]
        with self._database.write() as session:
            chat = self._still(session, look)
            # What the user has confirmed while the model was writing is still to be answered.
            query = select(ChatMessage).where(
                ChatMessage.chat_id == chat.id, ChatMessage.id > look.last_id
            )
            news = [message_of(row) for row in session.scalars(query)]
            seen = {"saw": look.last_id}
            self._add(session, chat, "assistant", answer.text, seen, calls=calls or None)
            goes_on = any(one.more.get("code") == "proposal_accepted" for one in news)
            is_over = not (calls or goes_on or chat.waits_for)
            if is_over:
                chat.state = "idle"
        if is_over:
            _log.info(
                "chat_answered",
                chat_id=look.context.chat_id,
                calls=look.calls + 1,
                tools=look.tools,
            )
        return is_over

    # The tools

    async def _carry_out(self, look: _Look, call: Call) -> None:
        if sum(dialog.same_call(call, one) for one in look.done) >= _REPEATS:
            result = Result(prompt.REPEATED)
        else:
            result = await self._tools.run(call.name, call.arguments, look.context, self._in_thread)
        with contextlib.suppress(_ChangedError):
            await self._in_thread(partial(self._store_result, look, call, result))

    def _store_result(self, look: _Look, call: Call, result: Result) -> None:
        chat_id = look.context.chat_id
        about: dict[str, Any] = {"tool": call.name}
        if result.is_misfit:
            about["misfit"] = True
            if look.has_misfit:
                text = "This did not fit again. Do not try it again; tell the user in words."
                result = replace(result, text=text)
        with self._database.write() as session:
            chat = self._still(session, look)
            about |= _subject(session, chat)
            if result.judgement_id is not None:
                waits = {"judgement": result.judgement_id, "call_id": call.id}
                chat.waits_for = (chat.waits_for or {}) | waits
                chat.state = "waiting"
            else:
                if result.numbers:
                    query = select(ChatMessage).where(
                        ChatMessage.chat_id == chat_id, ChatMessage.id > look.last_id
                    )
                    if any("numbers" in message_of(row).more for row in session.scalars(query)):
                        raise _ChangedError
                    about["numbers"] = result.numbers
                if result.card is not None:
                    result = self._propose(session, chat, look, result, about)
                if result.opens is not None:
                    _opens(session, chat, result.opens)
                self._add(session, chat, "tool", result.whole(), about, call_id=call.id)
        name = call.name if call.name in BY_NAME else "unknown"
        _log.info("chat_tool", chat_id=chat_id, tool=name, proposal_id=about.get("proposal_id"))

    def _propose(
        self, session: Session, chat: Chat, look: _Look, result: Result, about: dict[str, Any]
    ) -> Result:
        """Store the card in the transaction that stores the result, so it is there once."""
        card = result.card
        assert card is not None  # noqa: S101 - as the caller has seen
        try:
            about["proposal_id"] = self._proposals.add(
                session,
                card.kind,
                card.payload,
                source_id=card.source_id,
                by=look.context.user_id,
                chat_id=chat.id,
            )
        except Exception as error:
            if (text := problem_of(error)) is None:
                raise
            return Result(text)  # it is checked before anything is stored
        if result.foreign_address:
            about["foreign_address"] = True
        return result

    # What a chat waits for

    def _waits(self, chat_id: int) -> bool:
        """Whether it still waits. What is over is noted, for the model to go on with."""
        with self._database.read() as session:
            chat = session.get(Chat, chat_id)
            if chat is None or chat.state == "idle":
                raise _OverError
            user = session.get(User, chat.user_id)
            is_active = user is not None and user.active
            waits = dict(chat.waits_for or {})
            judging = None
            if "judgement" in waits:
                judging = session.scalar(
                    select(Judgement.state).where(Judgement.id == waits["judgement"])
                )
        if not is_active:
            self._leave(chat_id)
            raise _OverError
        if not waits:
            return False
        if judging in _JUDGING:
            return True
        search = None
        if "discovery" in waits:
            search = self._discoveries.get(waits["discovery"])
            if search is not None and search.state in _SEARCHING:
                return True
        text, about = "", dict[str, Any]()
        if "judgement" in waits:
            text, about = self._judged(waits["judgement"], judging, chat.user_id)
        with self._database.write() as session:
            chat = session.get(Chat, chat_id)
            if chat is None or chat.state == "idle" or chat.waits_for != waits:
                return False  # the next look tells what has happened
            if "judgement" in waits:
                self._add(session, chat, "tool", text, about, call_id=waits["call_id"])
            if search is not None:
                more = {"state": search.state, "found": search.found, "error": search.error_code}
                limits = [one for one in search.warnings if one in SEARCH_LIMITS]
                source = session.get(Source, search.source_id)
                order = {} if source is None else source.search or {}
                more["is_selected"] = order.get("take") == "all"
                self._event(session, chat, "search_over", **more, limits=limits)
            elif "discovery" in waits:
                self._event(session, chat, "source_removed")
            chat.state, chat.waits_for = "working", None
        return False

    def _leave(self, chat_id: int) -> None:
        """The user was switched off, so nothing more happens in this name."""
        with self._database.write() as session:
            chat = session.get(Chat, chat_id)
            judgement_id = None if chat is None else self._end(session, chat, None)
        if judgement_id is not None:
            self._cancel_judgement(judgement_id)

    def _judged(
        self, judgement_id: int, state: str | None, user_id: int
    ) -> tuple[str, dict[str, Any]]:
        """What came of a judgement, for the model and for the message."""
        about: dict[str, Any] = {"tool": "suggest_selection", "judgement_id": judgement_id}
        try:
            judged = self._selection.get(judgement_id)
        except JudgementNotFoundError:
            return "The source was removed, so there is no card.", about
        if state != "done" or judged.proposal_id is None:
            why = {
                "cancelled": "It was stopped.",
                "done": "There was no page to judge, or none that does not belong there.",
            }.get(state or "", f"Reason: {judged.reason}.")
            return f"There is no card with a selection. {why}", about
        try:
            view = self._proposals.get(judged.proposal_id, user_id)
        except ProposalNotFoundError:
            return "The card with the selection is not there any more.", about
        about["proposal_id"] = view.id
        assert isinstance(view.payload, Selection)  # noqa: S101 - by its kind
        return _selection_text(view.payload), about

    # The last method: inside of the class its name hides the type.
    def list(self, user_id: int, source_id: int | None = None, page: int = 1) -> ChatPage:
        """The chats of this user, or those about a source, the last one that was used first. A
        ``page`` beyond the last one is the last."""
        wanted = [Chat.user_id == user_id]
        if source_id is not None:
            wanted.append(Chat.source_id == source_id)
        with self._database.read() as session:
            total = session.scalar(select(func.count()).select_from(Chat).where(*wanted)) or 0
            pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
            page = min(max(page, 1), pages)
            query = (
                select(Chat, func.coalesce(Source.name, Chat.source_name))
                .outerjoin(Source, Source.id == Chat.source_id)
                .where(*wanted)
                .order_by(Chat.active_at.desc(), Chat.id.desc())
                .limit(PAGE_SIZE)
                .offset((page - 1) * PAGE_SIZE)
            )
            items = [_as_line(*row) for row in session.execute(query)]
        return ChatPage(items, total, page, pages)


# What is read


def _own(session: Session, chat_id: int, user_id: int) -> Chat:
    chat = session.scalar(select(Chat).where(Chat.id == chat_id, Chat.user_id == user_id))
    if chat is None:
        raise ChatNotFoundError
    return chat


def _messages(session: Session, chat_id: int) -> list[Message]:
    query = select(ChatMessage).where(ChatMessage.chat_id == chat_id).order_by(ChatMessage.id)
    return [message_of(row) for row in session.scalars(query)]


def _last(session: Session, chat_id: int) -> list[Message]:
    """The last message of the user and all that came after it."""
    begin = (
        select(func.max(ChatMessage.id))
        .where(ChatMessage.chat_id == chat_id, ChatMessage.role == "user")
        .scalar_subquery()
    )
    query = (
        select(ChatMessage)
        .where(ChatMessage.chat_id == chat_id, ChatMessage.id >= func.coalesce(begin, 0))
        .order_by(ChatMessage.id)
    )
    return [message_of(row) for row in session.scalars(query)]


def _barrier(messages: Sequence[Message]) -> int:
    """Where the present answer begins: another one, once the user has sent something, stopped the
    answer or wanted it to go on."""
    codes = _ENDS | _GOES_ON
    found = (
        one.id for one in reversed(messages) if one.role == "user" or one.more.get("code") in codes
    )
    return next(found, 0)


def _ended(messages: Sequence[Message]) -> Message | None:
    """The event that has broken off the last answer, unless something came after it."""
    for one in reversed(messages):
        if one.more.get("code") in _ENDS:
            return one
        if one.role != "event" or one.more["code"] in ("proposal_accepted", *_GOES_ON):
            return None
    return None


def _subject(session: Session, chat: Chat) -> dict[str, Any]:
    """What a message keeps about the source whose texts it may have; see `Toolbox._has_contract`.
    The agreement itself, too, since the source may be removed."""
    if chat.source_id is None:
        return {}
    source = session.get(Source, chat.source_id)
    is_contract = source is not None and source.contract
    return {"source_id": chat.source_id} | ({"contract": True} if is_contract else {})


def _opens(session: Session, chat: Chat, source_id: int | None) -> None:
    source = None if source_id is None else session.get(Source, source_id)
    if source is not None:
        chat.source_id, chat.source_name = source.id, source.name


def _checked(text: str) -> str:
    """`_clean`, or `ChatInputError`."""
    text = _clean(text)
    if not text:
        raise ChatInputError("empty")
    if len(text) > MAX_MESSAGE:
        raise ChatInputError("too_long")
    return text


def _clean(text: str) -> str:
    """Without half characters, which JSON can carry and the database cannot."""
    return text.replace("\r\n", "\n").strip().encode("utf-8", "replace").decode()


# What is shown


def _line(session: Session, chat: Chat) -> ChatLine:
    source = None if chat.source_id is None else session.get(Source, chat.source_id)
    return _as_line(chat, chat.source_name if source is None else source.name)


def _as_line(chat: Chat, source_name: str | None) -> ChatLine:
    return ChatLine(
        id=chat.id,
        title=chat.title,
        source_id=chat.source_id,
        source_name=source_name,
        state=cast(ChatRunState, chat.state),
        created_at=chat.created_at,
        active_at=chat.active_at,
    )


def _doing(call: Call) -> Doing:
    return Doing(call.name, dialog.arguments_of(call))


def _view(message: Message) -> MessageView:
    more = dict(message.more)
    if message.role == "event":
        code = more.pop("code")
        more.pop("numbers", None)
        return MessageView(
            *(message.id, message.role, "", message.at),
            proposal_id=more.get("proposal_id") if code in _WITH_CARD else None,
            event=code,
            values=more,
        )
    return MessageView(
        id=message.id,
        role=message.role,
        text="" if message.role == "tool" else message.text,
        at=message.at,
        steps=[_doing(one) for one in message.calls],
        tool=more.get("tool"),
        proposal_id=more.get("proposal_id"),
        foreign_address=more.get("foreign_address", False),
    )


def _selection_text(selection: Selection) -> str:
    """The card with a selection, for the model."""
    pages = Counter[str]()
    for one in selection.lines:
        pages += _counts(one)
    text = (
        "The user sees a card with the selection now. As it stands, it takes "
        f"{pages['take']} pages, leaves {pages['leave']} out, and {pages['ask']} wait for a "
        "decision of the user, who can change every line."
    )
    if unseen := sum(
        one.pages - len(one.singles) for one in selection.lines if one.note == "limit"
    ):
        text += (
            f" The judging has ended at its limit before it had looked at {unseen} pages. The user "
            "can have it go on."
        )
    if untried := sum(one.pages for one in selection.lines if one.note == "untried"):
        text += (
            f" Of {untried} pages the harvester wanted to read examples and had no turn, since "
            "other pages were read. That says nothing about the website. The user can have the "
            "judging go on with a button."
        )
    names = {"take": "take", "leave": "leave out", "ask": "the user decides"}
    lines = [
        f"- {prompt.line(one.node or 'single pages', 120)}"
        f"{f' ({prompt.line(one.origin, 60)})' if one.origin else ''} | {one.pages} pages | "
        f"{_choice_text(one, names)} | {prompt.line(one.reason, 120)}"
        for one in sorted(selection.lines, key=lambda one: -one.pages)[:_MOST_LINES]
    ]
    return (
        f"{text} Its largest lines:\n<data>\n" + "\n".join(lines) + "\n</data>" if lines else text
    )


def _counts(line: Line) -> Counter[str]:
    """Its pages by what becomes of them: the single ones that are decided, the others as the line
    says."""
    counts = Counter(
        "take" if one.take else "leave" for one in line.singles if one.take is not None
    )
    counts[line.choice if line.is_rule else "ask"] += line.pages - counts.total()
    return counts


def _choice_text(line: Line, names: Mapping[str, str]) -> str:
    counts = _counts(line)
    found = [f"{names[key]}: {counts[key]}" for key in names if counts[key]]
    return ", ".join(found) if len(found) > 1 else names[line.choice]

"""One paid call for the chat, the selection or rules, with the profile that is chosen for them.

    caller = Caller(database, profiles, now)
    cap = Cap(Decimal("0.25"), 500_000, 40)
    answer = await caller.ask(
        messages, schema, purpose="selection", max_tokens=1500, judgement_id=7, cap=cap
    )

A call that could cost more than is left of the cap is not made; what the open calls could cost
counts, too. Trouble that passes is waited out for some seconds, a full disk to its end. Everything
that was paid is booked in `LlmUsage` before the answer is given out, also an answer that is no
use.

One instance serves one event loop. The other methods block.
"""

import asyncio
import contextlib
import threading
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from harvester import disk
from harvester.chat.models import Chat
from harvester.db import Database, is_locked
from harvester.llm.client import (
    ChatMessage,
    Completion,
    LlmClient,
    Mode,
    Profile,
    ToolUse,
    Usage,
    about_tokens,
    cost,
    paid_for,
)
from harvester.llm.errors import AskError, AskReason, ChatProblem, LlmError
from harvester.llm.metrics import count_call
from harvester.llm.models import LlmProfile, LlmUsage
from harvester.llm.profiles import ProfileService, host_of
from harvester.queue.timing import Sleep
from harvester.rules.models import RuleJob
from harvester.selection.models import Judgement
from harvester.sources.models import Source

type Purpose = Literal["chat", "selection", "rules"]

AT_ONCE: Final = 4  # calls with one profile
_AGAIN_AFTER: Final = 2.0  # seconds, once, after an error of the endpoint
_PASSES: Final = frozenset({"server", "timeout", "unreachable"})
_RESTS: Final = 2  # after a 429
_LONGEST_REST: Final = 20.0  # seconds
_ROOM_AGAIN: Final = 10.0  # while the disk is full or the database locked
_FIRST_REST: Final = 5.0  # without a time from the endpoint; it doubles

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Cap:
    """What a judgement, a job for rules or a chat may use in all."""

    usd: Decimal
    tokens: int  # takes the place of ``usd`` for a profile without prices
    calls: int | None  # None: any number


@dataclass(frozen=True)
class Used:
    calls: int
    tokens: int  # read and written
    cost: Decimal  # USD, of the calls that had prices


@dataclass(frozen=True)
class ChatState:
    """Whether the chat and the selection have a model to ask."""

    problem: ChatProblem | None  # None: they have
    host: str | None = None  # where the texts go; the next ones, too, only without a problem
    profile_id: int | None = None
    has_prices: bool = False
    mode: Mode | None = None  # None: not checked
    tools: ToolUse | None = None  # None: not known, so the native way is tried first

    @property
    def ready(self) -> bool:
        return self.problem is None


@dataclass
class _Call:
    """An open call: who pays for it, and the most that it can use."""

    profile: Profile
    purpose: Purpose
    chat_id: int | None
    judgement_id: int | None
    rule_job_id: int | None
    source_id: int | None
    tokens: int
    cost: Decimal
    is_over: bool = False


class Caller:
    def __init__(
        self,
        database: Database,
        profiles: ProfileService,
        now: Callable[[], datetime],
        client_factory: Callable[[Profile], LlmClient] = LlmClient,
        *,
        sleep: Sleep = asyncio.sleep,
        has_room: disk.HasRoom = lambda: True,
    ) -> None:
        self.has_room = has_room  # to store the answers
        self._database = database
        self._profiles = profiles
        self._now = now
        self._client = client_factory
        self._sleep = sleep
        self._lanes: defaultdict[int, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(AT_ONCE)
        )
        # Held from the look at what was used to the reservation, and while booking, so that no
        # call is counted twice or not at all. Only threads wait for it, never the event loop.
        self._booking = threading.Lock()
        self._open: list[_Call] = []
        self._tools: dict[tuple[int, str, str], ToolUse] = {}  # of profiles that were not checked

    # For the pages; these block

    def state(self) -> ChatState:
        with self._database.read() as session:
            found = self._profiles.chat(session)
        if not isinstance(found, Profile):
            return ChatState(found)
        return ChatState(
            None,
            host=host_of(found.base_url),
            profile_id=found.id,
            has_prices=_has_prices(found),
            mode=found.mode,
            tools=found.tools or self._tools.get(_key(found)),
        )

    def used(
        self,
        *,
        chat_id: int | None = None,
        judgement_id: int | None = None,
        rule_job_id: int | None = None,
    ) -> Used:
        """By a chat, with the judgements that were made for it, by a judgement, or by a job for
        rules."""
        if chat_id is None and judgement_id is None and rule_job_id is None:
            raise ValueError("used by whom: a chat, a judgement or a job for rules?")
        with self._database.read() as session:
            return _used(session, chat_id, judgement_id, rule_job_id)

    def price(self, usage: Usage) -> Decimal | None:
        """What such calls would cost, in USD. None: without a profile, or it has no prices."""
        with self._database.read() as session:
            found = self._profiles.chat(session)
        return cost(usage, found) if isinstance(found, Profile) else None

    def note_tools(self, tools: ToolUse) -> None:
        """Remember what a call has shown about the profile for the chat: "steps" after an
        `AskError` about "tools"."""
        with self._database.read() as session:
            found = self._profiles.chat(session)
        if isinstance(found, Profile):
            self._tools[_key(found)] = tools
            if self._profiles.note_tools(found, tools):
                del self._tools[_key(found)]  # a later check may find something else

    # The call

    async def ask(
        self,
        messages: Sequence[ChatMessage],
        schema: Mapping[str, Any] | None,
        *,
        purpose: Purpose,
        max_tokens: int,
        tools: Sequence[Mapping[str, Any]] | None = None,
        chat_id: int | None = None,
        judgement_id: int | None = None,
        rule_job_id: int | None = None,
        source_id: int | None = None,
        cap: Cap,
        chat_cap: Cap | None = None,
    ) -> Completion:
        """An answer, or `AskError`. The ``cap`` is that of the judgement or of the job for
        rules, if there is one, else that of the chat. A judgement that was begun in a chat has
        ``chat_cap``, too, so it cannot carry the chat past this one. ``source_id`` is only for the
        statistics."""
        if chat_id is None and judgement_id is None and rule_job_id is None:
            raise ValueError("somebody has to have the cap: a chat, a judgement or a job")
        while not await asyncio.to_thread(self.has_room):
            await self._sleep(_ROOM_AGAIN)  # an answer that is lost would be paid twice
        async with self._place() as profile:
            size = about_tokens(messages, schema, tools)
            # What is written to the cache costs more than what is only read.
            most = Usage(input=size, written=size, output=max_tokens)
            call = _Call(
                *(profile, purpose, chat_id, judgement_id, rule_job_id, source_id),
                tokens=size + max_tokens,
                cost=cost(most, profile) or Decimal(0),
            )
            try:
                await asyncio.to_thread(self._reserve, call, cap, chat_cap)
                return await self._ask(call, messages, schema, max_tokens, tools)
            finally:
                call.is_over = True

    @contextlib.asynccontextmanager
    async def _place(self) -> AsyncIterator[Profile]:
        """One of the places of the profile that is chosen once it is free: meanwhile an admin may
        have switched off the one of before, or chosen another one."""
        profile = await asyncio.to_thread(self._profile)
        while True:
            async with self._lanes[profile.id]:
                chosen = await asyncio.to_thread(self._profile)
                if chosen.id == profile.id:
                    yield chosen
                    return
            profile = chosen

    async def _ask(
        self,
        call: _Call,
        messages: Sequence[ChatMessage],
        schema: Mapping[str, Any] | None,
        max_tokens: int,
        tools: Sequence[Mapping[str, Any]] | None,
    ) -> Completion:
        failures = rests = 0
        async with self._client(call.profile) as client:
            while True:
                began = time.monotonic()
                answer: Completion | None = None
                error: LlmError | None = None
                try:
                    answer = await client.complete(
                        messages, schema, max_tokens=max_tokens, tools=tools
                    )
                except LlmError as raised:
                    error = raised
                done = answer or error
                assert done is not None  # noqa: S101 - one of the two is there
                usage = paid_for(done, messages, schema, max_tokens, tools)
                price = None if usage is None else cost(usage, call.profile)
                count_call(error.kind if error else "done", usage, price)
                _log.info(
                    "llm_asked",
                    **{"purpose": call.purpose, "chat_id": call.chat_id},
                    **{"judgement_id": call.judgement_id, "source_id": call.source_id},
                    rule_job_id=call.rule_job_id,
                    result=error.kind if error else "done",
                    status=error.status if error else None,
                    duration_ms=round((time.monotonic() - began) * 1000),
                )
                if usage is not None:
                    # To its end, also when nobody waits for the answer any more: it is paid.
                    await asyncio.shield(asyncio.create_task(self._book_surely(call, usage, price)))
                if answer is not None:
                    return answer
                assert error is not None  # noqa: S101 - as above
                if error.kind in _PASSES and not failures:
                    failures += 1
                    await self._sleep(_AGAIN_AFTER)
                elif error.kind == "rate_limit" and rests < _RESTS:
                    rest = (
                        _FIRST_REST * 2**rests if error.retry_after is None else error.retry_after
                    )
                    rests += 1
                    await self._sleep(min(rest, _LONGEST_REST))
                else:
                    reason: AskReason = "too_large" if error.too_large else error.kind
                    raise AskError(reason, error.about)
                # The texts must not go to a host that is not the chosen one any more.
                chosen = await asyncio.to_thread(self._profile)
                if (_key(chosen), chosen.key) != (_key(call.profile), call.profile.key):
                    raise AskError(error.kind)

    def _profile(self) -> Profile:
        with self._database.read() as session:
            found = self._profiles.chat(session)
        if not isinstance(found, Profile):
            raise AskError(found)
        return found

    def _reserve(self, call: _Call, cap: Cap, chat_cap: Cap | None) -> None:
        with self._booking:
            self._open = [one for one in self._open if not one.is_over]
            with self._database.read() as session:
                if call.judgement_id is None and call.rule_job_id is None:
                    chat_cap = cap
                else:
                    mine = call.judgement_id, call.rule_job_id
                    used = _used(session, None, *mine)
                    others = [
                        one for one in self._open if (one.judgement_id, one.rule_job_id) == mine
                    ]
                    _check(cap, used, others, call)
                if chat_cap is not None and call.chat_id is not None:
                    # With those of its judgements.
                    used = _used(session, call.chat_id)
                    others = [one for one in self._open if one.chat_id == call.chat_id]
                    try:
                        _check(chat_cap, used, others, call)
                    except AskError as error:
                        raise AskError(error.reason, is_of_chat=True) from None
            self._open.append(call)

    async def _book_surely(self, call: _Call, usage: Usage, price: Decimal | None) -> None:
        """As soon as there is room and nobody else holds the database, for it is paid."""
        while True:
            try:
                await asyncio.to_thread(self._book, call, usage, price)
                return
            except SQLAlchemyError as error:
                if not (disk.is_full_error(error) or is_locked(error)):
                    raise
                _log.warning("llm_usage_waits", again_in_seconds=_ROOM_AGAIN)
            await self._sleep(_ROOM_AGAIN)

    def _book(self, call: _Call, usage: Usage, price: Decimal | None) -> None:
        """What the call was for may have been removed while it was open; it has cost all the
        same."""
        ids = (call.profile.id, call.chat_id, call.judgement_id, call.rule_job_id, call.source_id)
        with self._booking:
            with self._database.write() as session:
                known = {
                    name: one if one and session.get(table, one) is not None else None
                    for (name, table), one in zip(_FOR.items(), ids, strict=True)
                }
                session.add(
                    LlmUsage(
                        **known,
                        purpose=call.purpose,
                        tokens_input=usage.input,
                        tokens_cached=usage.cached,
                        tokens_output=usage.output,
                        cost=price,
                        at=self._now(),
                    )
                )
            call.is_over = True  # from now on the row counts


_FOR: Final[dict[str, Any]] = {
    "profile_id": LlmProfile,
    "chat_id": Chat,
    "judgement_id": Judgement,
    "rule_job_id": RuleJob,
    "source_id": Source,
}


def _check(cap: Cap, used: Used, others: Sequence[_Call], call: _Call) -> None:
    """`AskError` if the call could pass the cap, together with the open ones."""
    if cap.calls is not None and used.calls + len(others) >= cap.calls:
        raise AskError("cap")
    if _has_prices(call.profile):
        passes = used.cost + sum(one.cost for one in others) + call.cost > cap.usd
    else:
        passes = used.tokens + sum(one.tokens for one in others) + call.tokens > cap.tokens
    if passes:
        raise AskError("cap")


def _has_prices(profile: Profile) -> bool:
    return profile.price_input is not None and profile.price_output is not None


def _key(profile: Profile) -> tuple[int, str, str]:
    return profile.id, profile.base_url, profile.model


def _used(
    session: Session,
    chat_id: int | None,
    judgement_id: int | None = None,
    rule_job_id: int | None = None,
) -> Used:
    row = LlmUsage
    query = select(
        func.count(),
        func.coalesce(func.sum(row.tokens_input + row.tokens_output), 0),
        func.sum(row.cost),
    )
    if chat_id is not None:
        query = query.where(row.chat_id == chat_id)
    if judgement_id is not None:
        query = query.where(row.judgement_id == judgement_id)
    if rule_job_id is not None:
        query = query.where(row.rule_job_id == rule_job_id)
    calls, tokens, paid = session.execute(query).one()
    return Used(calls, tokens, paid or Decimal(0))

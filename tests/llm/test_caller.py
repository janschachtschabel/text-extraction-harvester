"""Paid calls for the chat and the selection."""

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any, get_args

import pytest
import structlog
from sqlalchemy import func, select, update

from conftest import Clock
from fakes.llm import FakeLlm, Reply, called, failure
from full_disk import locked, no_space_in_the_database
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.llm import caller as module
from harvester.llm.caller import Caller, Cap, ChatState, Used
from harvester.llm.client import Completion
from harvester.llm.errors import AskError, AskReason, LlmErrorKind
from harvester.llm.models import LlmProfile, LlmUsage
from harvester.llm.profiles import CheckResult, ProfileData, ProfileService
from harvester.secrets import SecretBox
from harvester.selection.models import Judgement
from harvester.sources.models import Source
from harvester.sources.service import SourceDraft, SourceService
from sourcing import add_users

WIDE = Cap(Decimal(5), 1_000_000, None)
MESSAGES = [
    {"role": "system", "content": "Judge the groups."},
    {"role": "user", "content": "Ein geheimer Titel"},
]
# 1,200 tokens in, 1,000 of them cached, 30 out, at the default prices.
ONE = Decimal("0.000045")


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


class Setting:
    def __init__(self, database: Database, secrets: SecretBox, clock: Clock, llm: FakeLlm) -> None:
        self.database, self.llm, self.clock = database, llm, clock
        add_users(database)
        self.source_id = SourceService(database, clock).create(
            SourceDraft("website", start_url="https://e.example"), 1
        )
        self.profiles = ProfileService(database, secrets, clock)
        self.profile_id = self.profiles.create(ProfileData("One", base_url=llm.url), llm.key).id
        with database.write() as session:
            for _ in range(2):
                now = clock()
                session.add(Chat(user_id=1, title="C", created_at=now, active_at=now))
            session.flush()
            for chat_id in (None, 1):
                session.add(
                    Judgement(
                        **{"source_id": self.source_id, "chat_id": chat_id, "among": "all"},
                        **{"wish": "w", "automatic": False, "created_at": clock()},
                    )
                )
        self.slept: list[float] = []
        self.caller = Caller(database, self.profiles, clock, sleep=self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    async def ask(self, **changes: Any) -> Completion:
        values: dict[str, Any] = {"purpose": "chat", "max_tokens": 500, "cap": WIDE, "chat_id": 1}
        values |= changes
        schema = values.pop("schema", None)
        return await self.caller.ask(MESSAGES, schema, **values)

    def once(self, **changes: Any) -> Completion:
        return asyncio.run(self.ask(**changes))

    def fails(self, **changes: Any) -> AskError:
        with pytest.raises(AskError) as caught:
            self.once(**changes)
        return caught.value

    def together(self, *calls: Awaitable[Any]) -> list[Any]:
        async def all_of_them() -> list[Any]:
            return await asyncio.gather(*calls, return_exceptions=True)

        return asyncio.run(all_of_them())

    def rows(self) -> list[LlmUsage]:
        with self.database.read() as session:
            return list(session.scalars(select(LlmUsage).order_by(LlmUsage.id)))


@pytest.fixture
def setting(database: Database, secrets: SecretBox, clock: Clock, llm: FakeLlm) -> Setting:
    return Setting(database, secrets, clock, llm)


def test_a_call_is_booked(setting: Setting, llm: FakeLlm, clock: Clock) -> None:
    schema = {
        **{"type": "object", "properties": {"a": {"type": "string"}}},
        **{"required": ["a"], "additionalProperties": False},
    }
    done = setting.once(schema=schema, source_id=setting.source_id)
    assert json.loads(done.text) == {"a": "text"}
    done = setting.once(
        **{"purpose": "selection", "chat_id": 1, "judgement_id": 2},
        tools=[{"type": "function", "function": {"name": "f", "parameters": schema}}],
    )
    assert done.tool_calls[0].name == "f"
    one, two = setting.rows()
    assert (one.purpose, one.chat_id, one.judgement_id, one.source_id) == ("chat", 1, None, 1)
    assert (one.tokens_input, one.tokens_cached, one.tokens_output) == (1200, 1000, 30)
    assert (one.cost, one.at, one.profile_id) == (ONE, clock(), setting.profile_id)
    assert (two.purpose, two.chat_id, two.judgement_id, two.source_id) == ("selection", 1, 2, None)
    assert setting.caller.used(chat_id=1) == Used(2, 2460, 2 * ONE)
    assert setting.caller.used(judgement_id=2) == Used(1, 1230, ONE)
    assert setting.caller.used(chat_id=2) == Used(0, 0, Decimal(0))
    assert setting.profiles.spent_this_month()[1].cost == 2 * ONE
    with pytest.raises(ValueError, match="cap"):
        setting.once(chat_id=None)
    with pytest.raises(ValueError, match="whom"):
        setting.caller.used()


KINDS: dict[LlmErrorKind, tuple[Callable[[], Any], int, list[float]]] = {
    "auth": (lambda: failure(401), 1, []),
    "quota": (lambda: failure(429, "insufficient_quota"), 1, []),
    "rate_limit": (lambda: failure(429), 3, [5, 10]),
    "not_found": (lambda: failure(404), 1, []),
    "bad_request": (lambda: failure(400), 1, []),
    "server": (lambda: failure(500), 2, [2]),
    "timeout": (lambda: failure(504), 2, [2]),
}


@pytest.mark.parametrize("kind", KINDS)
def test_each_error_of_the_endpoint(setting: Setting, llm: FakeLlm, kind: LlmErrorKind) -> None:
    make, calls, slept = KINDS[kind]
    llm.failures = [make() for _ in range(9)]
    assert setting.fails().reason == kind
    assert (len(llm.bodies), setting.slept) == (calls, slept)
    assert setting.rows() == []  # nothing was paid


def test_the_other_errors(setting: Setting, llm: FakeLlm) -> None:
    llm.reply = lambda _: Reply(refusal="No.")
    assert setting.fails().reason == "refused"
    llm.reply = lambda _: Reply("half", finish_reason="length")
    assert setting.fails().reason == "cut_off"
    assert len(setting.rows()) == len(llm.bodies) == 2  # both were paid
    llm.failures = [failure(400, "context_length_exceeded")]
    assert setting.fails().reason == "too_large"
    llm.failures = [failure(400, None, "Unsupported: 'tools'")]
    error = setting.fails(tools=[{"type": "function", "function": {"name": "f"}}])
    assert (error.reason, error.about) == ("bad_request", "tools")
    llm.die()
    assert setting.fails().reason == "unreachable"
    assert setting.slept == [2]
    known = {*KINDS, "refused", "cut_off", "unreachable"}
    assert known == set(get_args(LlmErrorKind.__value__))


def test_trouble_that_passes(setting: Setting, llm: FakeLlm) -> None:
    llm.failures = [
        *(failure(429, retry_after="3"), failure(500), failure(429, retry_after="600")),
    ]
    setting.once()
    assert setting.slept == [3, 2, 20]
    assert len(setting.rows()) == 1


def test_why_there_is_no_model_to_ask(setting: Setting, llm: FakeLlm) -> None:
    profiles, caller = setting.profiles, setting.caller
    assert caller.state() == ChatState(None, "127.0.0.1", 1, has_prices=True)
    assert caller.state().ready

    def is_why(reason: AskReason) -> None:
        assert setting.fails().reason == reason
        assert caller.state() == ChatState(reason)  # type: ignore[arg-type]
        assert not caller.state().ready

    profiles.set_enabled(1, False)
    is_why("profile_off")
    profiles.set_enabled(1, True)
    with setting.database.write() as session:
        session.execute(update(LlmProfile).values(api_key="broken"))
    is_why("key_unreadable")
    with setting.database.write() as session:
        session.execute(update(LlmProfile).values(api_key=None))
    is_why("no_key")
    profiles.create(ProfileData("Two", base_url=llm.url), llm.key)
    is_why("no_key")  # another one does not take its place
    profiles.remove(1)
    is_why("no_profile")
    assert llm.bodies == []


def test_tools_that_are_not_there_are_remembered(setting: Setting) -> None:
    caller, profiles = setting.caller, setting.profiles
    caller.note_tools("steps")
    assert (caller.state().tools, profiles.view(1).state) == ("steps", "unchecked")
    profiles.record_check(1, CheckResult(mode="json", tools="native"), profiles.get(1))
    caller.note_tools("steps")
    assert (caller.state().tools, profiles.get(1).tools) == ("steps", "steps")
    assert caller.state().mode == "json"
    # Another check may find something else.
    profiles.record_check(1, CheckResult(mode="json", tools="native"), profiles.get(1))
    assert caller.state().tools == "native"


def test_a_check_counts_more_than_what_was_noted_before_it(setting: Setting) -> None:
    caller, profiles = setting.caller, setting.profiles
    caller.note_tools("steps")
    profiles.record_check(1, CheckResult(mode="json", tools="native"), profiles.get(1))
    assert caller.state().tools == "native"


def test_the_cap_holds_before_a_call(setting: Setting, llm: FakeLlm) -> None:
    # About 50 tokens to read and 500 to write: 0.00026 USD at the most.
    assert setting.fails(cap=Cap(Decimal("0.0002"), 10**9, None)).reason == "cap"
    assert llm.bodies == []
    cap = Cap(Decimal("0.0003"), 0, None)  # tokens count only without prices
    setting.once(cap=cap)
    setting.once(cap=cap)  # 0.000045 are used
    assert setting.fails(cap=cap).reason == "cap"
    assert len(llm.bodies) == 2
    # Another chat has its own, and so has a judgement of this one.
    setting.once(cap=cap, chat_id=2)
    setting.once(cap=cap, judgement_id=2)
    assert setting.caller.used(chat_id=1).cost <= cap.usd


def test_the_number_of_calls(setting: Setting, llm: FakeLlm) -> None:
    cap = Cap(Decimal(5), 0, 2)
    llm.latency = 0.5
    results = setting.together(*(setting.ask(cap=cap, judgement_id=1) for _ in range(5)))
    refused = [one for one in results if isinstance(one, AskError)]
    assert (len(refused), {one.reason for one in refused}) == (3, {"cap"})
    assert len(llm.bodies) == 2


def test_without_prices_the_tokens_count(setting: Setting, llm: FakeLlm) -> None:
    data = ProfileData(*("One", llm.url), price_input=None, price_cached=None, price_output=None)
    setting.profiles.update(1, data)
    assert not setting.caller.state().has_prices
    cap = Cap(Decimal(0), 2000, None)
    setting.once(cap=cap)
    assert setting.rows()[0].cost is None
    assert setting.fails(cap=cap, max_tokens=750).reason == "cap"  # 1,230 are used
    setting.once(cap=cap)
    assert setting.fails(cap=cap).reason == "cap"
    assert setting.profiles.spent_this_month()[1].unpriced


def test_two_at_once_cannot_pass_the_cap_together(setting: Setting, llm: FakeLlm) -> None:
    llm.latency = 0.5
    llm.reply = lambda _: Reply("x", input=50, cached=0, output=500)  # all that it may
    cap = Cap(Decimal("0.0006"), 0, None)  # room for two
    results = setting.together(*(setting.ask(cap=cap) for _ in range(4)))
    assert sum(isinstance(one, AskError) for one in results) == 2
    assert llm.most_at_once == 2
    assert setting.caller.used(chat_id=1).cost <= cap.usd
    # What was reserved for a call that failed is free again.
    llm.failures = [failure(401)]
    cap = Cap(Decimal("0.0009"), 0, None)
    assert setting.fails(cap=cap).reason == "auth"
    setting.once(cap=cap)


@pytest.mark.parametrize("has_prices", [True, False])
def test_an_endpoint_that_does_not_tell_what_it_used(
    setting: Setting, llm: FakeLlm, has_prices: bool
) -> None:
    """Without a number there would be no cap at all."""
    if not has_prices:
        data = ProfileData(
            *("One", llm.url), price_input=None, price_cached=None, price_output=None
        )
        setting.profiles.update(1, data)
    llm.reply = lambda _: Reply("x" * 1750, tells_usage=False)  # 500 tokens
    cap = Cap(Decimal("0.0006"), 1200, None)
    setting.once(cap=cap)
    setting.once(cap=cap)
    assert setting.fails(cap=cap).reason == "cap"
    assert len(llm.bodies) == 2
    used = setting.caller.used(chat_id=1)
    assert used.calls == 2
    assert 1000 < used.tokens < 1200
    assert (used.cost > Decimal("0.0005")) == has_prices


def test_what_is_booked_for_answers_without_a_number(setting: Setting, llm: FakeLlm) -> None:
    def written(reply: Reply) -> int:
        llm.reply = lambda _: replace(reply, tells_usage=False)
        with contextlib.suppress(AskError):
            setting.once(max_tokens=700)
        return setting.rows()[-1].tokens_output

    assert written(called("find", text="x" * 334)) == 100
    assert written(Reply("{", finish_reason="length")) == 700
    assert written(Reply(refusal="No.")) == 0
    assert all(one.tokens_input > 20 for one in setting.rows())
    # Where there was no answer, nothing was paid.
    llm.failures = [failure(401)]
    setting.fails()
    assert len(setting.rows()) == 3


def test_a_judgement_in_a_chat_keeps_to_both_caps(setting: Setting, llm: FakeLlm) -> None:
    llm.reply = lambda _: Reply("x", input=50, cached=0, output=500)
    small, wide = Cap(Decimal("0.0006"), 0, None), Cap(Decimal(5), 0, 40)
    setting.once(cap=small)  # by the chat
    setting.once(cap=wide, chat_cap=small, judgement_id=2)
    assert setting.fails(cap=wide, chat_cap=small, judgement_id=2).reason == "cap"
    assert setting.caller.used(chat_id=1).cost <= small.usd
    # And its own counts as before.
    assert setting.fails(cap=Cap(Decimal(5), 0, 1), chat_cap=WIDE, judgement_id=2).reason == "cap"
    # Several at once cannot pass it together.
    llm.latency = 0.5
    cap = Cap(Decimal("0.0012"), 0, None)
    asked = (setting.ask(cap=wide, chat_cap=cap, judgement_id=2) for _ in range(4))
    assert sum(isinstance(one, AskError) for one in setting.together(*asked)) == 2


def test_the_cap_of_a_chat_sees_the_open_calls_of_its_judgements(
    setting: Setting, llm: FakeLlm
) -> None:
    llm.latency = 2
    llm.reply = lambda _: Reply("x", input=50, cached=0, output=500)
    cap = Cap(Decimal("0.0003"), 0, None)  # room for one

    async def both() -> None:
        judging = asyncio.create_task(setting.ask(cap=cap, judgement_id=2))
        while not llm.bodies:  # noqa: ASYNC110
            await asyncio.sleep(0.005)
        with pytest.raises(AskError) as caught:
            await setting.ask(cap=cap)
        assert caught.value.reason == "cap"
        await setting.ask(cap=cap, chat_id=2)
        await judging

    asyncio.run(both())
    assert setting.caller.used(chat_id=1).cost <= cap.usd


def test_calls_that_wait_go_to_the_profile_of_that_moment(setting: Setting, llm: FakeLlm) -> None:
    """Whoever switches a host off does not want it to get another text."""
    with FakeLlm() as other:
        two = setting.profiles.create(ProfileData("Two", base_url=other.url), other.key).id
        llm.latency = 2

        async def all_of_them() -> list[Any]:
            calls = [asyncio.create_task(setting.ask()) for _ in range(6)]
            while len(llm.bodies) < 4:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
            setting.profiles.set_enabled(1, False)
            setting.profiles.use_for(two, "chat")
            return await asyncio.gather(*calls)

        assert len(asyncio.run(all_of_them())) == 6
        assert (len(llm.bodies), len(other.bodies)) == (4, 2)
    assert sorted(one.profile_id or 0 for one in setting.rows()) == [1] * 4 + [two] * 2


@pytest.mark.parametrize(
    ("status", "is_chosen", "reason"),
    [(429, True, "profile_off"), (500, True, "profile_off"), (429, False, "rate_limit")],
)
def test_no_second_try_with_a_profile_that_is_not_the_one_any_more(
    setting: Setting, llm: FakeLlm, status: int, is_chosen: bool, reason: AskReason
) -> None:
    two = setting.profiles.create(ProfileData("Two", base_url=llm.url), llm.key).id

    async def rest(_: float) -> None:
        if is_chosen:
            setting.profiles.set_enabled(1, False)
        else:
            setting.profiles.use_for(two, "chat")

    setting.caller._sleep = rest
    llm.failures = [failure(status)]
    assert setting.fails().reason == reason
    assert len(llm.bodies) == 1


def test_four_at_once_and_the_sum(setting: Setting, llm: FakeLlm) -> None:
    llm.latency = 0.02
    sizes = iter(range(1, 100))

    def reply(_: dict[str, Any]) -> Reply:
        n = next(sizes)
        return Reply(
            "x", input=100 * n, cached=10 * n, output=n, refusal="No." if n % 5 == 0 else None
        )

    llm.reply = reply
    results = setting.together(*(setting.ask(chat_id=1 + n % 2) for n in range(20)))
    assert sum(isinstance(one, AskError) for one in results) == 4
    assert llm.most_at_once == module.AT_ONCE == 4
    rows = setting.rows()
    whole = sum(range(1, 21))
    assert sum(one.tokens_input for one in rows) == 100 * whole
    assert sum(one.tokens_cached for one in rows) == 10 * whole
    assert sum(one.tokens_output for one in rows) == whole
    paid = setting.caller.used(chat_id=1).cost + setting.caller.used(chat_id=2).cost
    assert float(paid) == pytest.approx(whole * (90 * 0.1 + 10 * 0.01 + 0.5) / 1e6)


def test_what_it_was_for_goes_meanwhile(setting: Setting, llm: FakeLlm) -> None:
    def remove_all(_: dict[str, Any]) -> Reply:
        setting.profiles.remove(1)
        with setting.database.write() as session:
            session.delete(session.get_one(Source, 1))
            session.delete(session.get_one(Chat, 1))
        return Reply("x")

    llm.reply = remove_all
    assert setting.once(judgement_id=1, source_id=1).text == "x"
    (row,) = setting.rows()
    assert (row.chat_id, row.judgement_id, row.source_id, row.profile_id) == (None,) * 4
    assert row.cost == ONE


def test_a_call_that_is_broken_off(setting: Setting, llm: FakeLlm) -> None:
    async def break_off() -> None:
        task = asyncio.create_task(setting.ask())
        while not llm.bodies:  # noqa: ASYNC110
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    llm.latency = 60
    asyncio.run(break_off())
    llm.latency = 0
    # It holds nothing back.
    setting.once(cap=Cap(Decimal("0.0003"), 0, 1))


def test_no_text_and_no_key_in_the_log(setting: Setting, llm: FakeLlm) -> None:
    llm.reply = lambda _: called("find", text="Ein geheimer Titel")
    with structlog.testing.capture_logs() as lines:
        setting.once()
        llm.failures = [failure(400, None, "geheimer Titel")]
        setting.fails()
    assert [one["result"] for one in lines if one["event"] == "llm_asked"] == [
        "done",
        "bad_request",
    ]
    for secret in ("geheim", llm.key, "Judge"):
        assert secret not in json.dumps(lines)
    with setting.database.read() as session:
        assert session.scalar(select(func.count()).select_from(LlmUsage)) == 1


# A full disk


def test_nothing_is_asked_without_room_for_the_answer(setting: Setting, llm: FakeLlm) -> None:
    looks = [False, False, True]
    setting.caller.has_room = lambda: looks.pop(0)
    setting.once()
    assert looks == []
    assert setting.slept == [10, 10]
    assert (len(llm.bodies), len(setting.rows())) == (1, 1)


@pytest.mark.parametrize("error", [no_space_in_the_database(), locked()])
def test_what_is_paid_is_booked_as_soon_as_that_is_possible(
    setting: Setting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    book, errors = Caller._book, [error, error]

    def full(self: Caller, *given: Any) -> None:
        if errors:
            raise errors.pop()
        book(self, *given)

    monkeypatch.setattr(Caller, "_book", full)
    assert setting.once().text
    assert setting.slept == [10, 10]
    assert (len(llm.bodies), len(setting.rows())) == (1, 1)

"""The loop of an answer: what is stored, when it waits, and what ends it."""

import asyncio
import json
import threading
from collections.abc import Callable
from decimal import Decimal
from functools import partial
from typing import Any

import pytest
from sqlalchemy import delete, func, select, update
from starlette.responses import Response
from structlog.testing import capture_logs

from chat.conftest import ANNA, BEN, SITE, Stage, run
from chat.test_dialog import is_valid
from conftest import in_parallel
from fakes.chat import Sent, raw, say, together, use
from fakes.llm import Reply, failure
from full_disk import no_space_in_the_database
from harvester.accounts.models import User
from harvester.chat.caps import CAP, CAP_TOKENS
from harvester.chat.errors import ChatBusyError, ChatInputError, ChatNotFoundError
from harvester.chat.models import Chat
from harvester.chat.service import (
    MAX_MESSAGE,
    MOST_CALLS,
    MOST_TOOLS,
    ChatService,
    _selection_text,
)
from harvester.llm.client import Completion, ToolCall, Usage
from harvester.llm.models import LlmUsage
from harvester.llm.profiles import ProfileData
from harvester.proposals.errors import ProposalOverError
from harvester.proposals.kinds import Selection
from harvester.proposals.models import Proposal
from harvester.selection.models import Judgement
from harvester.sources.models import Discovery, Page, Source
from harvester.sources.search import SearchOrder
from harvester.ui.proposal_words import ask_error_text
from harvester.updates.models import Update
from speed import WAIT

ARTICLES = use("suggest_selection", {"wish": "alle Artikel", "among": "all"})


def roles(stage: Stage) -> list[str]:
    return [one.role for one in stage.messages()]


def events(stage: Stage) -> list[str]:
    return [one.event for one in stage.messages() if one.event]


def test_articles_of_a_source(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(
        use("suggest_selection", {"wish": "Erschließe alle Artikel der Seite", "among": "all"}),
        say("Hier ist mein Vorschlag.", lambda sent: _has(sent, "takes 3 pages")),
    )
    before = stage.snapshot()

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send, "Erschließe alle Artikel der Seite")
            await stage.until(lambda: stage.view().state == "waiting")
            view = stage.view()
            assert (view.waits, view.doing and view.doing.tool) == (
                "judgement",
                "suggest_selection",
            )
            await asyncio.sleep(0.05)  # some looks that find nothing
            assert roles(stage) == ["user", "assistant"]
            await asyncio.to_thread(stage.selection.finish, 1)
            await stage.idle()

    run(test())
    stage.script.done()
    assert roles(stage) == ["user", "assistant", "tool", "assistant"]
    assert stage.messages()[-1].text == "Hier ist mein Vorschlag."
    (card,) = stage.cards()
    assert (card.kind, card.state, card.judgement_id) == ("selection", "open", 1)
    assert stage.snapshot() == before
    assert set(stage.decisions().values()) == {"open"}


def _has(sent: Sent, *words: str) -> None:
    for one in words:
        assert one in sent.last, sent.last


def test_a_confirmed_card_goes_on(stage: Stage) -> None:
    """Without a word of the user; a declined one waits for one."""
    stage.play(
        *(ARTICLES, say("Bitte."), say("Fertig.", lambda sent: _has(sent, "has confirmed"))),
        *(ARTICLES, say("Bitte."), say("Gut.", lambda sent: _has(sent, "Was sonst?"))),
    )

    async def test() -> None:
        async with stage.running():
            await stage.ask()
            await asyncio.to_thread(stage.app.state.proposals.confirm, 1, BEN)
            await stage.until(lambda: stage.messages()[-1].text == "Fertig.")
            await stage.ask("Nochmal")
            await asyncio.to_thread(stage.app.state.proposals.decline, 2, BEN)
            await asyncio.sleep(0.05)
            assert stage.view().state == "idle"
            assert events(stage) == ["proposal_accepted", "proposal_declined"]
            await stage.ask("Was sonst?")

    run(test())
    stage.script.done()
    assert stage.decisions()["/blog/1"] == "selected"
    is_valid(stage.script.sent[-1].messages)
    assert any("has declined" in text for text in stage.script.sent[-1].texts)


def test_two_ways(stage: Stage) -> None:
    def talk(steps: bool) -> list[Any]:
        stage.chat_id = stage.chats.create(BEN, stage.source_id)
        if steps:
            stage.app.state.llm_caller.note_tools("steps")
        found = stage.talk(
            use("list_pages", {"group": None, "show": "all", "text": "blog", "part": 1}),
            use("read_page", lambda sent: {"page": sent.number("/blog/2")}, text="Ich lese."),
            use("suggest_selection", {"wish": "Blog", "among": "all"}),
            use("suggest_settings", _settings(name="Neu")),
            say("Zwei Vorschläge."),
        )
        assert {one.way for one in stage.script.sent} == {"steps" if steps else "native"}
        cards = [(one.kind, one.payload) for one in stage.cards()]
        shown = [(one.role, one.text, one.steps, one.tool, one.event) for one in found]
        return [shown, cards]

    native = talk(steps=False)
    assert native == talk(steps=True)
    assert [kind for kind, _ in native[1]] == ["selection", "settings"]


def _settings(**values: Any) -> dict[str, Any]:
    names = ("name", "format", "mode", "preview", "languages", "pages_per_minute")
    return dict.fromkeys((*names, "purpose", "every", "at", "day", "month")) | values


@pytest.mark.parametrize("names_it", [True, False])
def test_an_endpoint_without_tools(stage: Stage, names_it: bool) -> None:
    stage.llm.refused, stage.llm.names_it = {"tools"}, names_it
    stage.talk(use("show_source"), say("Sechs Seiten."))
    assert [one.way for one in stage.script.sent] == ["steps", "steps"]
    assert len(stage.llm.bodies) == 3  # the first one was for nothing, and only once
    assert stage.app.state.llm_caller.state().tools == "steps"


def test_the_way_changes_in_the_middle(stage: Stage) -> None:
    def other_server(_: Sent) -> None:
        stage.llm.refused = {"tools"}

    messages = stage.talk(
        use("show_source", check=other_server),
        use("list_groups", {"folder": None}, check=lambda sent: _has(sent, "<result", "6 found")),
        say("Gut."),
    )
    assert [one.way for one in stage.script.sent] == ["native", "steps", "steps"]
    assert [one.tool for one in messages if one.role == "tool"] == ["show_source", "list_groups"]


def test_an_answer_in_no_form(stage: Stage) -> None:
    """Asked once more; the second time it ends."""
    stage.app.state.llm_caller.note_tools("steps")
    messages = stage.talk(raw('{"say": "Gu'), say("Gut.", lambda sent: _has(sent, "complete JSON")))
    assert [one.text for one in messages] == ["Hallo", "Gut."]
    stage.talk(raw("{"), raw("{"))
    assert stage.view().ended == "ask_error"
    assert stage.messages()[-1].values == {"reason": "server"}


# Restarts


def test_restart_in_a_call(stage: Stage) -> None:
    stage.play(use("show_source"), say("Gut."))
    stage.llm.latency = 30

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.llm.bodies)
        assert stage.view().state == "working"
        stage.llm.latency = 0
        async with stage.running():
            await stage.idle()

    run(test())
    stage.script.done()
    assert roles(stage) == ["user", "assistant", "tool", "assistant"]


def test_restart_between_two_tools(stage: Stage) -> None:
    """The second one has begun a judgement when the process ends, and nobody has noted it."""
    stage.play(together(use("show_source"), ARTICLES), say("Bitte."))
    held = stage.selection.held = threading.Event()

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.selection.begun)
            asyncio.get_running_loop().call_later(0.1, held.set)
        assert roles(stage) == ["user", "assistant", "tool"]
        async with stage.running():
            await stage.idle()

    run(test())
    stage.script.done()
    assert roles(stage) == ["user", "assistant", "tool", "tool", "assistant"]
    assert (len(stage.selection.begun), len(stage.cards())) == (1, 1)
    is_valid(stage.script.sent[-1].messages)


def test_restart_while_it_waits(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(ARTICLES, say("Bitte."))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
        for _ in range(4):  # waiting is no failed try
            async with stage.running():
                await asyncio.sleep(0.03)
        await asyncio.to_thread(stage.selection.finish, 1)
        async with stage.running():
            await stage.idle()

    run(test())
    stage.script.done()
    assert (roles(stage)[-2:], len(stage.cards())) == (["tool", "assistant"], 1)


def _is_asked(stage: Stage, times: int) -> bool:
    return len(stage.llm.bodies) >= times


def test_an_answer_that_never_ends(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    """It may be why the process ends, so the third start leaves it to the user."""
    stage.llm.latency = 2 * WAIT
    after_start, has_begun = ChatService._after_start, threading.Event()

    def noted(self: ChatService) -> None:
        after_start(self)
        has_begun.set()

    monkeypatch.setattr(ChatService, "_after_start", noted)

    async def test() -> None:
        for number in range(3):
            async with stage.running():
                if not number:
                    await stage.until(has_begun.is_set)  # else this start counts, too
                    await asyncio.to_thread(stage.send)
                await stage.until(partial(_is_asked, stage, number + 1))
        async with stage.running():
            await stage.idle()
            assert (stage.view().ended, len(stage.llm.bodies)) == ("interrupted", 3)
            stage.llm.latency = 0
            stage.play(say("Jetzt."))
            await asyncio.to_thread(stage.chats.again, stage.chat_id, BEN)
            await asyncio.to_thread(stage.chats.again, stage.chat_id, BEN)
            await stage.idle()

    run(test())
    assert events(stage) == ["interrupted", "again"]
    assert (stage.messages()[-1].text, stage.view().ended) == ("Jetzt.", None)


def test_an_unknown_error(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("Hallo Geheimnis")

    monkeypatch.setattr(stage.app.state.records, "counts", broken)
    with capture_logs() as logs:
        stage.talk(use("show_source"))
    assert stage.view().ended == "interrupted"
    (line,) = [one for one in logs if one["event"] == "chat_failed"]
    assert line["error"] == "RuntimeError"
    assert "Geheimnis" not in str(logs)


def test_a_full_disk_does_not_end_an_answer(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    counts, left, is_full = stage.app.state.records.counts, [4], threading.Event()
    monkeypatch.setattr(stage.app.state.llm_caller, "has_room", lambda: not is_full.is_set())

    def full(*given: Any) -> Any:
        if left[0]:
            left[0] -= 1
            is_full.set()
            raise no_space_in_the_database()
        is_full.clear()
        return counts(*given)

    monkeypatch.setattr(stage.app.state.records, "counts", full)
    stage.talk(use("show_source"), say("Bitte."))
    assert (left, stage.view().ended, stage.messages()[-1].text) == ([0], None, "Bitte.")
    assert len(stage.llm.bodies) == 2  # nothing is paid twice


# Who


def test_private(stage: Stage) -> None:
    stage.talk(ARTICLES, say("Bitte."))
    chats, mine = stage.chats, stage.chat_id
    calls: list[Callable[[int, int], object]] = [
        chats.get,
        chats.messages,
        lambda one, user: chats.send(one, user, "Hallo", "x"),
        chats.stop,
        chats.again,
        lambda one, user: chats.raise_cap(one, user, CAP),
        chats.remove,
    ]
    for call in calls:
        for chat_id, user in ((mine, ANNA), (mine, 77), (999, BEN)):
            with pytest.raises(ChatNotFoundError):
                call(chat_id, user)
    assert (chats.list(ANNA).total, chats.list(BEN).total) == (0, 1)
    assert chats.list(BEN, stage.source_id).items[0].id == mine
    assert chats.list(BEN, 77).total == 0
    chats.remove(mine, BEN)
    with stage.database.read() as session:
        assert session.scalar(select(func.count()).select_from(Chat)) == 0


def test_the_list(stage: Stage) -> None:
    ids = [stage.chats.create(BEN) for _ in range(30)]
    stage.app.state.now.advance(minutes=1)
    first = stage.chats.list(BEN)
    assert (first.total, first.pages, len(first.items)) == (31, 2, 25)
    assert first.items[0].id == ids[-1]
    assert stage.chats.list(BEN, page=9).page == 2
    stage.chats.send(stage.chat_id, BEN, "  Eine\nFrage " + "x" * 100, "a")
    assert stage.chats.list(BEN).items[0].title.startswith("Eine Frage xxx")
    assert stage.chats.list(BEN).items[0].title.endswith("x…")


def test_role_lost(stage: Stage) -> None:
    with stage.database.write() as session:
        session.execute(update(User).where(User.id == BEN).values(role="admin"))
        session.execute(update(Source).values(contract=True, contract_note="Vertrag"))

    def lose(_: Sent) -> None:
        with stage.database.write() as session:
            session.execute(update(User).where(User.id == BEN).values(role="user"))

    stage.talk(
        use("suggest_settings", _settings(name="Eins")),
        use("suggest_settings", _settings(name="Zwei"), check=lose),
        say("Nur ein Admin kann das.", lambda sent: _has(sent, "only an admin")),
    )
    assert [one.payload.name for one in stage.cards()] == ["Eins"]


def test_a_user_who_is_switched_off(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(ARTICLES)

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
            with stage.database.write() as session:
                session.execute(update(User).where(User.id == BEN).values(active=False))
            await stage.idle()

    run(test())
    assert stage.selection.cancelled == [1]
    assert roles(stage) == ["user", "assistant", "tool"]


def test_a_user_who_is_switched_off_while_the_model_is_asked(stage: Stage) -> None:
    """Nobody reads what follows, and each call costs money."""

    def switch_off(_: Sent) -> None:
        with stage.database.write() as session:
            session.execute(update(User).where(User.id == BEN).values(active=False))

    stage.play(use("show_source", check=switch_off), say("Zu viel."))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.idle()

    run(test())
    assert (len(stage.llm.bodies), stage.view().state) == (1, "idle")


# Length and cost


def test_long_chat(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    async def ask(
        messages: list[Any], schema: object, *, tools: list[Any], **_: object
    ) -> Completion:
        """Without the network, since the SDK takes its time with every request."""
        # As it goes over the wire.
        body = json.loads(json.dumps({"messages": messages, "tools": tools}))
        reply = stage.script(body)
        functions = [one["function"] for one in reply.tool_calls]
        calls = tuple(ToolCall("x", one["name"], one["arguments"]) for one in functions)
        return Completion(reply.content or "", calls, Usage(), "", None)

    monkeypatch.setattr(stage.app.state.llm_caller, "ask", ask)
    pages = use("list_pages", {"group": None, "show": "all", "text": None, "part": 1})
    stage.find(stage.source_id, *(f"/lang/{n}-{'wort-' * 15}" for n in range(60)))
    stage.play(*[one for _ in range(200) for one in (pages, say("Gut. " * 20))])

    async def test() -> None:
        async with stage.running():
            for number in range(200):
                await stage.ask(f"Frage {number}")

    run(test())
    stage.script.done()
    cuts = 0
    for old, new in zip(stage.script.sent, stage.script.sent[1:], strict=False):
        is_valid(new.messages)
        assert new.body["tools"] == old.body["tools"]
        assert len(json.dumps(new.messages[1:], ensure_ascii=False)) / 3.5 < 24_000
        cuts += new.messages[: len(old.messages)] != old.messages
    assert 1 <= cuts <= 40
    assert len(stage.messages()) == 800  # the user still sees everything
    last = stage.messages()[-1].id
    page = stage.chats.messages(stage.chat_id, BEN, before=last, most=10)
    assert [len(page), page[-1].id < last] == [10, True]


def test_two_users_share_the_start(stage: Stage) -> None:
    stage.talk(say("Hallo."))
    first = stage.script.sent[0].body
    other = stage.chats.create(ANNA)
    stage.play(say("Hallo."))

    async def test() -> None:
        async with stage.running():
            stage.chats.send(other, ANNA, "Hi", "x")
            await stage.until(lambda: stage.chats.get(other, ANNA).state == "idle")

    run(test())
    second = stage.script.sent[0].body
    assert first["messages"][0] == second["messages"][0]
    assert first["tools"] == second["tools"]
    assert first["messages"][1] != second["messages"][1]
    assert "Ben" not in first["messages"][1]["content"]


def _spend(stage: Stage, tokens: int, cost: Decimal | None) -> None:
    with stage.database.write() as session:
        session.add(
            LlmUsage(
                **{"chat_id": stage.chat_id, "purpose": "chat", "tokens_input": tokens},
                **{"tokens_cached": 0, "tokens_output": 0, "cost": cost, "at": stage.clock()},
            )
        )


@pytest.mark.parametrize("has_prices", [True, False])
def test_cap(stage: Stage, has_prices: bool) -> None:
    if has_prices:
        _spend(stage, 100, CAP)
    else:
        data = ProfileData(
            "One", base_url=stage.llm.url, price_input=None, price_cached=None, price_output=None
        )
        stage.app.state.llm_profiles.update(1, data)
        _spend(stage, CAP_TOKENS, None)
    stage.talk()
    view = stage.view()
    assert (stage.llm.bodies, view.ended, view.cap_reached, view.cap) == (
        [],
        "ask_error",
        True,
        CAP,
    )
    stage.play(say("Weiter."))

    async def test() -> None:
        async with stage.running():
            raises: list[Callable[[], object]] = [
                lambda: stage.chats.raise_cap(stage.chat_id, BEN, CAP)
            ] * 2
            assert await asyncio.to_thread(in_parallel, raises) == [None, None]
            await stage.until(lambda: stage.messages()[-1].text == "Weiter.")

    run(test())
    view = stage.view()
    assert (view.cap, view.cap_reached, view.state) == (CAP * 2, False, "idle")
    assert events(stage) == ["ask_error", "cap_raised"]


def test_a_higher_cap_ahead_of_time(stage: Stage) -> None:
    stage.chats.raise_cap(stage.chat_id, BEN, CAP)
    stage.chats.raise_cap(stage.chat_id, BEN, Decimal("0.50"))
    assert (stage.view().cap, stage.view().state, stage.messages()) == (CAP * 2, "idle", [])


def test_too_many_calls(stage: Stage) -> None:
    stage.talk(*[use("show_source")] * MOST_CALLS)
    assert stage.view().ended == "limit"
    stage.play(say("Und weiter.", lambda sent: _has(sent, "wants you to go on")))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.chats.again, stage.chat_id, BEN)
            await stage.idle()

    run(test())
    stage.script.done()


def test_too_many_tools(stage: Stage) -> None:
    messages = stage.talk(together(*[use("show_source")] * (MOST_TOOLS + 3)))
    assert stage.view().ended == "limit"
    assert sum(one.role == "tool" for one in messages) == MOST_TOOLS + 3
    assert sum("abgebrochen" in one for one in stage.results()) == 3


# The user


def test_stop(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(together(ARTICLES, use("show_source")), say("Gut.", _is_whole))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
            await asyncio.to_thread(stage.chats.stop, stage.chat_id, BEN)
            await asyncio.to_thread(stage.chats.stop, stage.chat_id, BEN)
            assert (stage.view().state, stage.view().ended) == ("idle", "stopped")
            await stage.ask("Und jetzt?")

    run(test())
    stage.script.done()
    assert stage.selection.cancelled == [1]
    assert roles(stage) == ["user", "assistant", "tool", "tool", "event", "user", "assistant"]


def _is_whole(sent: Sent) -> None:
    is_valid(sent.messages)
    assert sum("abgebrochen" in text for text in sent.texts) == 2


def test_stop_in_a_call(stage: Stage) -> None:
    """Its answer comes too late, also for the next question."""
    stage.llm.reply = lambda body: Reply(
        "Pünktlich." if "Neu" in body["messages"][-1]["content"] else "Zu spät."
    )
    stage.llm.latency = 1.5

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.llm.bodies)
            await asyncio.to_thread(stage.chats.stop, stage.chat_id, BEN)
            stage.llm.latency = 0
            await stage.ask("Neu")
            await asyncio.sleep(2)

    run(test())
    assert [one.text for one in stage.messages()] == ["Hallo", "", "Neu", "Pünktlich."]


def test_stop_after_the_source_has_gone(stage: Stage) -> None:
    stage.selection.waits = True
    stage.chats.send(stage.chat_id, BEN, "Hallo", "x")
    judgement_id = stage.selection.begin(stage.source_id, BEN, "Blog")
    stage.app.state.sources.remove(stage.source_id, BEN)
    stage.set_chat(waits_for={"judgement": judgement_id, "call_id": "x"}, state="waiting")
    stage.chats.stop(stage.chat_id, BEN)
    assert (stage.view().state, stage.selection.cancelled) == ("idle", [])


def test_confirmed_while_the_model_writes(stage: Stage) -> None:
    """The answer that comes then does not know of it, so there is one more."""
    stage.selection.waits = False

    def confirm(_: Sent) -> None:
        stage.app.state.proposals.confirm(1, BEN)

    stage.talk(
        ARTICLES,
        say("Klick auf die Karte.", confirm),
        say("Gemacht.", lambda sent: _has(sent, "has confirmed")),
    )
    assert stage.script.sent[-1].texts[-2] == "Klick auf die Karte."
    assert stage.view().state == "idle"


def test_remove_while_it_answers(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(ARTICLES)

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
            await asyncio.to_thread(stage.chats.remove, stage.chat_id, BEN)
            await stage.until(lambda: not stage.chats._tasks)

    run(test())
    assert stage.selection.cancelled == [1]


def test_same_message_twice(stage: Stage) -> None:
    for _ in range(2):
        stage.chats.send(stage.chat_id, BEN, "Hallo", "form-1")
    assert roles(stage) == ["user"]
    other = stage.chats.create(BEN)
    stage.chats.send(other, BEN, "Hallo", "form-1")  # another chat has forms of its own


def test_two_tabs(stage: Stage) -> None:
    calls: list[Callable[[], object]] = [
        partial(stage.chats.send, stage.chat_id, BEN, "Hallo", f"tab-{n}") for n in (1, 2)
    ]
    found = in_parallel(calls)
    assert sorted(type(one).__name__ for one in found) == ["ChatBusyError", "NoneType"]
    assert roles(stage) == ["user"]
    with pytest.raises(ChatBusyError):
        stage.send()


@pytest.mark.parametrize(
    ("text", "problem"), [(" \n ", "empty"), ("x" * (MAX_MESSAGE + 1), "too_long")]
)
def test_a_message_that_is_none(stage: Stage, text: str, problem: str) -> None:
    with pytest.raises(ChatInputError) as caught:
        stage.send(text)
    assert (caught.value.problem, stage.messages()) == (problem, [])


def test_source_removed(stage: Stage) -> None:
    stage.talk(ARTICLES, say("Bitte."))
    stage.app.state.sources.remove(stage.source_id, BEN)
    view = stage.view()
    assert (view.source_id, view.source_name, view.state) == (None, "Site", "idle")
    with pytest.raises(ProposalOverError):
        stage.app.state.proposals.confirm(1, BEN)
    stage.talk(
        use("show_source", check=lambda sent: _has(sent, "was removed", "Site")),
        say("Es gibt sie nicht mehr.", lambda sent: _has(sent, "no source yet")),
        text="Und nun?",
    )


def test_source_removed_while_it_waits(stage: Stage) -> None:
    stage.selection.waits = True
    stage.play(ARTICLES, say("Schade.", lambda sent: _has(sent, "source was removed")))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
            with stage.database.write() as session:
                session.execute(delete(Page))
            await asyncio.to_thread(stage.app.state.sources.remove, stage.source_id, BEN)
            await stage.idle()

    run(test())
    stage.script.done()
    with stage.database.read() as session:
        assert session.scalar(select(func.count()).select_from(Judgement)) == 0


def test_source_removed_while_its_pages_are_searched(stage: Stage) -> None:
    with stage.database.write() as session:
        search = Discovery(source_id=stage.source_id, state="running", created_at=stage.clock())
        session.add(search)
        session.flush()
        waits = {"discovery": search.id}
    stage.play(say("Schade.", lambda sent: _has(sent, "was removed while")))
    stage.set_chat(state="waiting", waits_for=waits)

    async def test() -> None:
        async with stage.running():
            await asyncio.sleep(0.05)
            assert stage.view().waits == "discovery"
            with stage.database.write() as session:  # the search was over, and nobody has looked
                session.execute(delete(Source))
            await stage.idle()

    run(test())
    stage.script.done()
    assert events(stage) == ["source_removed"]


def test_the_numbers_of_a_card_with_single_pages() -> None:
    """The model tells them to the user, so they are those of the card."""

    def single(n: int, take: bool | None) -> dict[str, Any]:
        verdict = "unsure" if take is None else "take" if take else "leave"
        return {"page_id": n, "take": take, "verdict": verdict}

    singles = [single(n, None if n > 690 else n > 200) for n in range(1, 696)]
    mixed = {"number": 1, "node": "e.example/", "verdict": "mixed", "choice": "ask"}
    shop = {"number": 2, "node": "e.example/shop/", "verdict": "take", "choice": "take"}
    lines = [mixed | {"pages": 700, "singles": singles}, shop | {"pages": 10}]
    text = _selection_text(Selection.model_validate({"lines": lines}))
    assert "takes 500 pages, leaves 200 out, and 10 wait" in text
    assert "e.example/ | 700 pages | take: 490, leave out: 200, the user decides: 10 |" in text
    assert "limit" not in text
    lines[0]["note"] = "limit"
    text = _selection_text(Selection.model_validate({"lines": lines}))
    assert "ended at its limit before it had looked at 5 pages" in text


@pytest.mark.parametrize(
    ("state", "reason", "words"),
    [
        ("failed", "cap", "Reason: cap"),
        ("cancelled", None, "It was stopped"),
        ("nothing", None, "no page to judge"),
    ],
)
def test_a_judgement_without_a_card(
    stage: Stage, state: str, reason: str | None, words: str
) -> None:
    stage.selection.waits = True
    stage.play(ARTICLES, say("Leider nicht.", lambda sent: _has(sent, "no card", words)))

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().state == "waiting")
            await asyncio.to_thread(stage.selection.finish, 1, state, reason)
            await stage.idle()

    run(test())
    stage.script.done()


# The endpoint


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ([failure(401)], "auth"),
        ([failure(429, "insufficient_quota")], "quota"),
        ([failure(429)] * 3, "rate_limit"),
        ([failure(404)], "not_found"),
        ([failure(500)] * 2, "server"),
        ([failure(400, "context_length_exceeded")] * 2, "too_large"),
    ],
)
def test_the_endpoint_fails(stage: Stage, answers: list[Response], reason: str) -> None:
    stage.llm.failures = list(answers)
    stage.talk()
    last = stage.messages()[-1]
    assert (last.event, last.values) == ("ask_error", {"reason": reason})
    assert (stage.llm.failures, stage.view().ended) == ([], "ask_error")
    assert len({ask_error_text(one, reason) for one in ("de", "en")}) == 2  # type: ignore[arg-type]


def test_no_model(stage: Stage) -> None:
    stage.app.state.llm_profiles.set_enabled(1, False)
    stage.talk()
    assert stage.messages()[-1].values == {"reason": "profile_off"}


def test_nothing_private_in_the_log(stage: Stage) -> None:
    with capture_logs() as logs:
        stage.talk(
            use("draft_set", {"name": "Geheimnis", "fields": "Geheimnis"}),
            use("geheimnis"),
            use("suggest_selection", {"wish": "Geheimnis", "among": "all"}),
            say("Geheimnis"),
            text="Geheimnis",
        )
    assert "geheimnis" not in str(logs).casefold()
    assert SITE not in str(logs)


def test_the_end_of_a_reading_is_told_after_a_restart(stage: Stage) -> None:
    """Without a call of the model, and to it with the next message."""
    state = stage.app.state
    state.sources.decide_node(stage.source_id, "e.example/blog/", "", True)
    stage.play(
        *(use("suggest_reading", {"what": "new", "file": "csv"}), say("Bitte."), say("Es läuft.")),
        say("Unter Ergebnisse.", lambda sent: _has(sent, "Wo ist meine Datei?")),
    )

    async def test() -> None:
        async with stage.running():
            await stage.ask()
            (card,) = stage.cards()
            await asyncio.to_thread(state.proposals.confirm, card.id, BEN)
            await stage.until(lambda: stage.messages()[-1].text == "Es läuft.")
            await stage.idle()
            assert stage.view().is_reading
        state.queue.cancel(1)
        async with stage.running():
            await stage.until(lambda: "reading_over" in events(stage))
            await asyncio.sleep(0.05)
            assert not stage.view().is_reading
            assert len(stage.script.sent) == 3
            await stage.ask("Wo ist meine Datei?")

    run(test())
    stage.script.done()
    assert events(stage) == ["proposal_accepted", "reading_over"]
    told = " ".join(stage.script.sent[-1].texts)
    assert "reading was stopped" in told
    assert "Pages read: 0" in told
    assert "a card here" not in told  # there is nothing for one
    assert '"Ergebnisse" ("Results")' in str(stage.script.sent[-1].messages[0])


def test_the_end_of_an_update_is_told(stage: Stage) -> None:
    update_id = stage.app.state.updates.begin(stage.source_id, BEN)
    with stage.database.write() as session:
        card = stage.app.state.proposals.add(
            *(session, "reading", {"what": "update", "pages": 3, "minutes": 1}),
            source_id=stage.source_id,
            by=BEN,
            chat_id=stage.chat_id,
        )
        row = session.get_one(Proposal, card)
        row.state, row.result = "accepted", {"reads": {"update": update_id}}
    stage.chats.tell_readings()
    assert events(stage) == []
    with stage.database.write() as session:
        one = session.get_one(Update, update_id)
        one.state, one.counts, one.finished_at = "done", {"new": 2, "failed": 1}, stage.clock()
    stage.chats.tell_readings()
    (told,) = [one for one in stage.messages() if one.event == "reading_over"]
    assert (told.values["state"], told.values["figures"]["new"]) == ("done", 2)
    assert told.values["source_id"] == stage.source_id


def test_the_hits_on_a_topic_need_no_selection(stage: Stage) -> None:
    order = SearchOrder(("Optik",), allowed=("a.example",), take="all")
    with stage.database.write() as session:
        session.get_one(Source, stage.source_id).search = order.stored()
        search = Discovery(
            **{"source_id": stage.source_id, "state": "finished", "found": 3, "warnings": []},
            **{"created_at": stage.clock(), "finished_at": stage.clock()},
        )
        session.add(search)
        session.flush()
        chat = session.get_one(Chat, stage.chat_id)
        chat.state, chat.waits_for = "waiting", {"discovery": search.id}
    stage.play(say("Gut.", lambda sent: _has(sent, "Pages found: 3. They are selected already")))

    async def test() -> None:
        async with stage.running():
            await stage.idle()

    run(test())
    stage.script.done()


def test_a_search_at_its_limit_is_told_to_the_model(stage: Stage) -> None:
    with stage.database.write() as session:
        search = Discovery(
            **{"source_id": stage.source_id, "state": "finished", "found": 10_000},
            **{"warnings": ["max_pages_reached"], "created_at": stage.clock()},
            finished_at=stage.clock(),
        )
        session.add(search)
        session.flush()
        chat = session.get_one(Chat, stage.chat_id)
        chat.state, chat.waits_for = "waiting", {"discovery": search.id}
    stage.play(
        use("show_source", {}, check=lambda sent: _has(sent, "stopped at a limit")),
        say("Es gibt mehr.", lambda sent: _has(sent, "10000 found", "stopped at a limit")),
    )

    async def test() -> None:
        async with stage.running():
            await stage.idle()

    run(test())
    stage.script.done()
    (over,) = [one for one in stage.messages() if one.event == "search_over"]
    assert over.values["limits"] == ["max_pages_reached"]

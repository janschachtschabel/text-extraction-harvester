"""A chat with the real judgements: one scripted endpoint plays both models."""

import asyncio
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from chat.conftest import BEN, PATHS, RealStage, run
from chat.test_dialog import is_valid
from chat.test_service import _has
from conftest import Clock
from fakes.chat import Script, Step, say, use
from fakes.llm import FakeLlm, Reply
from harvester.llm.caller import Cap
from harvester.selection import service as module
from harvester.selection.models import Judgement
from harvester.sources.errors import SourceNotFoundError
from selection.oracle import answer, asks_for, between, user_text

ARTICLES = {"wish": "alle Artikel", "among": "all"}
MAGAZINE = [f"/magazin/{one}" for one in ("artikel-1", "artikel-2", "anzeige-1")]


class Judge:
    """Takes the blog, leaves the shop, and looks at each page of the magazine."""

    def __init__(self, stage: RealStage, script: Script) -> None:
        self.stage, self.script = stage, script
        self.asked: list[str] = []
        self.hangs = False  # after the groups

    def __call__(self, body: dict[str, Any]) -> Reply:
        if "You are the assistant" in body["messages"][0]["content"]:
            return self.script(body)
        kind, text = asks_for(body), user_text(body)
        self.asked.append(kind)
        if kind == "groups":
            if self.hangs:
                self.stage.llm.latency = 30
            rows = re.findall(r"^(\d+)\. (\S+)", between(text, "groups"), re.M)
            said = {"blog": "take", "magazin": "mixed"}
            return answer(
                {
                    "groups": [
                        {
                            "n": int(number),
                            "verdict": said.get(node.split("/")[1], "leave"),
                            "reason": "Grund",
                        }
                        for number, node in rows
                    ]
                }
            )
        pages = re.findall(r"^(\d+)\. (.*)$", between(text, "pages"), re.M)
        fits = {int(number): "artikel" in line for number, line in pages}
        return answer(
            {
                "take": [number for number, fit in fits.items() if fit],
                "leave": [number for number, fit in fits.items() if not fit],
                **{"unsure": [], "why_leave": "Werbung", "why_unsure": ""},
            }
        )


@pytest.fixture
def stage(app: FastAPI, llm: FakeLlm, clock: Clock, tmp_path: Path) -> RealStage:
    stage = RealStage(app, llm, clock)
    # With titles, so that no page has to be read to know what it is.
    paths = [*PATHS, *MAGAZINE]
    stage.find(stage.source_id, *paths, titles=[f"Seite {one}" for one in paths])
    return stage


def play(stage: RealStage, *steps: Step) -> Judge:
    judge = Judge(stage, stage.play(*steps))
    stage.llm.reply = judge
    return judge


@pytest.mark.parametrize("way", ["native", "steps"])
def test_from_one_sentence_to_the_selected_pages(stage: RealStage, way: str) -> None:
    stage.app.state.llm_caller.note_tools(way)
    judge = play(
        stage,
        use("list_groups", {"folder": None}),
        use(
            "suggest_selection",
            ARTICLES,
            check=lambda sent: _has(sent, "e.example/blog/ | 3 pages", "e.example/magazin/ | 3"),
        ),
        say(
            "Hier ist die Auswahl.",
            lambda sent: _has(sent, "takes 5 pages", "leaves 4 out", "0 wait"),
        ),
        say("Fertig.", lambda sent: _has(sent, "has confirmed", "selected 5")),
    )
    judge.hangs = True
    before = stage.snapshot()

    async def test() -> None:
        async with stage.running():
            await asyncio.to_thread(stage.send, "erschließe alle Artikel")
            await stage.until(lambda: judge.asked and len(stage.llm.bodies) == 4)
            assert (stage.view().state, stage.view().waits) == ("waiting", "judgement")
        # The process ends while the pages of the magazine are asked about.
        judge.hangs, stage.llm.latency = False, 0
        async with stage.running():
            await stage.idle()
            assert stage.snapshot() == before
            (card,) = stage.cards()
            await asyncio.to_thread(stage.app.state.proposals.confirm, card.id, BEN)
            await stage.until(lambda: stage.messages()[-1].text == "Fertig.")

    run(test())
    judge.script.done()
    assert {one.way for one in judge.script.sent} == {way}
    assert judge.asked == ["groups", "pages"]  # of the open call nothing had come yet
    decisions = stage.decisions()
    taken = {path for path, one in decisions.items() if one == "selected"}
    assert taken == {"/blog/1", "/blog/2", "/blog/3", *MAGAZINE[:2]}
    assert "open" not in decisions.values()
    assert [(one.kind, one.state) for one in stage.cards()] == [("selection", "accepted")]
    with stage.database.read() as session:
        assert session.scalar(select(func.count()).select_from(Judgement)) == 1


def test_the_card_of_a_judgement_that_goes_on(
    stage: RealStage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Begun with the button of a card, so no answer of the model waits for it."""
    monkeypatch.setattr(module, "CAP", Cap(Decimal(1), 10**6, 1))
    judge = play(
        stage,
        use("suggest_selection", ARTICLES),
        say("Ein Teil fehlt noch."),
        say("Gern.", lambda sent: _has(sent, "Danke")),
    )

    async def test() -> None:
        async with stage.running():
            await stage.ask("Alle Artikel")
            first = stage.selection.latest(stage.source_id)
            assert first.can_go_on
            begin = stage.selection.begin
            again = await asyncio.to_thread(
                lambda: begin(stage.source_id, BEN, "", chat_id=stage.chat_id, goes_on=first.id)
            )
            await stage.until(lambda: stage.selection.get(again).finished_at)
            await asyncio.sleep(0.05)
            assert stage.view().state == "idle"
            assert len(judge.script.sent) == 2  # which costs nothing in the chat
            await stage.ask("Danke")

    run(test())
    judge.script.done()
    named = [one for one in stage.messages() if one.proposal_id]
    assert [(one.role, one.event) for one in named] == [
        ("tool", None),
        ("event", "proposal_added"),
    ]
    assert [one.state for one in stage.cards()] == ["replaced", "open"]
    assert named[1].values["kind"] == "selection"
    last = judge.script.sent[-1]
    is_valid(last.messages)
    assert any("new card" in text for text in last.texts)


def test_a_chat_takes_its_open_judgements_along(stage: RealStage) -> None:
    """Also one that it does not wait for. Its card would be there for everybody."""

    async def test() -> None:
        async with stage.running():
            stage.llm.latency = 30
            one = await asyncio.to_thread(
                lambda: stage.selection.begin(stage.source_id, BEN, "x", chat_id=stage.chat_id)
            )
            await stage.until(lambda: stage.llm.bodies)
            await asyncio.to_thread(stage.chats.remove, stage.chat_id, BEN)
            assert stage.selection.get(one).state == "cancelled"

    run(test())


def test_the_source_goes_while_its_pages_are_judged(stage: RealStage) -> None:
    judge = play(
        stage,
        use("suggest_selection", ARTICLES),
        say("Die Quelle ist weg.", lambda sent: _has(sent, "source was removed")),
    )

    async def test() -> None:
        async with stage.running():
            stage.llm.latency = 1
            await asyncio.to_thread(stage.send)
            await stage.until(lambda: stage.view().waits == "judgement")
            await asyncio.to_thread(stage.app.state.sources.remove, stage.source_id, BEN)
            await stage.idle()
            with pytest.raises(SourceNotFoundError):
                stage.app.state.sources.get(stage.source_id)

    run(test())
    judge.script.done()


def test_the_judging_goes_on_at_the_cap_of_the_chat(
    stage: RealStage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No card that is the same as before, and the chat says what would help."""
    monkeypatch.setattr(module, "CAP", Cap(Decimal(1), 10**6, 1))
    judge = play(
        stage,
        use("suggest_selection", ARTICLES),
        say("Ein Teil fehlt noch."),
        say("Gern.", lambda sent: _has(sent, "Danke")),
    )

    async def go_on() -> None:
        before = stage.selection.latest(stage.source_id)
        begin = stage.selection.begin
        one = await asyncio.to_thread(
            lambda: begin(stage.source_id, BEN, "", chat_id=stage.chat_id, goes_on=before.id)
        )
        await stage.until(lambda: stage.selection.get(one).finished_at)

    async def test() -> None:
        async with stage.running():
            await stage.ask("Alle Artikel")
            stage.set_chat(cap=Decimal("0.000001"))
            await go_on()
            assert [one.state for one in stage.cards()] == ["open"]
            assert stage.messages()[-1].event == "judging_stopped"
            assert stage.view().cap_reached
            await asyncio.to_thread(stage.chats.raise_cap, stage.chat_id, BEN, Decimal("0.000001"))
            assert not stage.view().cap_reached
            await go_on()
            assert [one.state for one in stage.cards()] == ["replaced", "open"]
            assert stage.messages()[-1].values.get("left_out") is None
            await stage.ask("Danke")

    run(test())
    judge.script.done()
    assert any("limit of this chat" in text for text in judge.script.sent[-1].texts)

"""Search orders that take what fits: the model judges new hits without a button."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import select

from fakes.llm import FakeLlm, Reply, failure
from fakes.worker import FakeWorker
from harvester.db import Database
from harvester.llm.caller import Cap
from harvester.proposals.models import Proposal
from harvester.secrets import SecretBox
from harvester.selection import question
from harvester.selection import service as module
from harvester.sources.models import Discovery
from harvester.sources.search import SearchOrder, Take
from harvester.sources.service import FoundPage, SourceDraft
from harvester.updates.models import Update
from selection.oracle import answer, between, user_text
from speed import WHOLE
from updates.setting import Updates

URL = "https://hits.example/{}".format


def verdicts(body: dict[str, Any]) -> Reply:
    """By the address: "gut" fits, "schlecht" does not, and of the others it knows nothing."""
    lines = dict(line.split(". ", 1) for line in between(user_text(body), "pages").split("\n"))
    words = {"take": "gut", "leave": "schlecht", "unsure": "offen"}
    found = {
        verdict: [int(number) for number, line in lines.items() if word in line]
        for verdict, word in words.items()
    }
    return answer(found | {"why_leave": "Ein Termin", "why_unsure": "Unklar"})


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        fake.reply = verdicts
        yield fake


@pytest.fixture
def tools(database: Database, secrets: SecretBox, llm: FakeLlm) -> Updates:
    return Updates(database, secrets, llm)


@pytest.fixture
def fake(tools: Updates) -> Iterator[FakeWorker]:
    with tools.fake() as fake:
        fake.rate_limit_per_minute = None
        tools.register(fake)
        yield fake


def run(test: Callable[[], Awaitable[None]], seconds: float = WHOLE) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(seconds):
            await test()

    asyncio.run(bounded())


def order(tools: Updates, take: Take = "fitting", wish: str | None = "Alle Artikel") -> int:
    search = SearchOrder(("klima",), take=take)
    draft = SourceDraft("search", search=search, pages_per_minute=6000, pages_at_once=200)
    return tools.sources.create(draft, 1, wish=wish)


def found(tools: Updates, source_id: int) -> dict[str, tuple[str, str | None]]:
    return {path: (one.decision, one.doubt) for path, one in tools.pages(source_id).items()}


def visited(fake: FakeWorker) -> list[str]:
    paths = sorted(one.url.split("/", 3)[3] for one in fake.visits)
    fake.visits.clear()
    return paths


def test_only_what_fits_is_read_day_by_day(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        async with tools.running():
            fake.hits["klima"] = [URL("gut1"), URL("schlecht1"), URL("offen1")]
            first = await tools.update(source_id)
            assert (first.state, first.hits_note, first.is_judging) == ("done", None, False)
            assert visited(fake) == ["gut1"]
            assert found(tools, source_id) == {
                "gut1": ("selected", None),
                "schlecht1": ("open", "Ein Termin"),
                "offen1": ("open", "Unklar"),
            }
            tools.sources.decide_pages(source_id, [2], take=False)

            # The next day brings one of each once more; only the new ones are asked about.
            fake.hits["klima"] += [URL("gut2"), URL("schlecht2")]
            await tools.later(days=1)
            second = await tools.update(source_id)
            assert second.state == "done"
            assert visited(fake) == ["gut1", "gut2"]
            last = user_text(llm.bodies[-1])
            assert ("gut2" in last, "gut1" in last, "schlecht1" in last) == (True, False, False)
            now = found(tools, source_id)
            # Whatever a user has left out never comes back.
            assert now["schlecht1"] == ("rejected", None)
            assert (now["gut2"], now["schlecht2"]) == (("selected", None), ("open", "Ein Termin"))

            # And a day without anything new costs nothing.
            calls = len(llm.bodies)
            await tools.later(days=1)
            await tools.update(source_id)
            assert len(llm.bodies) == calls
        with tools.database.read() as session:
            assert session.scalars(select(Proposal)).all() == []
        assert "Alle Artikel" in json.dumps(llm.bodies[0])

    run(test)


def test_the_endpoint_is_down(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        async with tools.running():
            fake.hits["klima"] = [URL("gut1")]
            await tools.update(source_id)
            visited(fake)
            fake.hits["klima"] += [URL("gut2")]
            llm.failures = [failure(500) for _ in range(20)]
            await tools.later(days=1)
            second = await tools.update(source_id)
            assert (second.state, second.hits_note) == ("done", "server")
            assert visited(fake) == ["gut1"]
            assert found(tools, source_id)["gut2"] == ("open", None)

            # The next one makes up for it.
            llm.failures = []
            await tools.later(days=1)
            third = await tools.update(source_id)
            assert (third.state, third.hits_note) == ("done", None)
            assert found(tools, source_id)["gut2"] == ("selected", None)

    run(test)


def test_without_a_profile(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("gut1")]
        (profile,) = tools.profiles.list()
        tools.profiles.remove(profile.id)
        async with tools.running():
            view = await tools.update(source_id)
        assert (view.state, view.hits_note) == ("done", "no_profile")
        assert found(tools, source_id) == {"gut1": ("open", None)}
        assert llm.bodies == []

    run(test)


def test_at_the_cap(
    tools: Updates, fake: FakeWorker, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "CAP", Cap(usd=module.CAP.usd, tokens=500_000, calls=1))

    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL(f"gut{n:03}") for n in range(50)]
        monkeypatch.setattr(question, "PAGES_PER_CALL", 20)
        async with tools.running():
            view = await tools.update(source_id)
        assert (view.state, view.hits_note) == ("done", "cap")
        decisions = [one.decision for one in tools.pages(source_id).values()]
        assert (decisions.count("selected"), decisions.count("open")) == (20, 30)

    run(test)


def test_after_a_search_without_an_update(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        fitting, review = order(tools), order(tools, "review")
        fake.hits["klima"] = [URL("gut1"), URL("schlecht1"), URL("offen1")]
        async with tools.running():
            for one in (fitting, review):
                tools.discoveries.begin(one, 1)
            await tools.sees(lambda: found(tools, fitting).get("gut1") == ("selected", None))
            await tools.passes(60)
            assert found(tools, fitting)["schlecht1"] == ("open", "Ein Termin")
            assert {one for one, _ in found(tools, review).values()} == {"open"}
            assert len(llm.bodies) == 1
            assert visited(fake) == []

            # After an error it waits for the next search.
            fake.hits["klima"] += [URL("gut2")]
            llm.failures = [failure(500) for _ in range(3)]
            tools.discoveries.begin(fitting, 1)
            await tools.sees(lambda: _state(tools, fitting) == "failed")
            calls = len(llm.bodies)
            await tools.passes(600)
            assert len(llm.bodies) == calls

    run(test)


def _state(tools: Updates, source_id: int) -> str:
    view = tools.judgements.latest(source_id)
    assert view is not None
    assert view.automatic
    return view.state


def test_a_restart_and_a_cancelled_update(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("gut1")]
        llm.latency = 1

        def is_judging() -> bool:
            return tools.view(1).is_judging

        async with tools.running():
            update_id = tools.updates.begin(source_id, 1)
            await tools.until(is_judging)
        async with tools.running():
            assert is_judging()
            view = await tools.over(update_id)
            assert view.state == "done"
            assert found(tools, source_id) == {"gut1": ("selected", None)}

            fake.hits["klima"] += [URL("gut2")]
            second = tools.updates.begin(source_id, 1)
            await tools.until(lambda: tools.view(second).is_judging)
            tools.updates.cancel(second)
            view = await tools.over(second)
            assert view.state == "cancelled"
            assert _state(tools, source_id) == "cancelled"
            assert found(tools, source_id)["gut2"] == ("open", None)

    run(test)


def test_a_judgement_of_a_user_comes_first(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("gut1")]
        async with tools.running():
            own = tools.judgements.begin(source_id, 1, "Artikel")
            view = await tools.update(source_id)
            assert view.state == "done"
            assert tools.judgements.get(own).state == "done"
            assert found(tools, source_id) == {"gut1": ("selected", None)}

    run(test)


def test_a_cancelled_update_costs_nothing(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        async with tools.running():
            fake.hits["klima"] = [URL("gut1")]
            llm.failures = [failure(500) for _ in range(20)]
            await tools.update(source_id)
            assert found(tools, source_id)["gut1"] == ("open", None)
            llm.failures = []
            calls = len(llm.bodies)

            await tools.later(days=1)
            second = tools.updates.begin(source_id, 1)
            await tools.until(lambda: tools.view(second).state == "finding")
            tools.updates.cancel(second)
            assert (await tools.over(second)).state == "cancelled"
            await tools.passes(60)
            assert len(llm.bodies) == calls
            assert found(tools, source_id)["gut1"] == ("open", None)

    run(test)


@pytest.mark.parametrize(
    ("state", "of_update", "begins"),
    [
        ("finished", False, True),
        ("finished", True, False),  # the update was cancelled before it had them judged
        ("cancelled", False, False),
        ("failed", False, False),
    ],
)
def test_which_searches_are_followed_by_a_judgement(
    tools: Updates, state: str, of_update: bool, begins: bool
) -> None:
    source_id = order(tools)
    now = tools.time()
    with tools.database.write() as session:
        tools.sources.add_hits(session, source_id, [FoundPage(URL("gut"), "search:klima")], 10)
        search = Discovery(source_id=source_id, state=state, created_at=now, finished_at=now)
        session.add(search)
        session.flush()
        if of_update:
            session.add(
                Update(
                    **{"source_id": source_id, "trigger": "user", "state": "cancelled"},
                    **{"read_all": False, "counts": {}, "created_at": now, "finished_at": now},
                    discovery_id=search.id,
                )
            )
    tools.judgements._begin_for_new_hits()
    assert (tools.judgements.latest(source_id) is not None) == begins


def test_no_usable_answer(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("gut1")]
        llm.reply = lambda _: Reply("garbage")
        async with tools.running():
            view = await tools.update(source_id)
        assert (view.state, view.hits_note) == ("done", "no_answer")
        assert found(tools, source_id) == {"gut1": ("open", None)}

    run(test)


def test_somebody_cancels_the_judgement(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("gut1")]
        llm.latency = 1
        async with tools.running():
            update_id = tools.updates.begin(source_id, 1)
            await tools.until(lambda: tools.view(update_id).is_judging)
            judgement = tools.judgements.latest(source_id)
            assert judgement is not None
            tools.judgements.cancel(judgement.id)
            view = await tools.over(update_id)
        assert (view.state, view.hits_note) == ("done", "cancelled")

    run(test)


def test_the_wish_changes_during_the_judgement(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    """What does not fit the old wish may fit the new one."""

    async def test() -> None:
        source_id = order(tools)
        fake.hits["klima"] = [URL("schlecht1")]

        def reply(body: dict[str, Any]) -> Reply:
            tools.set_source(source_id, wish="Alle Termine")
            return verdicts(body)

        llm.reply = reply
        async with tools.running():
            await tools.update(source_id)
        assert found(tools, source_id) == {"schlecht1": ("open", None)}

    run(test)

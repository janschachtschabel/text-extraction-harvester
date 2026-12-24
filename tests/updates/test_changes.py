"""The history of a record: what a reading, the metadata and a language model write into it."""

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from fakes.llm import FakeLlm, Reply, failure
from fakes.worker import FakeWorker
from harvester.db import Database
from harvester.metadata.definition import parse_definition
from harvester.queue.models import Run
from harvester.secrets import SecretBox
from harvester.sources.service import SourceMetadata
from harvester.updates.models import Change
from harvester.updates.report import Difference, content_difference, store_differences
from llm.setting import page_of
from llm.tools import field
from sourcing import insert_records
from speed import WHOLE
from updates.setting import Updates, text

URL = "https://list.example/{}".format
TITLE = field("t", page_sources=["title"], origins=["page"])
SHORT = field("s", origins=["llm"])


def set_text(fake: FakeWorker, path: str, content: str, title: str = "Titel") -> None:
    fake.outcomes[URL(path)] = text(content, title)


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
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


def run(test: Any) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def jobs(tools: Updates) -> list[tuple[str, int, int]]:
    """State, records and those that wait, of each job."""
    found = reversed(tools.jobs.list(1))
    return [(one.state, one.records, one.waiting if one.state != "stopped" else 0) for one in found]


# The two sides


def test_the_texts_around_their_first_difference() -> None:
    old, new = content_difference("a\n\nb", 2, "a b c", 3)
    assert (old, new) == ({"words": 2, "text": "a b"}, {"words": 3, "text": "a b c"})
    long = "wort " * 100_000
    old, new = content_difference(f"{long}alt {long}", 1, f"{long}neu {long}", 2)
    assert len(old["text"]) == len(new["text"]) == 300
    assert old["text"].index("alt") == new["text"].index("neu") == 60
    assert content_difference("", 0, "x", 1)[0] == {"words": 0, "text": ""}


# The metadata


def test_a_field_that_the_page_has_changed(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        set_text(fake, "a", "Text", "Eins")
        source_id = tools.list_of("a")
        set_id = tools.use_set(source_id, TITLE)
        async with tools.running():
            await tools.update(source_id)
            tools.compute()
            assert tools.changes() == []  # nothing was there before
            set_text(fake, "a", "Text", "Zwei")
            second = await tools.update(source_id)
            tools.compute()
            assert tools.changes() == [("a", "t", "Eins", "Zwei"), ("a", "title", "Eins", "Zwei")]
            (change,) = (one for one in tools.updates.history(1).items if one.key == "t")
            assert change.new == {"value": "Zwei", "origin": "page"}
            assert (change.update_id, change.run_id) == (second.id, second.run_id)

            # A new set, and "Neu berechnen", say nothing about the page.
            edits = tools.metadata.get_set(set_id).edits
            other = parse_definition({"fields": [TITLE, SHORT]})
            tools.metadata.save(set_id, other, "S", "", expected_edits=edits)
            fixed = SourceMetadata(set_id, fixed_values={"t": "Fest"})
            tools.sources.change_metadata(source_id, fixed, 1)
            assert tools.computing.recompute(source_id) == 1
            tools.compute()
            assert len(tools.changes()) == 2
            await tools.update(source_id)
            tools.compute()
            assert len(tools.changes()) == 2

    run(test)


# The language model


def answers(llm: FakeLlm, prefix: str = "Kurz") -> None:
    llm.reply = lambda body: Reply(json.dumps({"f1": f"{prefix} {page_of(body)}"}))


def with_llm(tools: Updates, *paths: str, cap: str | None = None) -> int:
    source_id = tools.list_of(*paths)
    tools.use_set(source_id, TITLE, SHORT)
    tools.set_source(source_id, llm_enabled=True, llm_cap=cap and Decimal(cap))
    return source_id


def test_only_changed_pages_are_described_again(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    async def test() -> None:
        for path in ("a", "b"):
            set_text(fake, path, f"Text {path}", path)
        answers(llm)
        source_id = with_llm(tools, "a", "b")
        async with tools.running():
            first = await tools.update(source_id)
            assert (first.state, first.ai_note, len(llm.bodies)) == ("done", None, 2)
            second = await tools.update(source_id)
            assert (second.llm_job_id, len(llm.bodies)) == (None, 2)
            await tools.passes(5)
            tools.compute()
            assert tools.changes() == []  # the first answer belongs to the first reading

            tools.records.set_manual(2, "s", "Von Hand", 1)
            answers(llm, "Neu")
            for path in ("a", "b"):
                set_text(fake, path, f"Anderer Text {path}", path)
            third = await tools.update(source_id)
            assert len(llm.bodies) == 4 - 1  # the field of the second one is filled by hand
            await tools.passes(5)
            tools.compute()
        changes = [one for one in tools.changes() if one[1] != "content"]
        assert changes == [("a", "s", "Kurz a", "Neu a")]
        history = tools.updates.history(1).items
        assert {one.update_id for one in history} == {third.id}

    run(test)


def test_the_first_answer_is_no_change_of_the_page(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    async def test() -> None:
        set_text(fake, "a", "Text", "a")
        source_id = with_llm(tools, "a")
        tools.set_source(source_id, llm_enabled=False)
        answers(llm)
        async with tools.running():
            await tools.update(source_id)
            await tools.passes(5)
            tools.compute()
            tools.set_source(source_id, llm_enabled=True)
            set_text(fake, "a", "Ein anderer Text", "a")
            await tools.update(source_id)
            await tools.passes(5)
            tools.compute()
            assert tools.records.get(1).metadata.fields[1].value  # the model has said something
            assert [key for _, key, *_ in tools.changes()] == ["content"]

            # Nothing in the second answer, then something in the third one: that is a change.
            llm.reply = lambda _: Reply(json.dumps({"f1": None}))
            set_text(fake, "a", "Noch ein Text", "a")
            await tools.update(source_id)
            await tools.passes(5)
            tools.compute()
            answers(llm, "Neu")
            set_text(fake, "a", "Und noch einer", "a")
            await tools.update(source_id)
            await tools.passes(5)
            tools.compute()
        sides = [one[2:] for one in tools.changes() if one[1] == "s"]
        assert sides == [("Kurz a", None), (None, "Neu a")]

    run(test)


def test_the_text_of_an_error_costs_little(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        paths = [f"p{n}" for n in range(8)]
        for path in paths:
            set_text(fake, path, f"Text {path}", path)
        answers(llm)
        source_id = with_llm(tools, *paths)
        async with tools.running():
            await tools.update(source_id)
            assert len(llm.bodies) == 8
            for path in paths:
                set_text(fake, path, "Wir sind bald zurück", "Wartung")
            view = await tools.update(source_id)
            assert tools.figures(view.id) == {"changed": 3, "failed": 5}
            assert len(llm.bodies) == 8 + 3

    run(test)


def test_what_is_the_same_in_the_end_is_no_change(tools: Updates, database: Database) -> None:
    """Between the reading and the answer of the model a value may be missing for a moment."""
    source_id = tools.list_of("a")
    with database.write() as session:
        row = {"page_id": 1, "source_id": source_id, "status": "new", "state": "success"}
        row |= {"word_count": 1, "format": "text", "content_hash": "h", "content": "x"}
        moments = ("first_read_at", "last_changed_at", "last_checked_at")
        insert_records(session, [row | dict.fromkeys(moments, tools.time())])
        run_id = add_run(session, source_id, tools)

    def note(old: Any, new: Any) -> list[tuple[Any, Any]]:
        sides = (one and {"value": one, "origin": "llm"} for one in (old, new))
        with database.write() as session:
            store_differences(session, [Difference(1, run_id, "s", *sides)], tools.time())
        with database.read() as session:
            found = session.query(Change).all()
            return [(one.old and one.old["value"], one.new and one.new["value"]) for one in found]

    assert note("A", None) == [("A", None)]
    assert note(None, "B") == [("A", "B")]
    assert note("B", "A") == []


def add_run(session: Any, source_id: int, tools: Updates) -> int:
    run = Run(
        **{"title": "R", "kind": "harvest", "state": "finished", "contract": False},
        **{"options": {}, "pages_per_minute": 1, "pages_at_once": 1},
        **{"created_at": tools.time(), "source_id": source_id},
    )
    session.add(run)
    session.flush()
    return run.id


def test_an_update_ends_at_the_limit_and_leaves_one_paused_job(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    async def test() -> None:
        paths = [f"p{n}" for n in range(6)]
        answers(llm)
        source_id = with_llm(tools, *paths, cap="0.0001")  # two calls
        async with tools.running():
            for day in range(3):
                for path in paths:
                    set_text(fake, path, f"Text {path} vom Tag {day}", path)
                began = tools.time()
                view = await tools.update(source_id)
                assert (view.state, view.ai_note, view.error_code) == ("done", "cap", None)
                # Generous: this clock runs ahead of the threads on a busy machine.
                assert tools.time() - began < timedelta(hours=1)
                assert view.figures.changed == (6 if day else 0)
                await tools.later(days=1)
            found = jobs(tools)
            assert [state for state, *_ in found] == ["stopped", "stopped", "paused"]
            spent = [one.cost for one in tools.jobs.list(source_id)]
            assert all(one is not None and one <= Decimal("0.0001") for one in spent)
            # Nothing has changed, so nothing is asked, also not what still waits.
            calls = len(llm.bodies)
            view = await tools.update(source_id)
            assert (view.ai_note, len(llm.bodies)) == (None, calls)
            assert jobs(tools) == found

    run(test)


def test_what_still_waits_moves_into_the_newer_paused_job(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    async def test() -> None:
        paths = [f"p{n}" for n in range(4)]
        for path in paths:
            set_text(fake, path, f"Text {path}", path)
        llm.key, key = "sk-another", llm.key
        source_id = with_llm(tools, *paths)
        async with tools.running():
            first = await tools.update(source_id)
            assert first.ai_note == "auth"
            assert jobs(tools) == [("paused", 4, 4)]
            set_text(fake, "p0", "Anders", "p0")
            second = await tools.update(source_id)
            assert second.ai_note == "auth"
            assert jobs(tools) == [("stopped", 0, 0), ("paused", 4, 4)]

            # What a user has paused stays theirs.
            llm.key = key
            assert second.llm_job_id
            tools.jobs.resume(second.llm_job_id)
            tools.jobs.pause(second.llm_job_id)
            llm.key = "sk-another"
            set_text(fake, "p1", "Anders", "p1")
            await tools.update(source_id)
            assert [state for state, *_ in jobs(tools)] == ["stopped", "paused", "paused"]
            assert tools.jobs.get(second.llm_job_id).reason == "user"

    run(test)


def test_a_page_that_the_endpoint_refuses_every_day_leaves_one_job(
    tools: Updates, fake: FakeWorker, llm: FakeLlm
) -> None:
    async def test() -> None:
        source_id = with_llm(tools, "a", "b")
        set_text(fake, "b", "Text b", "b")
        answers(llm)
        refuses = True
        usual = llm._answer
        llm._answer = lambda request, body: (  # type: ignore[method-assign]
            failure(400) if refuses and page_of(body) == "a" else usual(request, body)
        )
        async with tools.running():
            for day in range(4):
                set_text(fake, "a", f"Tag {day}", "a")
                view = await tools.update(source_id)
                assert view.state == "done"
                await tools.later(days=1)
            open_ = [one for one in tools.jobs.list(source_id) if one.state in ("active", "paused")]
            assert [(one.records, one.waiting) for one in open_] == [(1, 1)]
            assert view.ai_note == "bad_request"

            # Another day the endpoint takes it: the old job has nothing left to ask.
            refuses = False
            set_text(fake, "a", "Endlich", "a")
            view = await tools.update(source_id)
            assert (view.state, view.ai_note) == ("done", None)
            assert {state for state, *_ in jobs(tools)} == {"stopped", "done"}

    run(test)


def test_a_restart_while_it_is_described(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        set_text(fake, "a", "Text", "a")
        answers(llm)
        source_id = with_llm(tools, "a")
        tools.set_source(source_id, llm_enabled=True)
        models, tools.fake_llm = tools.fake_llm, None
        async with tools.running():
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).state == "describing")
            await tools.passes(60)
            view = tools.view(update_id)
            assert (view.state, view.figures.new) == ("describing", 1)
        tools.fake_llm = models
        async with tools.running():
            assert (await tools.over(update_id)).state == "done"
        assert len(llm.bodies) == 1

    run(test)


def test_a_cancelled_update_asks_no_more(tools: Updates, fake: FakeWorker, llm: FakeLlm) -> None:
    async def test() -> None:
        set_text(fake, "a", "Text", "a")
        source_id = with_llm(tools, "a")
        tools.fake_llm = None
        async with tools.running():
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).state == "describing")
            tools.updates.cancel(update_id)
            await tools.passes(10)
        view = tools.view(update_id)
        assert (view.state, view.figures.new) == ("cancelled", 1)
        assert jobs(tools) == [("stopped", 1, 0)]

    run(test)

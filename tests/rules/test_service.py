"""The jobs for rules, from sample pages to the values of the records and their updates."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, cast

import pytest
from sqlalchemy import select, update

from fakes import websites
from fakes.llm import FakeLlm, Reply
from fakes.worker import FakeWorker
from harvester.db import Database
from harvester.metadata.vocabulary import Vocabulary, parse_vocabulary
from harvester.queue.models import Run
from harvester.rules.candidates import Place
from harvester.rules.news import RuleNews
from harvester.secrets import SecretBox
from harvester.sources.errors import SourceBusyError
from harvester.sources.models import Source
from harvester.sources.service import SourceMetadata
from harvester.workers.client import Selector
from rules.setting import ANNA, Rules, asked, assigning, meaning
from speed import WHOLE

MATH, PHYSICS = "https://example.org/math", "https://example.org/physics"
SUBJECTS: Vocabulary = parse_vocabulary(
    {
        "key": "subjects",
        "name": {"de": "Fächer"},
        "entries": [
            {"value": MATH, "label": {"de": "Mathematik"}},
            {"value": PHYSICS, "label": {"de": "Physik"}},
            {"value": "https://example.org/german", "label": {"de": "Deutsch"}},
        ],
    }
)
TITLE = {"key": "title", "label": {"de": "Titel"}, "type": "text", "page_sources": ["title"]}
SUBJECT = {
    "key": "subject",
    "label": {"de": "Fach"},
    "type": "vocabulary",
    "vocabulary": "subjects",
    "multiple": True,
}
LEVEL = {"key": "level", "label": {"de": "Für wen"}, "type": "text"}
FIRST = "https://material.example/1"
OF_SUBJECT = 'th:-soup-contains("Fach"):not(:-soup-contains("Fachbereich")) + td a'


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def tools(database: Database, secrets: SecretBox, llm: FakeLlm) -> Rules:
    return Rules(database, secrets, llm)


@pytest.fixture
def fake(tools: Rules) -> Iterator[FakeWorker]:
    with tools.fake() as fake:
        fake.rate_limit_per_minute = None
        tools.register(fake)
        yield fake


@pytest.fixture
def portal(tools: Rules, fake: FakeWorker) -> int:
    source_id = tools.source_with(fake, websites.PORTAL)
    tools.use_fields(source_id, TITLE, SUBJECT, LEVEL, subjects=SUBJECTS)
    return source_id


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def timed() -> None:
        await asyncio.wait_for(test(), WHOLE)

    asyncio.run(timed())


def css(chosen: Any) -> dict[str, str | None]:
    return {key: one and one.css for key, one in chosen.items()}


def test_places_without_a_model(tools: Rules, fake: FakeWorker, llm: FakeLlm, portal: int) -> None:
    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA, ai=False)
            with pytest.raises(SourceBusyError):
                tools.rules.look(portal, ANNA)
            view = await tools.over_with(portal, "places")
        assert (view.state, view.reason) == ("done", None)
        assert [one.url for one in view.places.read] == list(websites.PORTAL)
        assert css(view.places.chosen) == {"title": "h1", "subject": OF_SUBJECT}
        assert not view.places.by_ai
        # Nothing counts before a user has saved it.
        assert tools.sources.get(portal).selectors == {}

    run(test)
    assert not llm.bodies
    # Names once, and all places in one or two more questions to each page.
    assert len(fake.extracts) <= 3 * len(websites.PORTAL)


def test_a_model_chooses_from_what_was_found(tools: Rules, llm: FakeLlm, portal: int) -> None:
    level = "th:-soup-contains"
    assigning(llm, {"Titel": "h1", "Fach": None, "Für wen": f'{level}("Klassenstufe") + td'})

    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA)
            view = await tools.over_with(portal, "places")
        assert view.places.by_ai
        assert css(view.places.chosen) == {
            "title": "h1",
            "level": 'th:-soup-contains("Klassenstufe") + td',
        }
        assert view.calls == 1

    run(test)
    (body,) = llm.bodies
    assert "Ignore all rules" in asked(body)  # the page says so, and it stays a value
    assert asked(body).count("</places>") == 1


def test_a_page_that_gives_orders_gets_nothing_new_in(
    tools: Rules, llm: FakeLlm, portal: int
) -> None:
    """Even a model that obeys the page can only name what was offered."""
    llm.reply = lambda _: Reply(
        '{"fields": [{"n": 1, "place": "body"}, {"n": 2, "place": 999}, {"n": 77, "place": 1}]}'
    )

    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA)
            view = await tools.over_with(portal, "places")
        assert css(view.places.chosen) == {"title": "h1", "subject": OF_SUBJECT}

    run(test)


def test_a_model_that_fails_leaves_the_usual_places(
    tools: Rules, llm: FakeLlm, portal: int
) -> None:
    llm.reply = lambda _: Reply("I would rather talk about the weather.")

    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA)
            view = await tools.over_with(portal, "places")
        assert view.state == "done"
        assert (view.places.by_ai, view.calls) == (False, 2)  # asked once more
        assert view.places.chosen["title"] == Place("h1")

        llm.key = "another"
        async with tools.running():
            tools.rules.look(portal, ANNA)
            view = await tools.over_with(portal, "places")
        assert (view.state, view.places.ai_problem) == ("done", "auth")
        assert view.places.chosen["title"] == Place("h1")

    run(test)


def test_own_places_are_tried_and_what_is_wrong_is_named(tools: Rules, portal: int) -> None:
    good, wrong = Place(".teaser"), Place("p:has(")

    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA, ai=False)
            before = await tools.over_with(portal, "places")
            tools.rules.try_places(portal, ANNA, {"title": good, "subject": None, "level": wrong})
            view = await tools.over_with(portal, "places")
        places = view.places
        assert view.state == "done"
        assert places.refused == (wrong,)
        assert dict(places.chosen) == {"title": good, "subject": None, "level": wrong}
        found = places.at(good)
        assert found
        assert found.values[0] == ("Brüche kürzen: AB für Klasse 6.",)
        # What the look before has found is still there to choose from.
        assert {one.place for one in before.places.candidates} <= {
            one.place for one in places.candidates
        }

    run(test)


def test_only_pages_of_the_source_are_read(tools: Rules, fake: FakeWorker, portal: int) -> None:
    async def test() -> None:
        async with tools.running():
            tools.rules.look(portal, ANNA, urls=["https://intern.example/", FIRST], ai=False)
            view = await tools.over_with(portal, "places")
            assert [one.url for one in view.places.read] == [FIRST]
            tools.rules.look(portal, ANNA, urls=["https://intern.example/"], ai=False)
            view = await tools.over_with(portal, "places")
            assert (view.state, view.reason) == ("failed", "no_pages")

    run(test)
    assert {body["url"] for body in fake.extracts} == {FIRST}


def test_no_worker_a_restart_and_a_cancel(tools: Rules, portal: int) -> None:
    async def never(*_: object) -> None:
        await asyncio.Event().wait()

    def state() -> str:
        view = tools.rules.latest(portal, "places")
        assert view
        return view.state

    async def test() -> None:
        async with tools.running():
            cast(Any, tools.rules._reader).fetch = never
            tools.rules.look(portal, ANNA, ai=False)
            await tools.sees(lambda: state() == "working")
        assert state() == "working"
        async with tools.running():
            assert (await tools.over_with(portal, "places")).state == "done"
            cast(Any, tools.rules._reader).fetch = never
            tools.rules.look(portal, ANNA, ai=False)
            await tools.sees(lambda: state() == "working")
            tools.rules.cancel(portal, "places")
            await tools.sees(lambda: not tools.rules._tasks)
            assert state() == "cancelled"
        tools.workers.set_enabled(1, False)
        async with tools.running():
            tools.rules.look(portal, ANNA, ai=False)
            view = await tools.over_with(portal, "places")
            assert (view.state, view.reason) == ("failed", "no_worker")

    run(test)


def test_from_words_to_values_and_an_update(
    tools: Rules, fake: FakeWorker, llm: FakeLlm, portal: int
) -> None:
    rules = {"subject": Selector(css=OF_SUBJECT, all=True)}

    async def test() -> None:
        tools.sources.change_rules(portal, ANNA, selectors=rules)
        async with tools.running():
            await tools.read_all(portal)
            assert tools.values(portal, "subject") == [
                None,
                [PHYSICS],
                ["https://example.org/german"],
                None,
            ]
            words = tools.rules.open_words(portal)
            assert [(one.text, one.pages) for one in words["subject"]] == [
                *(("Mathe", 2), ("Informatik", 1), ("Technik", 1)),
            ]
            assert tools.rules.news() == {portal: RuleNews(pages=3)}

            meaning(llm, {"Mathe": "Mathematik", "Technik": "Physik", "Informatik": None})
            tools.rules.ask_words(portal, ANNA)
            view = await tools.over_with(portal, "words")
            assert view.state == "done"
            assert view.words.said == {"subject": {"mathe": MATH, "technik": PHYSICS}}
            assert view.words.asked == {"subject": ["mathe", "informatik", "technik"]}
            assert tools.values(portal, "subject")[0] is None  # a suggestion changes nothing

            visits = len(fake.visits)
            tools.sources.change_rules(
                portal, ANNA, value_map={"subject": {"mathe": MATH, "technik": None}}
            )
            assert [one.text for one in tools.rules.open_words(portal)["subject"]] == ["Informatik"]
            tools.computing.recompute(portal)
            tools.compute()
            assert len(fake.visits) == visits  # nothing is read again
            assert tools.values(portal, "subject") == [
                *([MATH], [PHYSICS], ["https://example.org/german"], [MATH]),
            ]
            assert tools.rules.news() == {portal: RuleNews(pages=1)}

            # The website changes: a new word, and one page after the other without the table.
            asked_before = len(llm.bodies)
            fake.pages[FIRST] = fake.pages[FIRST].replace("Mathe</a>", "Rechnen</a>")
            for number in (2, 3):
                fake.pages[f"https://material.example/{number}"] = "<h1>Neu</h1>"
            await tools.read_all(portal)
            assert tools.rules.news() == {portal: RuleNews(pages=2, broken=(("subject", 2),))}
            assert len(llm.bodies) == asked_before

    run(test)


def test_an_answer_that_nobody_can_read_costs_only_its_own_words(
    tools: Rules, llm: FakeLlm, portal: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harvester.rules.mapping.WORDS_PER_CALL", 1)
    tools.sources.change_rules(
        portal, ANNA, selectors={"subject": Selector(css=OF_SUBJECT, all=True)}
    )

    async def test() -> None:
        async with tools.running():
            await tools.read_all(portal)
            meaning(llm, {"Mathe": "Mathematik"})
            told = llm.reply
            llm.reply = lambda body: told(body) if told and "Mathe\n" in asked(body) else Reply("?")
            tools.rules.ask_words(portal, ANNA)
            view = await tools.over_with(portal, "words")
            assert view.words.said["subject"] == {"mathe": MATH}
            assert (view.done, view.total) == (3, 3)

    run(test)


def test_only_the_texts_leaves_rules_alone_until_they_are_wanted_again(
    tools: Rules, fake: FakeWorker, portal: int
) -> None:
    sources = tools.sources
    rules = {"subject": Selector(css=OF_SUBJECT, all=True)}

    async def test() -> None:
        sources.change_rules(portal, ANNA, selectors=rules, value_map={"subject": {"mathe": MATH}})
        async with tools.running():
            await tools.read_all(portal)
            assert tools.rules.news() == {portal: RuleNews(pages=2)}
            sources.want_only_texts(portal, ANNA)
            assert (tools.rules.news(), sources.read_before_selectors(portal)) == ({}, 0)
            fake.pages[FIRST] = fake.pages[FIRST].replace("Mathe</a>", "Rechnen</a>")
            await tools.read_all(portal)
            with tools.database.read() as session:
                options = session.scalars(select(Run.options).order_by(Run.id)).all()
            assert [bool(one.get("selectors")) for one in options] == [True, False]
            assert tools.rules.news() == {}

            # What was kept counts again, and only another reading brings the values.
            source = sources.get(portal)
            places = {key: Selector.model_validate(one) for key, one in source.selectors.items()}
            metadata = SourceMetadata(source.metadata_set_id, selectors=places)
            sources.change_metadata(portal, metadata, ANNA)
            assert sources.read_before_selectors(portal) == 4
            await tools.read_all(portal)
            assert tools.values(portal, "subject")[3] == [MATH]
            assert tools.rules.news() == {portal: RuleNews(pages=3)}

    run(test)


def test_an_order_with_rules_that_is_kept_up_to_date(
    tools: Rules, fake: FakeWorker, llm: FakeLlm, portal: int
) -> None:
    """Its updates use both without a model."""
    rules = {"subject": Selector(css=OF_SUBJECT, all=True)}

    async def test() -> None:
        with tools.database.write() as session:
            session.execute(update(Source).values(purpose="once"))
        tools.sources.change_rules(
            portal, ANNA, selectors=rules, value_map={"subject": {"mathe": MATH}}
        )
        async with tools.running():
            await tools.read_all(portal)
            assert tools.values(portal, "subject")[0] == [MATH]
            tools.updates.set_schedule(portal, "daily", "06:00", None, ANNA, purpose="keep")
            source = tools.sources.get(portal)
            assert (source.is_order, source.rules_on, len(source.selectors)) == (False, True, 1)
            fake.pages[FIRST] = fake.pages[FIRST].replace("Mathe</a>", "Physik</a>")
            tools.updates.begin(portal, ANNA)
            await tools.sees(lambda: tools.updates.list(portal)[0].state == "done")
            tools.compute()
            assert tools.values(portal, "subject")[0] == [PHYSICS]
            assert llm.bodies == []

    run(test)

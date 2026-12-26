"""Updates against fake workers over real HTTP, on a simulated clock."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import pytest
from sqlalchemy import func, select

from fakes.site import FakePage, FakeSite
from fakes.worker import FakeWorker, failed
from harvester.db import Database
from harvester.queue.models import Task
from harvester.records.service import RecordFilter
from harvester.secrets import SecretBox
from harvester.sources.errors import (
    AdminNeededError,
    NothingToReadError,
    OneTimeError,
    SourceBusyError,
    SourceNotFoundError,
)
from harvester.sources.models import Discovery
from harvester.sources.search import SearchOrder
from harvester.sources.service import FoundPage, PageFilter, SourceDraft
from harvester.updates import service as service_module
from harvester.updates.models import Change
from harvester.updates.schedule import ScheduleInputError
from harvester.updates.service import UpdateNotFoundError, UpdateOpenError
from speed import WHOLE
from updates.setting import HOME, HOST, SITEMAP, Updates, site, text

GONE = [failed("target_http_error", upstream_status=410)]
DOWN = [failed("target_http_error", upstream_status=503)]
FIELD = {"key": "t", "label": {"de": "F"}, "type": "text", "page_sources": ["title"]}


@pytest.fixture
def tools(database: Database, secrets: SecretBox) -> Updates:
    return Updates(database, secrets)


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


def visited(fake: FakeWorker) -> list[str]:
    """The paths that were read, and forget them."""
    paths = sorted(one.url.split("/", 3)[3] for one in fake.visits)
    fake.visits.clear()
    return paths


# Done when


def test_a_changed_website(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        old = {f"p{n:02}": "2026-01-01" for n in range(97)}
        fake.sites[HOST] = site(old | {"away": "2026-01-01"})
        for path in (*old, "away"):
            fake.outcomes[f"{HOME}{path}"] = text(f"Text von {path}", path)
        source_id = tools.website()
        tools.use_set(source_id, FIELD)
        async with tools.running():
            first = await tools.update(source_id)
            assert (first.state, first.error_code, first.ai_note) == ("done", None, None)
            assert tools.figures(first.id) == {"new": 99}  # with the start page
            tools.compute()
            by_title = {
                one.title: one.id
                for one in tools.records.records(source_id, RecordFilter(), size=200).items
            }
            tools.records.set_manual(by_title["p01"], "t", "Von Hand", 1)
            visited(fake)

            # One page is missing for the first time; the start page has no date.
            fake.sites[HOST] = site(old)
            await tools.later(days=1)
            second = await tools.update(source_id)
            assert tools.figures(second.id) == {"unchanged": 99}
            assert visited(fake) == [""]
            assert tools.changes() == []

            new = {f"new{n}": "2026-12-25" for n in range(3)}
            fake.sites[HOST] = site(old | new | dict.fromkeys(("p00", "p01", "p02"), "2026-12-25"))
            fake.outcomes[f"{HOME}p00"] = text("Neuer Text von p00", "p00")
            fake.outcomes[f"{HOME}p01"] = text("Text von p01", "Neuer Titel")
            fake.outcomes[f"{HOME}p02"] = GONE
            await tools.later(days=1)
            third = await tools.update(source_id)
        # The start page and 94 of the 97 are as they were.
        assert tools.figures(third.id) == {"new": 3, "changed": 2, "unchanged": 95, "gone": 2}
        assert visited(fake) == ["", "new0", "new1", "new2", "p00", "p01", "p02"]
        tools.compute()
        content = ({"words": 3, "text": "Text von p00"}, {"words": 4, "text": "Neuer Text von p00"})
        assert tools.changes() == [
            ("p00", "content", *content),
            ("p01", "title", "p01", "Neuer Titel"),  # and none for the field, which is by hand
        ]
        record = tools.records.get(by_title["p01"])
        assert record.metadata.fields[0].value
        assert record.metadata.fields[0].value.value == "Von Hand"
        history = tools.updates.history(by_title["p01"])
        assert [(one.key, one.update_id, one.run_id) for one in history.items] == [
            ("title", third.id, third.run_id)
        ]
        pages = tools.pages()
        assert (pages["p02"].gone_by, pages["away"].gone_by) == ("answer", "missing")
        assert tools.records.get(by_title["p02"]).content == "Text von p02"
        assert tools.records.get(by_title["away"]).content == "Text von away"

    run(test)


# What is read


def test_what_an_update_reads(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        dates = {"dated": "2026-01-01", "undated": None, "down": "2026-01-01"}
        fake.sites[HOST] = site(dates)
        fake.outcomes[f"{HOME}down"] = DOWN
        source_id = tools.website()
        async with tools.running():
            first = await tools.update(source_id)
            assert tools.figures(first.id) == {"new": 3, "failed": 1}
            visited(fake)
            second = await tools.update(source_id)
            assert set(visited(fake)) == {"", "undated", "down"}
            assert tools.figures(second.id) == {"unchanged": 3, "failed": 1}
            third = await tools.update(source_id, read_all=True)
            assert set(visited(fake)) == {"", "dated", "undated", "down"}
            assert third.read_all

            # The website does not say any more when a page has changed.
            fake.sites[HOST] = site(dict.fromkeys(dates))
            await tools.update(source_id)
            assert set(visited(fake)) == {"", "dated", "undated", "down"}
        assert tools.pages()["dated"].lastmod is None

    run(test)


def test_a_date_that_came_while_a_page_was_read_does_not_count_as_read(
    tools: Updates, fake: FakeWorker
) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a": "1"})
        source_id = tools.website()
        async with tools.running():
            fake.latency = 20
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).run_id)
            await tools.sees(lambda: tools.counts(1).get("sent"))
            await tools.passes(5)
            with tools.database.write() as session:
                newer = [FoundPage(f"{HOME}a", "sitemap:sitemap.xml", lastmod="2")]
                tools.sources.add_found(session, source_id, newer)
            await tools.over(update_id)
        page = tools.pages()["a"]
        assert (page.read_state, page.lastmod, page.read_lastmod) == ("success", "2", None)

    run(test)


def test_new_pages_that_no_rule_covers_wait_for_a_decision(
    tools: Updates, fake: FakeWorker
) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a/1": "1", "b/1": "1"})
        source_id = tools.sources.create(SourceDraft("website", start_url=HOME), 1)
        async with tools.running():
            first = await tools.update(source_id)
            assert (first.state, first.run_id) == ("done", None)
            assert tools.figures(first.id) == {"undecided": 3}
            tools.sources.decide_node(source_id, f"{HOST}/a/", "", take=True)
            fake.sites[HOST] = site({"a/1": "1", "a/2": "1", "b/1": "1", "b/2": "1"})
            second = await tools.update(source_id)
            assert tools.figures(second.id) == {"new": 2, "undecided": 1}
            assert visited(fake) == ["a/1", "a/2"]

    run(test)


def test_what_an_update_before_the_first_reading_finds_waits_for_a_decision(
    tools: Updates, fake: FakeWorker
) -> None:
    """The figure of the report, the list behind its link and the card of the source agree."""

    async def test() -> None:
        def hits(count: int) -> None:
            fake.hits["climate"] = [
                {"url": f"https://n.example/{n}", "title": str(n)} for n in range(count)
            ]

        order = SearchOrder(("climate",), take="review")
        source_id = tools.sources.create(SourceDraft("search", search=order), 1)
        async with tools.running():
            for count, new in ((3, 3), (5, 2)):
                hits(count)
                view = await tools.update(source_id)
                assert tools.figures(view.id) == {"undecided": new}
                assert _waiting(tools, source_id) == count
            tools.sources.decide_filtered(source_id, PageFilter(is_news=True), False)
            assert _waiting(tools, source_id) == 0

    run(test)


def test_what_the_update_that_reads_first_finds_waits_for_a_decision(
    tools: Updates, fake: FakeWorker
) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a/1": None, "a/2": None, "b/1": None, "b/2": None})
        source_id = tools.sources.create(SourceDraft("website", start_url=HOME), 1)
        known = [FoundPage(f"{HOME}{path}", "link") for path in ("", "a/1", "b/1")]
        with tools.database.write() as session:
            tools.sources.add_found(session, source_id, known)
        tools.sources.decide_node(source_id, f"{HOST}/a/", "", take=True)
        tools.jump(hours=1)
        assert _waiting(tools, source_id) == 0  # they were left out on purpose
        async with tools.running():
            view = await tools.update(source_id)
            assert tools.figures(view.id) == {"new": 2, "undecided": 1}
            assert _waiting(tools, source_id) == 1
            assert tools.figures((await tools.update(source_id)).id).get("undecided") is None
            assert _waiting(tools, source_id) == 1

    run(test)


def _waiting(tools: Updates, source_id: int) -> int:
    found = tools.sources.pages(source_id, PageFilter(is_news=True)).total
    assert tools.sources.card(source_id).news == found
    return found


def test_a_list_is_read_without_a_search(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = tools.list_of("a", "b", "c")
        url = "https://list.example/{}".format
        fake.outcomes[url("b")] = [failed("target_http_error", upstream_status=404)]
        async with tools.running():
            first = await tools.update(source_id)
            assert (first.discovery_id, tools.figures(first.id)) == (None, {"new": 2, "gone": 1})
            assert tools.pages(source_id)["b"].gone_by == "answer"
            with pytest.raises(NothingToReadError):
                tools.sources.start_run(source_id, 1, only_unread=True)

            # It is asked again, since the list still has it, but it is no news that it is gone.
            visited(fake)
            await tools.later(days=1)
            second = await tools.update(source_id)
            assert visited(fake) == ["a", "b", "c"]
            assert tools.figures(second.id) == {"unchanged": 2}
            del fake.outcomes[url("b")]
            third = await tools.update(source_id)
            assert tools.figures(third.id) == {"new": 1, "unchanged": 2}
            assert tools.pages(source_id)["b"].gone_at is None

            fake.outcomes[url("b")] = GONE
            await tools.update(source_id)
            await tools.later(days=31)
            visited(fake)
            await tools.update(source_id)
            assert visited(fake) == ["a", "c"]
            tools.sources.replace_list(source_id, [FoundPage(url("a"), "file")], 1)
            await tools.update(source_id, read_all=True)
            assert visited(fake) == ["a"]
        assert tools.pages(source_id)["b"].gone_by == "list"

    run(test)


# When a page is gone


def test_a_website_that_is_down_loses_nothing(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        good = site({"a": None, "b": None})
        fake.sites[HOST] = good
        for path in ("", "a", "b"):
            fake.outcomes[f"{HOME}{path}"] = text(f"Text {path}")
        source_id = tools.website()
        async with tools.running():
            await tools.update(source_id)
            # Nothing answers.
            fake.sites[HOST] = FakeSite({HOME: FakePage(error="target_http_error")})
            for _ in range(3):
                await tools.later(days=1)
                view = await tools.update(source_id)
                assert (view.state, view.error_code) == ("failed", "target_http_error")
                assert (view.run_id, tools.figures(view.id)) == (None, {})
            # Only the sitemap answers.
            fake.sites[HOST] = good
            for path in ("", "a", "b"):
                fake.outcomes[f"{HOME}{path}"] = [failed("bot_protection", upstream_status=404)]
            await tools.later(days=1)
            view = await tools.update(source_id)
            assert (view.state, tools.figures(view.id)) == ("done", {"failed": 3})
            (reading,) = tools.store.runs(run_id=view.run_id)
            assert reading.errors == {"bot_protection": 3}
        assert all(one.gone_at is None for one in tools.pages().values())
        with tools.database.read() as session:
            assert session.scalar(select(func.count()).select_from(Change)) == 0
        found = tools.records.records(source_id, RecordFilter()).items
        assert [tools.records.get(one.id).content for one in found] == ["Text ", "Text a", "Text b"]

    run(test)


@pytest.mark.parametrize("why", ["max_pages_reached", "blocked", "sitemap_unread", "cancelled"])
def test_a_search_that_is_not_complete_proves_nothing(
    tools: Updates, fake: FakeWorker, why: str
) -> None:
    async def test() -> None:
        links = [(f"{HOME}{path}", path) for path in ("a", "b", "c")]
        fake.sites[HOST] = FakeSite({HOME: FakePage("H", links)} | _leaves(links))
        source_id = tools.website()
        async with tools.running():
            await tools.update(source_id)
            assert set(tools.pages()) == {"", "a", "b", "c"}
            changes: dict[str, Any] = {}
            shown = links[:1]
            if why == "blocked":
                shown, changes = links[:2], {"blocked": [f"{HOME}b"]}
            elif why == "sitemap_unread":
                changes = {"listed": [SITEMAP]}
            elif why == "max_pages_reached":
                tools.set_source(source_id, max_pages=1)
            fake.sites[HOST] = FakeSite(
                {HOME: FakePage("H", shown)} | _leaves(links[:1]), **changes
            )
            for _ in range(3):
                if why == "cancelled":
                    fake.hold()
                    update_id = tools.updates.begin(source_id, 1)
                    await tools.sees(partial(tools.discovery_of, update_id))
                    tools.discoveries.cancel(tools.view(update_id).discovery_id or 0)
                    fake.release()
                    assert (await tools.over(update_id)).state == "cancelled"
                    continue
                visited(fake)
                await tools.update(source_id)
                assert set(visited(fake)) == {"", "a", "b", "c"}  # so they are asked themselves
                latest = tools.discoveries.latest(source_id)
                assert latest
                assert (latest.state, latest.is_complete) == ("finished", False)
        pages = tools.pages()
        assert {(one.gone_at, one.missed) for one in pages.values()} == {(None, 0)}

    run(test)


def _leaves(links: list[tuple[str, str]]) -> dict[str, FakePage]:
    return {url: FakePage(name) for url, name in links}


def test_missing_twice_in_a_row(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        with_it, without = site({"a": "1", "b": "1"}), site({"a": "1"})
        fake.sites[HOST] = with_it
        source_id = tools.website()
        async with tools.running():
            for one, gone in (
                *((with_it, 0), (without, 0), (with_it, 0), (without, 0)),
                *((without, 1), (without, 0), (with_it, 0)),
            ):
                fake.sites[HOST] = one
                view = await tools.update(source_id)
                assert view.figures.gone == gone
        page = tools.pages()["b"]
        assert (page.gone_at, page.gone_by, page.missed) == (None, None, 0)

    run(test)


def test_a_page_that_fails_in_a_search_proves_nothing(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        articles = [(f"{HOME}{n}", str(n)) for n in range(4)]
        more = [(f"{HOME}x{n}", str(n)) for n in range(9)]
        home = FakePage("H", [(f"{HOME}news", "News"), *more])
        pages = {HOME: home} | _leaves(articles + more)
        fake.sites[HOST] = FakeSite(pages | {f"{HOME}news": FakePage("News", articles)})
        source_id = tools.website()
        async with tools.running():
            await tools.update(source_id)
            broken = FakePage(error="target_http_error", status=503)
            fake.sites[HOST] = FakeSite(pages | {f"{HOME}news": broken})
            for _ in range(3):
                view = await tools.update(source_id)
                assert view.figures.gone == 0
            latest = tools.discoveries.latest(source_id)
            assert latest
            assert (latest.warnings[1:], latest.is_complete) == (["page_unread"], False)
            assert {one.missed for one in tools.pages().values()} == {0}
            # One that the website does not have any more is no such failure.
            fake.sites[HOST] = FakeSite(pages)
            views = [await tools.update(source_id) for _ in range(2)]
            assert [one.figures.gone for one in views] == [0, 4]

    run(test)


@pytest.mark.parametrize("dated", [True, False])
def test_the_same_page_instead_of_every_page(tools: Updates, fake: FakeWorker, dated: bool) -> None:
    """The website says 200 and that it will be back soon, and has no sitemap meanwhile."""

    async def test() -> None:
        paths = [f"p{n:02}" for n in range(20)]
        good = site(dict.fromkeys(paths, "2026-01-01" if dated else None))
        fake.sites[HOST] = good

        def works() -> None:
            for path in ("", *paths):
                fake.outcomes[f"{HOME}{path}"] = text(f"Text von {path}", f"Seite {path}")

        works()
        source_id = tools.website()
        async with tools.running():
            await tools.update(source_id)
            fake.sites[HOST] = FakeSite({HOME: FakePage("Wartung")})
            for path in ("", *paths):
                fake.outcomes[f"{HOME}{path}"] = text("Wir sind bald zurück", "Wartung")
            view = await tools.update(source_id)
            assert tools.figures(view.id) == {"changed": 3, "failed": 18}
            latest = tools.discoveries.latest(source_id)
            assert latest
            assert (latest.warnings[1:], latest.is_complete) == (["few_pages_found"], False)
            (reading,) = tools.store.runs(run_id=view.run_id)
            assert reading.errors == {"same_text": 18}
            again = await tools.update(source_id)
            assert again.figures.gone == 0

            # All are read again, also those that have the text of the error now.
            works()
            fake.sites[HOST] = good
            visited(fake)
            await tools.update(source_id)
            assert visited(fake) == ["", *paths]
        found = tools.records.records(source_id, RecordFilter()).items
        assert {tools.records.get(one.id).content for one in found} == {
            f"Text von {path}" for path in ("", *paths)
        }
        assert {(one.read_state, one.gone_at) for one in tools.pages().values()} == {
            ("success", None)
        }

    run(test)


def test_a_search_order_is_updated_five_times(tools: Updates, fake: FakeWorker) -> None:
    """The same hits every day: none of them is missed, and each is read again."""

    async def test() -> None:
        url = "https://hits.example/{}".format
        dated = {"url": url("dated"), "published": "2026-12-01"}
        fake.hits["climate"] = [url("a"), url("b"), dated]
        order = SearchOrder(("climate",), take="all")
        draft = SourceDraft("search", search=order, pages_per_minute=6000, pages_at_once=200)
        source_id = tools.sources.create(draft, 1)
        async with tools.running():
            first = await tools.update(source_id)
            assert tools.figures(first.id) == {"new": 3}
            for _ in range(4):
                visited(fake)
                await tools.later(days=1)
                view = await tools.update(source_id)
                assert (view.state, tools.figures(view.id)) == ("done", {"unchanged": 3})
                assert visited(fake) == ["a", "b", "dated"]
                latest = tools.discoveries.latest(source_id)
                assert latest
                assert (latest.state, latest.is_complete) == ("finished", False)
            pages = tools.pages(source_id).values()
            assert {(one.missed, one.gone_at) for one in pages} == {(0, None)}

            # What the website says about the page itself counts, whatever date the hit has.
            fake.outcomes[url("dated")] = text("Etwas anderes")
            fake.outcomes[url("a")] = GONE
            view = await tools.update(source_id)
            assert tools.figures(view.id) == {"changed": 1, "unchanged": 1, "gone": 1}
            fake.hits["climate"] = []
            for _ in range(3):
                view = await tools.update(source_id)
                assert tools.figures(view.id) == {"unchanged": 2}
        assert tools.pages(source_id)["a"].gone_by == "answer"

    run(test)


def test_a_page_of_a_feed_is_not_missed(tools: Updates, fake: FakeWorker) -> None:
    """A feed names only the last pages. They are asked themselves instead."""

    async def test() -> None:
        def with_feed(*paths: str) -> FakeSite:
            entries = [{"loc": f"{HOME}{path}", "lastmod": "1"} for path in paths]
            return FakeSite({HOME: FakePage("H")}, feeds={f"{HOME}feed": entries})

        fake.sites[HOST] = with_feed("n1", "n2")
        source_id = tools.website()
        async with tools.running():
            await tools.update(source_id)
            fake.sites[HOST] = with_feed("n2", "n3")
            visited(fake)
            for expected in (["", "n1", "n3"], ["", "n1"], ["", "n1"]):
                await tools.update(source_id)
                assert visited(fake) == expected
            assert tools.pages()["n1"].gone_at is None
            fake.outcomes[f"{HOME}n1"] = GONE
            assert (await tools.update(source_id)).figures.gone == 1

    run(test)


# Busy sources


def test_one_update_at_a_time(tools: Updates) -> None:
    source_id = tools.list_of("a")
    first = tools.updates.begin(source_id, 2)
    with pytest.raises(UpdateOpenError) as caught:
        tools.updates.begin(source_id, 1)
    assert caught.value.update_id == first
    view = tools.view(first)
    assert (view.trigger, view.state, view.waits) == ("user", "waiting", "other_updates")
    assert (view.created_by, view.source_name) == (2, "List")
    with pytest.raises(SourceNotFoundError):
        tools.updates.begin(99, 1)
    with pytest.raises(UpdateNotFoundError):
        tools.updates.get(99)
    tools.updates.cancel(first)
    tools.updates.cancel(first)
    assert tools.view(first).state == "cancelled"
    second = tools.updates.begin(source_id, 1)
    assert [one.id for one in tools.updates.list(source_id)] == [second, first]
    assert [one.id for one in tools.updates.list(is_open=True)] == [second]
    assert [one.id for one in tools.updates.list(limit=1, offset=1)] == [first]
    assert (tools.updates.count(source_id), tools.updates.count()) == (2, 2)
    tools.set_source(source_id, removing_at=tools.time())
    with pytest.raises(SourceBusyError):
        tools.updates.begin(source_id, 1)


@pytest.mark.parametrize("busy", ["read", "searched", "changed"])
def test_it_waits_until_the_source_is_free(tools: Updates, fake: FakeWorker, busy: str) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a": "1"})
        source_id = tools.website()
        async with tools.running():
            fake.hold()
            run_id = 0
            if busy == "read":
                run_id = tools.sources.start_run(source_id, 1, only_unread=True)
                tools.store.pause(run_id)
            elif busy == "searched":
                tools.discoveries.begin(source_id, 1)
            else:
                tools.store.changing_sources.add(source_id)
            tools.updates.set_schedule(source_id, "daily", "12:00", None, 1)
            for _ in range(3):
                await tools.later(days=1)
            assert tools.of(source_id) == [("schedule", "waiting")]
            (view,) = tools.updates.list(source_id)
            assert view.waits == ("other_updates" if busy == "changed" else "source_busy")
            fake.release()
            if busy == "read":
                tools.store.resume(run_id)
            tools.store.changing_sources.clear()
            assert (await tools.over(view.id)).state == "done"
            assert tools.of(source_id) == [("schedule", "done")]

    run(test)


def test_a_source_that_is_removed_takes_its_updates_along(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        first, second = tools.list_of("a"), tools.list_of("b", name="Other")
        async with tools.running():
            tools.store.changing_sources.add(first)
            tools.updates.begin(first, 1)
            tools.updates.set_schedule(first, "daily", "12:00", None, 1)
            await tools.passes(10)
            tools.store.changing_sources.clear()
            tools.sources.remove(first, 1)
            assert (await tools.update(second)).state == "done"
            await tools.later(days=1)
        assert [one.source_id for one in tools.updates.list()] == [second]

    run(test)


def test_a_source_whose_removal_was_broken_off_is_left_alone(
    tools: Updates, fake: FakeWorker
) -> None:
    async def test() -> None:
        source_id = tools.list_of("a")
        tools.updates.set_schedule(source_id, "daily", "12:00", None, 1)
        tools.set_source(source_id, removing_at=tools.time())
        async with tools.running():
            await tools.later(days=2)
        assert tools.of(source_id) == []

    run(test)


# Cancelling


@pytest.mark.parametrize("state", ["finding", "reading"])
def test_a_cancelled_update_ends_its_step(tools: Updates, fake: FakeWorker, state: str) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a": "1"})
        source_id = tools.website()
        async with tools.running():
            fake.latency = 20
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).state == state)
            tools.updates.cancel(update_id)
            view = tools.view(update_id)
            assert view.state == "cancelled"
            assert view.finished_at
            assert not tools.sources.card(source_id).running
            await tools.passes(60)
            assert tools.view(update_id).state == "cancelled"
            assert (await tools.update(source_id)).state == "done"

    run(test)


def test_a_cancelled_update_says_what_it_has_read(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = tools.list_of(*(str(n) for n in range(30)))
        async with tools.running():
            await tools.update(source_id)
            for n in range(30):
                fake.outcomes[f"https://list.example/{n}"] = text(f"Neu {n}")
            tools.set_source(source_id, pages_per_minute=5)
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).run_id)
            run_id = tools.view(update_id).run_id or 0
            await tools.sees(lambda: tools.counts(run_id).get("done"))
            tools.updates.cancel(update_id)
        read = tools.counts(run_id)["done"]
        assert 0 < read < 30
        view = tools.view(update_id)
        assert (view.state, tools.figures(update_id)) == ("cancelled", {"changed": read})

    run(test)


def test_an_update_follows_what_a_user_does_with_its_steps(
    tools: Updates, fake: FakeWorker
) -> None:
    async def test() -> None:
        source_id = tools.list_of("a", "b")
        async with tools.running():
            fake.hold()
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).run_id)
            tools.store.cancel(tools.view(update_id).run_id or 0)
            assert (await tools.over(update_id)).state == "cancelled"
            fake.release()

    run(test)


# The schedule


def test_who_sets_a_schedule_and_when_it_comes(tools: Updates) -> None:
    source_id = tools.list_of("a")
    view = tools.sources.get(source_id)
    assert (view.schedule, view.schedule_at, view.next_update_at) == ("never", None, None)
    tools.updates.set_schedule(source_id, "monthly", "06:00", 31, 2)
    view = tools.sources.get(source_id)
    assert (view.schedule, view.schedule_at, view.schedule_day) == ("monthly", "06:00", 31)
    assert view.next_update_at == datetime(2026, 12, 31, 5, tzinfo=UTC)
    with pytest.raises(ScheduleInputError):
        tools.updates.set_schedule(source_id, "weekly", "06:00", 31, 2)
    with pytest.raises(SourceNotFoundError):
        tools.updates.set_schedule(99, "never", None, None, 1)
    tools.set_source(source_id, contract=True, contract_note="x")
    with pytest.raises(AdminNeededError):
        tools.updates.set_schedule(source_id, "never", None, None, 2)
    tools.updates.set_schedule(source_id, "never", None, None, 1)
    assert tools.sources.get(source_id).next_update_at is None
    tools.set_source(source_id, removing_at=tools.time())
    with pytest.raises(SourceBusyError):
        tools.updates.set_schedule(source_id, "daily", "06:00", None, 1)


def test_an_order_becomes_a_source_and_an_order_again(tools: Updates) -> None:
    order = tools.sources.create(SourceDraft("list", "Einmal", purpose="once"), 2)
    assert tools.sources.get(order).is_order
    with pytest.raises(OneTimeError):
        tools.updates.begin(order, by=2)
    with pytest.raises(OneTimeError):
        tools.updates.set_schedule(order, "daily", "06:00", None, 2)

    tools.updates.set_schedule(order, "yearly", "06:00", 29, 2, month=2, purpose="keep")
    source = tools.sources.get(order)
    assert (source.purpose, source.schedule, source.schedule_month) == ("keep", "yearly", 2)
    assert source.next_update_at is not None
    begun = tools.updates.begin(order, by=2)
    with pytest.raises(SourceBusyError):
        tools.updates.set_schedule(order, "never", None, None, 2, purpose="once")
    tools.updates.cancel(begun)

    tools.updates.set_schedule(order, "never", None, None, 2, purpose="once")
    source = tools.sources.get(order)
    assert (source.purpose, source.schedule, source.next_update_at) == ("once", "never", None)
    tools.set_source(order, contract=True)
    with pytest.raises(AdminNeededError):
        tools.updates.set_schedule(order, "never", None, None, 2, purpose="keep")


def test_a_week_on_a_schedule(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = tools.list_of("a")
        async with tools.running():
            tools.updates.set_schedule(source_id, "daily", "06:00", None, 2)
            for _ in range(7):
                await tools.later(hours=18.45)  # 5:57 in Berlin, as it is 11:30 at first
                await tools.passes(260)
                await tools.later(hours=5.475)
        found = tools.updates.list(source_id)
        assert [one.state for one in found] == ["done"] * 7
        assert {one.created_by for one in found} == {2}
        # Six o'clock in Berlin, and at most a few seconds later.
        first = datetime(2026, 12, 25, 5, tzinfo=UTC)
        for number, one in enumerate(reversed(found)):
            late = one.created_at - (first + timedelta(days=number))
            assert timedelta(0) <= late < timedelta(seconds=5)

    run(test)


@pytest.mark.parametrize("days", [1, 8])
def test_what_the_server_has_missed_is_made_up_once(
    tools: Updates, fake: FakeWorker, days: int
) -> None:
    sources = [tools.list_of("a", name=f"L{n}") for n in range(5)]
    for source_id in sources:
        tools.updates.set_schedule(source_id, "daily", "12:00", None, 1)
    tools.jump(days=days, hours=3)
    began = tools.time()

    async def begins() -> None:
        async with tools.running():
            await tools.passes(1)

    async def test() -> None:
        async with tools.running():
            await tools.passes(700)

    run(begins)  # and stops at once: what was not made up yet still is
    run(test)
    moments = []
    for source_id in sources:
        assert tools.of(source_id) == [("schedule", "done")]
        moments.append(tools.updates.list(source_id)[0].created_at - began)
    assert moments == sorted(moments)
    assert moments[0] < timedelta(seconds=5)
    assert timedelta(minutes=6) < moments[-1] <= timedelta(minutes=10, seconds=5)


def test_nothing_is_made_up_shortly_before_the_next_time(tools: Updates, fake: FakeWorker) -> None:
    source_id = tools.list_of("a")
    tools.updates.set_schedule(source_id, "daily", "12:00", None, 1)
    tools.jump(days=3)  # 11:30

    async def test() -> None:
        async with tools.running():
            await tools.passes(1500)
            assert tools.of(source_id) == []
            await tools.passes(600)
            assert tools.of(source_id) == [("schedule", "done")]

    run(test)


def test_another_time_zone_after_a_start(tools: Updates) -> None:
    source_id = tools.list_of("a")
    tools.set_source(
        *(source_id,),
        schedule="daily",
        schedule_at="12:00",
        next_update_at=datetime(2026, 12, 24, 17, tzinfo=UTC),  # in New York
    )
    tools.updates._look_back()
    assert tools.sources.get(source_id).next_update_at == datetime(2026, 12, 24, 11, tzinfo=UTC)


def test_no_source_has_a_schedule_by_itself(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        tools.list_of("a")
        async with tools.running():
            await tools.later(days=3)
        assert tools.updates.list() == []

    run(test)


def test_many_that_are_due_at_once_do_not_begin_at_once(
    tools: Updates, fake: FakeWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "AT_ONCE", 2)

    async def test() -> None:
        sources = [tools.list_of("a", name=f"L{n}") for n in range(5)]
        for source_id in sources:
            tools.updates.set_schedule(source_id, "daily", "12:00", None, 1)
        by_user = tools.list_of("a", name="User")
        async with tools.running():
            fake.hold()
            await tools.sees(lambda: len(tools.updates.list()) == 5)
            await tools.passes(30)
            states = [state for source_id in sources for _, state in tools.of(source_id)]
            assert sorted(states) == ["reading"] * 2 + ["waiting"] * 3
            assert tools.view(5).waits == "other_updates"
            tools.updates.begin(by_user, 1)  # goes before them
            await tools.sees(lambda: tools.of(by_user) == [("user", "reading")], 30)
            # Those that take long do not hold up the others for ever.
            await tools.later(seconds=3700)
            states = [state for source_id in sources for _, state in tools.of(source_id)]
            assert sorted(states) == ["reading"] * 4 + ["waiting"]
            fake.release()
            await tools.sees(lambda: not tools.updates.list(is_open=True))

    run(test)


# Restarts and errors


@pytest.mark.parametrize("state", ["waiting", "finding", "reading"])
def test_a_restart_in_every_state(tools: Updates, fake: FakeWorker, state: str) -> None:
    async def test() -> None:
        fake.sites[HOST] = site({"a": "1", "b": "1"})
        source_id = tools.website()
        async with tools.running():
            fake.latency = 20
            if state == "waiting":
                tools.store.changing_sources.add(source_id)
            update_id = tools.updates.begin(source_id, 1)
            await tools.sees(lambda: tools.view(update_id).state == state)
            assert tools.view(update_id).state == state
        tools.store.changing_sources.clear()
        async with tools.running():
            view = await tools.over(update_id)
        assert (view.state, tools.figures(update_id)) == ("done", {"new": 3})
        assert sorted(set(visited(fake))) == ["", "a", "b"]
        assert len(tools.store.runs()) == len(tools.updates.list()) == 1
        with tools.database.read() as session:
            assert session.scalar(select(func.count()).select_from(Discovery)) == 1

    run(test)


def test_an_error_in_one_does_not_stop_the_others(
    tools: Updates, fake: FakeWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken, good = tools.list_of("a"), tools.list_of("b", name="Other")
    start = tools.sources.start_update

    def start_update(source_id: int, *given: Any, **named: Any) -> int | None:
        if source_id == broken:
            raise RuntimeError("boom")
        return start(source_id, *given, **named)

    monkeypatch.setattr(tools.sources, "start_update", start_update)

    async def test() -> None:
        async with tools.running():
            bad = tools.updates.begin(broken, 1)
            assert (await tools.update(good)).state == "done"
            view = await tools.over(bad)
            assert (view.state, view.error_code) == ("failed", "internal_error")

    run(test)


def test_updates_wait_while_the_disk_is_full(tools: Updates, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = tools.list_of("a")
        tools.has_room = lambda: False
        async with tools.running():
            one = tools.updates.begin(source_id, 1)
            await tools.passes(3600)
            assert tools.view(one).state == "waiting"
            tools.has_room = lambda: True
            assert (await tools.over(one, 200)).state == "done"

    run(test)


# Cleaning up


def test_old_tasks_go_and_their_figures_stay(tools: Updates, fake: FakeWorker) -> None:
    tools.keep = {"keep_tasks": timedelta(days=90), "keep_changes": timedelta(days=200)}

    async def test() -> None:
        source_id = tools.list_of("a", "b", "c")
        fake.outcomes["https://list.example/b"] = DOWN
        fake.outcomes["https://list.example/a"] = text("Eins")
        async with tools.running():
            await tools.update(source_id)
            fake.outcomes["https://list.example/a"] = text("Zwei")
            second = await tools.update(source_id)
            before = tools.store.runs()
            await tools.later(days=89)
            assert tools.store.runs() == before
            third = await tools.update(source_id)
            await tools.later(days=3)
            after = tools.store.runs(source_id=source_id)
            assert [one.is_cleaned_up for one in after] == [False, True, True]
            assert [(one.counts, one.errors, one.total) for one in after[1:]] == [
                (one.counts, one.errors, one.total) for one in before
            ]
            assert sum(after[1].errors.values()) == 1
            assert tools.store.retry_failed(second.run_id or 0) == 0
            assert tools.store.failed_pages() == 1  # that of the last run
            assert len(tools.changes()) == 1
            await tools.later(days=115)
            assert tools.changes() == []
        with tools.database.read() as session:
            assert set(session.scalars(select(Task.run_id))) <= {third.run_id}
        assert tools.updates.count(source_id) == 3

    run(test)


def test_nothing_is_cleaned_up_when_all_is_kept(tools: Updates, fake: FakeWorker) -> None:
    tools.keep = {"keep_tasks": None, "keep_changes": None}

    async def test() -> None:
        source_id = tools.list_of("a")
        async with tools.running():
            fake.outcomes["https://list.example/a"] = text("Eins")
            await tools.update(source_id)
            fake.outcomes["https://list.example/a"] = text("Zwei")
            await tools.update(source_id)
            await tools.later(days=400)
        assert [one.is_cleaned_up for one in tools.store.runs()] == [False, False]
        assert len(tools.changes()) == 1

    run(test)

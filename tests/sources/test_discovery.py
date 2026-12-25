"""Discoveries against fake workers over real HTTP, on a clock that runs faster."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import select, update

from fakes.site import Entry, FakePage, FakeSite
from fakes.worker import Answer, FakeWorker, done, failed
from full_disk import no_space_in_the_database
from harvester.db import Database
from harvester.secrets import SecretBox
from harvester.sources import discovery as discovery_module
from harvester.sources.discovery import DiscoveryService, DiscoveryView
from harvester.sources.errors import SourceBusyError, SourceNotFoundError
from harvester.sources.models import Discovery, Source
from harvester.sources.service import (
    FoundPage,
    PageFilter,
    PreparedPages,
    SourceDraft,
    SourceService,
)
from harvester.workers.client import WorkerClient
from queue_tools import OPTIONS, Harness, SimulatedTime, urls
from sourcing import add_users
from speed import WHOLE

HOME = "https://example.org/"
SITEMAP = f"{HOME}sitemap.xml"
CRAWL = ("POST", "/v1/site-structure")
JOB = ("GET", "/v1/jobs/{id}")
SMALL = FakeSite(
    {
        HOME: FakePage("Home", [(f"{HOME}a/", "A"), ("https://example.net/", "Other")]),
        f"{HOME}a/": FakePage("All about A", [(f"{HOME}a/b", "B"), (f"{HOME}secret", "")]),
        f"{HOME}a/b": FakePage("B"),
    },
    feeds={f"{HOME}feed": [{"loc": f"{HOME}news/1", "title": "News"}]},
    wordpress={"posts": [{"loc": f"{HOME}a/b", "title": "The post B"}]},
    blocked=[f"{HOME}secret"],
)
FOUND = {HOME, f"{HOME}a/", f"{HOME}a/b", f"{HOME}news/1"}


class Tools(Harness):
    """The harness of the queue with sources and discoveries."""

    def __init__(self, database: Database, secrets: SecretBox) -> None:
        super().__init__(database, secrets, simulated=True)
        add_users(database)
        self.sources = SourceService(
            database, self.time, on_agreement=lambda: self.discoveries.wake()
        )
        self.discoveries = self._discoveries()

    def _discoveries(self) -> DiscoveryService:
        return DiscoveryService(
            self.database,
            self.sources,
            self.dispatcher,
            now=self.time,
            sleep=self.time.sleep,
        )

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with super().running():
            self.discoveries = self._discoveries()
            self.discoveries.start()
            try:
                yield
            finally:
                await self.discoveries.stop()

    def website(self, start_url: str = HOME, **changes: Any) -> int:
        return self.sources.create(SourceDraft("website", start_url=start_url, **changes), 1)

    def latest(self, source_id: int) -> DiscoveryView:
        view = self.discoveries.latest(source_id)
        assert view is not None
        return view

    def over(self, source_id: int) -> bool:
        return self.latest(source_id).finished_at is not None

    def pages(self, source_id: int) -> dict[str, tuple[str, str | None]]:
        """Origin and title by address."""
        page = self.sources.pages(source_id, PageFilter(gone=None))
        return {one.url: (one.origin, one.title) for one in page.items}

    def jobs_left(self) -> bool:
        with self.database.read() as session:
            query = select(Discovery.id).where(Discovery.job_id.is_not(None))
            return session.scalar(query) is not None

    async def discover(self, source_id: int) -> DiscoveryView:
        self.discoveries.begin(source_id, 1)
        await self.until(lambda: self.over(source_id))
        return self.latest(source_id)


@pytest.fixture
def tools(database: Database, secrets: SecretBox) -> Tools:
    return Tools(database, secrets)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def one_site(tools: Tools, site: FakeSite = SMALL, **changes: Any) -> FakeWorker:
    fake = tools.fake(**changes)
    fake.sites["example.org"] = site
    return fake


def test_a_website_from_start_to_end(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            worker_id = tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                view = await tools.discover(source_id)
                await tools.until(lambda: not fake.job_ids)  # its slot is free again
                await tools.until(lambda: not tools.jobs_left())
            assert (view.state, view.error_code, view.waits) == ("finished", None, None)
            assert (view.found, view.added, view.missing) == (4, 4, 0)
            assert (view.outside, view.blocked, view.warnings) == (1, 1, ["limits_lowered"])
            assert (view.worker_id, view.stage) == (worker_id, "site")
            assert view.done == view.total > 5
            assert tools.pages(source_id) == {
                HOME: ("link", "Home"),
                f"{HOME}a/": ("link", "All about A"),
                f"{HOME}a/b": ("wordpress:posts", "The post B"),
                f"{HOME}news/1": ("feed", "News"),
            }
            assert fake.structures == [
                {
                    "url": HOME,
                    "depth": 5,
                    "max_pages": 1000,  # what this worker allows
                    "scope": "host",
                    "discovery": "sitemap_first",
                    "apis": True,
                    "metadata": False,
                    "cache": False,
                    "compliance": "enforce",
                }
            ]

    run(test)


def test_the_pages_come_as_they_are_found(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=4) as fake:
            fake.page_items = 2
            tools.register(fake)
            source_id = tools.website(max_pages=100)
            seen: set[int] = set()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                while not tools.over(source_id):
                    seen.add(tools.latest(source_id).found)
                    await tools.time.sleep(0.5)
            assert len(seen) > 2
            assert set(tools.pages(source_id)) == FOUND
            assert tools.latest(source_id).warnings == []

    run(test)


def test_many_pages_go_into_the_database_in_portions(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    portions: list[int] = []
    add_found = SourceService.add_found

    def watched(self: Any, session: Any, source_id: int, pages: PreparedPages) -> Any:
        portions.append(len(pages.rows))
        return add_found(self, session, source_id, pages)

    real_sleep = SimulatedTime.sleep

    async def sleep(self: SimulatedTime, seconds: float) -> None:
        if seconds == discovery_module._PAUSE:
            portions.append(0)
        await real_sleep(self, seconds)

    monkeypatch.setattr(SourceService, "add_found", watched)
    monkeypatch.setattr(SimulatedTime, "sleep", sleep)
    entries: list[Entry] = [f"{HOME}{n}" for n in range(11_000)]

    async def test() -> None:
        with one_site(tools, FakeSite({HOME: FakePage("H")}, sitemaps={SITEMAP: entries})) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.found, view.added) == (11_001, 11_001)
            assert max(portions) == 1000
            # Others get their turn after every one.
            assert all(one == 0 for before, one in pairwise(portions) if before)

    run(test)


def test_a_second_discovery_counts_what_is_missing(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            source_id = tools.website()
            with tools.database.write() as session:
                by_hand = [FoundPage(f"{HOME}hand", "hand")]
                tools.sources.add_found(session, source_id, by_hand, decision="selected")
            async with tools.running():
                await tools.discover(source_id)
                fake.sites["example.org"] = FakeSite({HOME: FakePage("New home")})
                view = await tools.discover(source_id)
            assert (view.found, view.added, view.missing) == (1, 0, 3)
            assert len(tools.pages(source_id)) == 5
            assert tools.pages(source_id)[HOME] == ("link", "New home")
            assert tools.sources.pages(source_id, PageFilter(gone=True)).total == 0

    run(test)


# What may be asked for


def test_who_can_begin_and_when(tools: Tools) -> None:
    source_id = tools.website()
    first = tools.discoveries.begin(source_id, 2)
    view = tools.latest(source_id)
    assert (view.id, view.state, view.created_by) == (first, "waiting", 2)
    with pytest.raises(SourceBusyError):
        tools.discoveries.begin(source_id, 1)
    with pytest.raises(SourceNotFoundError):
        tools.discoveries.begin(99, 1)
    with pytest.raises(ValueError, match="only a website"):
        tools.discoveries.begin(tools.sources.create(SourceDraft("list", "List"), 1), 1)

    tools.discoveries.cancel(first)
    tools.discoveries.cancel(first)
    assert tools.latest(source_id).state == "cancelled"
    assert tools.discoveries.begin(source_id, 1) > first
    assert tools.discoveries.latest(99) is None


def test_not_while_the_source_is_being_removed(tools: Tools) -> None:
    source_id = tools.website()
    with tools.database.write() as session:
        session.execute(update(Source).values(removing_at=tools.time()))
    with pytest.raises(SourceBusyError):
        tools.discoveries.begin(source_id, 1)
    assert tools.discoveries.latest(source_id) is None


# Which worker


def test_it_waits_for_a_worker_and_says_so(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as plain, one_site(tools) as admin:
            plain.features["unblock"] = False
            source_id = tools.website(contract=True, contract_note="Mail of today")

            def waits() -> tuple[str, str | None]:
                view = tools.latest(source_id)
                return view.state, view.waits

            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: waits() == ("waiting", "no_worker"))
                tools.register(plain, "Plain")
                tools.dispatcher.wake()
                await tools.until(lambda: waits() == ("waiting", "no_contract_worker"))
                tools.register(admin, "Admin")
                tools.dispatcher.wake()
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).state == "finished"
            assert not plain.structures
            assert [body["compliance"] for body in admin.structures] == ["ignore"]
            assert f"{HOME}secret" in tools.pages(source_id)

    run(test)


def test_a_worker_has_one_discovery_at_a_time(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake, max_pages=80)
            fake.hold()
            for host in ("a.example", "b.example", "c.example", "d.example"):
                tools.store.create_run("Run", urls(8, host), OPTIONS)
            first, second = tools.website(), tools.website("https://example.net/")
            async with tools.running():
                await tools.until(lambda: len(fake.job_ids) == 4)
                tools.discoveries.begin(first, 1)
                await tools.until(lambda: len(fake.job_ids) == 5)
                tools.discoveries.begin(second, 1)
                await tools.until(lambda: tools.latest(second).waits == "other_discovery")
                assert (len(fake.job_ids), tools.state()) == (5, "ready")
                fake.release()
                await tools.until(lambda: tools.over(first) and tools.over(second))
            assert tools.latest(second).state == "finished"

    run(test)


def test_discoveries_that_wake_together(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    """None picks the worker of another one while that one writes down that it goes on."""
    most = 0
    accept_site = FakeWorker._accept_site

    def watched(self: Any, raw: bytes) -> Any:
        nonlocal most
        answer = accept_site(self, raw)
        most = max(most, sum(job.finished_at is None for job in self._jobs.values()))
        return answer

    monkeypatch.setattr(FakeWorker, "_accept_site", watched)

    async def test() -> None:
        with one_site(tools, latency=2) as fake:
            tools.register(fake)
            for _ in range(5):
                ids = [tools.website() for _ in range(4)]
                for source_id in ids:
                    tools.discoveries.begin(source_id, 1)
                async with tools.running():
                    await tools.until(lambda ids=ids: all(tools.over(one) for one in ids))  # type: ignore[misc]
                assert {tools.latest(one).state for one in ids} == {"finished"}

    run(test)
    assert most == 1


def test_overview_pages_do_not_keep_the_worker(tools: Tools) -> None:
    """The first discovery waits for a browser, but its job is over."""

    async def test() -> None:
        with one_site(tools) as fake:
            fake.features["browser"] = False
            tools.register(fake)
            first = tools.website(mode="browser", overview_urls=[f"{HOME}list"])
            async with tools.running():
                tools.discoveries.begin(first, 1)
                await tools.until(lambda: tools.latest(first).waits == "no_browser_worker")
                view = await tools.discover(tools.website("https://example.net/"))
            assert view.state == "finished"
            assert tools.latest(first).waits == "no_browser_worker"

    run(test)


def test_a_worker_that_may_not_be_asked_for_robots(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            fake.features["compliance_choice"] = False
            tools.register(fake)
            async with tools.running():
                await tools.discover(tools.website())
            assert "compliance" not in fake.structures[0]

    run(test)


def test_only_the_chosen_workers_look_for_pages(tools: Tools) -> None:
    """Also for the overview pages, and a choice that changes while it waits counts."""

    async def test() -> None:
        with one_site(tools) as first, one_site(tools) as second:
            first_id = tools.register(first, "One")
            second_id = tools.register(second, "Two")
            source_id = tools.website(overview_urls=[f"{HOME}list"])
            tools.sources.set_workers(source_id, [second_id])
            async with tools.running():
                view = await tools.discover(source_id)
                assert (view.state, view.worker_id) == ("finished", second_id)
                assert (first.structures, first.extracts) == ([], [])
                assert len(second.extracts) == 1

                tools.sources.set_workers(source_id, [first_id])
                tools.workers.remove(first_id)
                tools.dispatcher.wake()
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).waits == "no_chosen_worker")
                assert tools.latest(source_id).state == "waiting"
                tools.sources.set_workers(source_id, None)
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).state == "finished"
            assert len(second.structures) == 2

    run(test)


# Trouble with the worker


def test_a_restart_goes_on_with_the_job(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            fake.hold()
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(tools.jobs_left)
            fake.release()
            async with tools.running():
                await tools.until(lambda: tools.over(source_id))
                await tools.until(lambda: not fake.job_ids)
            assert (tools.latest(source_id).state, tools.latest(source_id).found) == ("finished", 4)
            assert len(fake.structures) == 1

    run(test)


def test_a_restart_during_a_wait(tools: Tools) -> None:
    """While the job is read again the discovery does not wait."""
    seen: list[tuple[str, str | None, str]] = []
    store = DiscoveryService._store

    def watched(self: Any, order: Any, *given: Any) -> None:
        store(self, order, *given)
        view = tools.latest(order.source_id)
        seen.append((view.state, view.waits, view.stage))

    async def test() -> None:
        with one_site(tools) as fake:
            fake.features["browser"] = False
            tools.register(fake)
            source_id = tools.website(mode="browser", overview_urls=[f"{HOME}list"])

            def waits() -> bool:
                return tools.latest(source_id).waits == "no_browser_worker"

            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(waits)
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(DiscoveryService, "_store", watched)
                async with tools.running():
                    await tools.until(lambda: seen and waits())
            assert set(seen) == {("running", None, "site")}

    run(test)


def test_a_slow_item_does_not_bring_the_others_again(tools: Tools) -> None:
    """Only the first one that is missing is asked for, until it is there."""
    slow = f"{HOME}slow.xml"
    maps: dict[str, list[Entry]] = {f"{HOME}{n}.xml": [f"{HOME}{n}"] for n in range(5)}

    async def test() -> None:
        site = FakeSite({HOME: FakePage("H")}, listed=[slow, *maps], sitemaps={slow: [], **maps})
        with one_site(tools, site) as fake:
            fake.delays[slow] = 60
            fake.page_items = 3
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website())
            assert (view.state, view.found) == ("finished", 6)
            queries = [call.query for call in fake.calls if call.method == "GET" and call.query]
            assert queries.count("offset=2") <= 1
            assert queries.count("offset=2&limit=1") > 5
            assert queries[-1] == "offset=6"

    run(test)


def test_a_removed_worker_is_not_waited_for(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=20) as first, one_site(tools) as second:
            first_id = tools.register(first, "First")
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).found)
                tools.register(second, "Second")
                tools.dispatcher.wake()
                await tools.until(lambda: tools.state("Second") == "ready")
                began = tools.time()
                tools.workers.remove(first_id)
                tools.dispatcher.wake()
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).state == "finished"
            assert (tools.time() - began).total_seconds() < 90

    run(test)


def test_a_stop_while_the_order_is_sent(tools: Tools) -> None:
    """The id of the job is stored, so the next start finds it."""

    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                await tools.until(lambda: tools.state() == "ready")
                tools.discoveries.begin(source_id, 1)
                # The test runs in the same loop, so the answer has not been read yet.
                while not fake.structures:  # noqa: ASYNC110
                    await asyncio.sleep(0)
            assert tools.jobs_left()
            async with tools.running():
                await tools.until(lambda: tools.over(source_id))
            assert len(fake.structures) == 1

    run(test)


@pytest.mark.parametrize("trouble", ["dies", "forgets"])
def test_a_lost_job_begins_again_at_another_worker(tools: Tools, trouble: str) -> None:
    async def test() -> None:
        with one_site(tools, latency=20) as first, one_site(tools) as second:
            tools.register(first, "First")
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).found)
                second_id = tools.register(second, "Second")
                tools.dispatcher.wake()
                await tools.until(lambda: tools.state("Second") == "ready")
                began = tools.time()
                if trouble == "dies":
                    first.die()
                else:
                    first.forget_jobs()
                await tools.until(lambda: tools.over(source_id))
            view = tools.latest(source_id)
            assert (view.state, view.worker_id) == ("finished", second_id)
            assert (view.found, view.added) == (4, 4)
            assert len(second.structures) == 1
            if trouble == "dies":
                assert (tools.time() - began).total_seconds() >= 120

    run(test)


def test_a_job_that_is_lost_twice(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=20) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                for orders in (1, 2):
                    await tools.until(lambda n=orders: len(fake.structures) == n)  # type: ignore[misc]
                    await tools.until(lambda: tools.latest(source_id).found)
                    fake.forget_jobs()
                await tools.until(lambda: tools.over(source_id))
            view = tools.latest(source_id)
            assert (view.state, view.error_code) == ("failed", "worker_lost")
            assert HOME in tools.pages(source_id)  # what was found is kept

    run(test)


def test_a_worker_that_comes_back_in_time(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=5) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).found)
                fake.die()
                await tools.passes(40)
                fake.revive()
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).state == "finished"
            assert len(fake.structures) == 1

    run(test)


def test_a_pause_does_not_end_a_discovery(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=2) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                await tools.until(lambda: tools.state() == "ready")
                fake.answers[JOB] = Answer(429, headers={"Retry-After": "300"})
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.state() == "limited")
                fake.answers.clear()
                began = tools.time()
                await tools.until(lambda: tools.over(source_id))
                assert (tools.time() - began).total_seconds() > 250
            assert tools.latest(source_id).state == "finished"
            assert len(fake.structures) == 1

    run(test)


@pytest.mark.parametrize(
    ("status", "code"), [(422, "invalid_request"), (403, "forbidden"), (500, "worker_lost")]
)
def test_an_order_that_no_worker_takes(tools: Tools, status: int, code: str) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            fake.answers[CRAWL] = Answer(status)
            async with tools.running():
                view = await tools.discover(tools.website())
            assert (view.state, view.error_code) == ("failed", code)

    run(test)


def test_a_worker_that_does_not_name_its_limits(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            info = fake._info
            named = ("site_max_depth", "site_max_pages")

            def older() -> dict[str, Any]:
                answer = info()
                kept = {k: v for k, v in answer["limits"].items() if k not in named}
                return answer | {"limits": kept}

            fake._info = older  # type: ignore[method-assign]
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website(depth=8))
            assert (view.state, view.warnings) == ("finished", ["limits_lowered"])
            (body,) = fake.structures
            assert (body["depth"], body["max_pages"]) == (5, 1000)

    run(test)


def test_an_error_of_the_database_is_no_end(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    store, calls = DiscoveryService._store, 0

    def broken(self: Any, *given: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("the disk is full")
        store(self, *given)

    monkeypatch.setattr(DiscoveryService, "_store", broken)

    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website())
            assert (view.state, view.found, len(fake.structures)) == ("finished", 4, 1)

    run(test)


def test_a_full_disk_is_no_end_however_long_it_lasts(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, left = DiscoveryService._store, [20]

    def full(self: Any, *given: Any) -> None:
        if left[0]:
            left[0] -= 1
            raise no_space_in_the_database()
        store(self, *given)

    monkeypatch.setattr(DiscoveryService, "_store", full)

    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website())
            assert (view.state, view.found, len(fake.structures)) == ("finished", 4, 1)

    run(test)
    assert left == [0]


# Cancelling


def test_a_cancelled_discovery_stops_and_keeps_its_pages(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=20) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).found)
                await asyncio.to_thread(tools.discoveries.cancel, tools.latest(source_id).id)
                await tools.until(lambda: not fake.job_ids)
                await tools.until(lambda: not tools.jobs_left())
                assert tools.latest(source_id).state == "cancelled"
                fake.latency = 0
                view = await tools.discover(source_id)  # the worker is free again
            assert view.state == "finished"

    run(test)


def test_cancelled_while_the_harvester_was_off(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            fake.hold()
            source_id = tools.website()
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(tools.jobs_left)
            tools.discoveries.cancel(tools.latest(source_id).id)
            async with tools.running():
                await tools.until(lambda: not fake.job_ids)

    run(test)


def test_cancelled_while_it_waits_for_a_worker(tools: Tools) -> None:
    async def test() -> None:
        source_id = tools.website()
        async with tools.running():
            tools.discoveries.begin(source_id, 1)
            await tools.until(lambda: tools.latest(source_id).waits)
            tools.discoveries.cancel(tools.latest(source_id).id)
            await tools.until(lambda: not tools.discoveries._tasks)
        view = tools.latest(source_id)
        assert (view.state, view.waits) == ("cancelled", None)

    run(test)


# Refusals, sitemaps, overview pages


@pytest.mark.parametrize("code", ["bot_protection", "blocked_by_robots", "dns_error"])
def test_a_start_page_that_refuses(tools: Tools, code: str) -> None:
    async def test() -> None:
        with one_site(tools, FakeSite({HOME: FakePage(error=code)})) as fake:
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website())
                await tools.until(lambda: not fake.job_ids)
            assert (view.state, view.error_code) == ("failed", code)
            assert view.warnings == ["limits_lowered"]

    run(test)


def test_a_start_page_that_refuses_but_has_a_sitemap(tools: Tools) -> None:
    site = FakeSite({HOME: FakePage(error="bot_protection")}, sitemaps={SITEMAP: [f"{HOME}1"]})

    async def test() -> None:
        with one_site(tools, site) as fake:
            tools.register(fake)
            async with tools.running():
                view = await tools.discover(tools.website())
            assert (view.state, view.error_code, view.found) == ("finished", None, 1)
            assert "bot_protection" in view.warnings

    run(test)


@pytest.mark.parametrize("listed", [True, False])
def test_the_address_of_a_sitemap(tools: Tools, listed: bool) -> None:
    start = f"{HOME}maps/a.xml"
    site = FakeSite(
        {HOME: FakePage("Home", [(f"{HOME}x", "X")])},
        listed=[start] if listed else [],
        sitemaps={start: [f"{HOME}1", f"{HOME}2"]},
    )

    async def test() -> None:
        with one_site(tools, site) as fake:
            tools.register(fake)
            source_id = tools.website(start, scope="path")
            async with tools.running():
                view = await tools.discover(source_id)
            (body,) = fake.structures
            assert (body["url"], body["scope"], body["depth"]) == (HOME, "host", 0)
            assert view.warnings == []  # the limits are about links, and none is followed
            if listed:
                assert view.state == "finished"
                assert set(tools.pages(source_id)) == {f"{HOME}1", f"{HOME}2"}
            else:
                assert (view.state, view.error_code) == ("failed", "sitemap_not_listed")
                assert not tools.pages(source_id)

    run(test)


def test_overview_pages_of_a_contract_site(tools: Tools) -> None:
    """The site structure does not pass the bot protection, but unblock mode does."""
    overview = [f"{HOME}list/1", f"{HOME}list/2", f"{HOME}list/3"]

    async def test() -> None:
        with one_site(tools, FakeSite({HOME: FakePage(error="bot_protection")})) as fake:
            tools.register(fake)
            links = [{"url": f"{HOME}a", "text": "A", "kind": "internal"}]
            fake.outcomes[overview[0]] = [
                failed("timeout", retryable=True),
                done(links=links),
            ]
            fake.outcomes[overview[1]] = [failed("bot_protection")]
            source_id = tools.website(
                overview_urls=overview, contract=True, contract_note="Mail of today"
            )
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.stage, view.done, view.total) == ("finished", "overview", 3, 3)
            assert set(view.warnings) >= {"bot_protection", "overview_unread"}
            assert tools.pages(source_id) == {f"{HOME}a": ("overview", "A")}
            assert [body["url"] for body in fake.extracts] == [overview[0], *overview]
            assert all(
                (body["links"], body["unblock"], body["compliance"]) == (True, True, "ignore")
                for body in fake.extracts
            )

    run(test)


def test_a_small_budget_is_respected(tools: Tools) -> None:
    async def test() -> None:
        with one_site(tools, latency=10, rate_limit_per_minute=10) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                view = await tools.discover(source_id)
            assert view.state == "finished"
            times = [call.at for call in fake.calls]
            assert max(sum(at <= one < at + 60 for one in times) for at in times) <= 7

    run(test)


def test_the_warning_of_a_full_source(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("harvester.sources.service.MAX_PAGES", 2)

    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            source_id = tools.website(max_pages=2)
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.added) == ("finished", 2)
            assert discovery_module.PAGE_LIMIT in view.warnings

    run(test)


def test_a_blocked_link_that_the_sitemap_names(tools: Tools) -> None:
    """It is in the list in the end, so it does not count as left out."""
    secret = f"{HOME}secret"
    site = FakeSite(
        {HOME: FakePage("Home", [(secret, "Secret"), (f"{HOME}hidden", "Hidden")])},
        sitemaps={SITEMAP: [secret]},
        blocked=[secret, f"{HOME}hidden"],
    )

    async def test() -> None:
        with one_site(tools, site) as fake:
            tools.register(fake)
            source_id = tools.website()
            async with tools.running():
                view = await tools.discover(source_id)
            assert secret in tools.pages(source_id)
            assert view.blocked == 1

    run(test)


@pytest.mark.parametrize("is_off", [False, True])
def test_an_agreement_that_ends_during_the_search(tools: Tools, is_off: bool) -> None:
    """``is_off``: the harvester does not run when it is switched off."""
    draft = SourceDraft("website", start_url=HOME, overview_urls=[f"{HOME}list"])
    agreed = replace(draft, contract=True, contract_note="Mail")

    async def test() -> None:
        with one_site(tools) as fake:
            tools.register(fake)
            fake.hold()
            source_id = tools.sources.create(agreed, 1)
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(tools.jobs_left)
                (old,) = fake.job_ids
                if not is_off:
                    await asyncio.to_thread(tools.sources.update, source_id, draft, 1)
                    await tools.until(lambda: len(fake.structures) == 2)
                    fake.release()
                    await tools.until(lambda: tools.over(source_id))
            if is_off:
                tools.sources.update(source_id, draft, 1)
                fake.release()
                async with tools.running():
                    await tools.until(lambda: tools.over(source_id))
            view = tools.latest(source_id)
            assert view.state == "finished"
            assert old not in fake.job_ids
            assert [body["compliance"] for body in fake.structures] == ["ignore", "enforce"]
            assert {body["compliance"] for body in fake.extracts} == {"enforce"}
            assert set(tools.pages(source_id)) >= FOUND

    run(test)


def test_an_agreement_that_ends_while_a_job_is_ordered(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its id is waited for, also when other discoveries begin meanwhile, and it is deleted."""
    draft = SourceDraft("website", start_url=HOME)
    agreed = replace(draft, contract=True, contract_note="Mail")
    order = WorkerClient.site_structure

    async def test() -> None:
        arrives, ordered = asyncio.Event(), list[str]()

        async def slow(self: WorkerClient, *args: Any, **kwargs: Any) -> str:
            job_id: str = await order(self, *args, **kwargs)
            ordered.append(job_id)
            if len(ordered) == 1:
                await arrives.wait()
            return job_id

        monkeypatch.setattr(WorkerClient, "site_structure", slow)
        with one_site(tools) as fake:
            tools.register(fake)
            fake.hold()
            source_id = tools.sources.create(agreed, 1)
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: ordered)
                await asyncio.to_thread(tools.sources.update, source_id, draft, 1)
                for _ in range(2):
                    await asyncio.sleep(0.05)
                    tools.discoveries.wake()
                await asyncio.sleep(0.05)
                arrives.set()
                await tools.until(lambda: len(ordered) == 2)
                await tools.until(lambda: ordered[0] not in fake.job_ids)
                fake.release()
                await tools.until(lambda: tools.over(source_id))

    run(test)

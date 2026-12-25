"""Search orders: what they ask for, which hits they take, and a search against fake workers."""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import select, update

from fakes.worker import Answer, failed
from harvester.db import Database
from harvester.secrets import SecretBox
from harvester.sources.discovery import DiscoveryView
from harvester.sources.errors import SourceBusyError, SourceInputError
from harvester.sources.hits import Hits
from harvester.sources.models import Page, Source
from harvester.sources.search import (
    MAX_DOMAINS,
    MAX_TERMS,
    MOST_NEW,
    MOST_PAGES,
    SearchOrder,
    checked,
    covers,
)
from harvester.sources.service import PageFilter, PageView, SourceDraft
from harvester.workers.client import SearchHit, WorkerClient
from queue_tools import START
from sources.test_discovery import Tools, run

SEARCH = ("POST", "/v1/search")
DOWN = failed("search_failed", retryable=True).error or {}


@pytest.fixture
def tools(database: Database, secrets: SecretBox) -> Tools:
    return Tools(database, secrets)


def order_for(tools: Tools, *terms: str, **changes: Any) -> int:
    draft = SourceDraft("search", search=SearchOrder(terms or ("climate",), **changes))
    return tools.sources.create(draft, 2)


def pages_of(tools: Tools, source_id: int) -> dict[str, PageView]:
    found = tools.sources.pages(source_id, PageFilter(gone=None), size=1000)
    return {page.url: page for page in found.items}


def some(count: int, host: str = "a.example", start: int = 0) -> list[Any]:
    return [f"https://{host}/{n}" for n in range(start, start + count)]


def change(tools: Tools, source_id: int, **changes: Any) -> None:
    order = tools.sources.get(source_id).search
    assert order
    draft = SourceDraft("search", "Name", search=replace(order, **changes))
    tools.sources.update(source_id, draft, 2)


# What a user enters


def test_the_order_is_cleaned() -> None:
    order = checked(
        SearchOrder(
            terms=("  solar   power ", "Solar Power", "", "wind"),
            language=" de ",
            allowed=("https://www.Example.org/news?x=1", "example.org", " "),
            blocked=("*.shop.example", "münchen.example"),
        )
    )
    assert order.terms == ("solar power", "wind")
    assert order.language == "de"
    assert order.allowed == ("example.org",)
    assert order.blocked == ("shop.example", "xn--mnchen-3ya.example")
    assert SearchOrder.of(json.loads(json.dumps(order.stored()))) == order


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"terms": (" ",)}, "terms_missing"),
        ({"terms": [f"t{n}" for n in range(MAX_TERMS + 1)]}, "terms_invalid"),
        ({"terms": ("x" * 201,)}, "terms_invalid"),
        ({"terms": ("a\x00b",)}, "terms_invalid"),
        ({"language": "german"}, "search_language_invalid"),
        ({"period": "decade"}, "search_choice_invalid"),
        ({"take": "none"}, "search_choice_invalid"),
        ({"allowed": ("no domain",)}, "allowed_invalid"),
        ({"blocked": ("nonsense",)}, "blocked_invalid"),
        ({"blocked": [f"a{n}.example" for n in range(MAX_DOMAINS + 1)]}, "blocked_invalid"),
        ({"most_new": 0}, "most_new_range"),
        ({"most_new": MOST_NEW + 1}, "most_new_range"),
    ],
)
def test_what_an_order_cannot_be(changes: dict[str, Any], problem: str) -> None:
    with pytest.raises(SourceInputError) as caught:
        checked(replace(SearchOrder(("x",)), **changes))
    assert caught.value.problem == problem


def test_a_domain_covers_those_below_it() -> None:
    assert covers(("example.org",), "example.org")
    assert covers(("example.org",), "news.example.org:8080")
    assert not covers(("example.org",), "myexample.org")
    assert not covers(("news.example.org",), "example.org")
    assert not covers((), "example.org")


def test_www_can_be_the_name_itself() -> None:
    order = checked(SearchOrder(("x",), blocked=("https://www.de/1", "www.example.org")))
    assert order.blocked == ("www.de", "example.org")
    assert covers(order.blocked, "www.de")
    assert covers(order.blocked, "a.www.de")
    assert not covers(order.blocked, "example.de")


def test_a_search_order_as_a_source(tools: Tools) -> None:
    source_id = order_for(tools, "climate", "weather", blocked=("shop.example",))
    view = tools.sources.get(source_id)
    assert (view.kind, view.name, view.start_url) == ("search", "climate", None)
    assert view.search == SearchOrder(("climate", "weather"), blocked=("shop.example",))
    with pytest.raises(SourceInputError):
        tools.sources.create(SourceDraft("search"), 2)
    # Contract mode is about one website, and there is none.
    draft = SourceDraft("search", search=SearchOrder(("x",)), contract=True, contract_note="Mail")
    assert not tools.sources.get(tools.sources.create(draft, 1)).contract
    assert tools.sources.get(tools.website()).search is None


# Which hits are taken


def hit(url: str, **changes: Any) -> SearchHit:
    return SearchHit.model_validate({"url": url, "title": "Title"} | changes)


def taken(order: SearchOrder, *answers: tuple[str, Sequence[SearchHit]]) -> tuple[Hits, list[str]]:
    hits = Hits(order, START)
    return hits, [page.url for page in hits.take(answers)]


def test_the_terms_take_turns_and_an_address_counts_once() -> None:
    first = [hit("https://a.example/1"), hit("https://a.example/2"), hit("https://a.example/3")]
    second = [hit("http://www.a.example/2/?utm_source=x"), hit("https://b.example/1")]
    hits = Hits(SearchOrder(("one", "two")), START)
    pages = hits.take([("one", first), ("two", second)])
    assert [(page.url, page.origin) for page in pages] == [
        ("https://a.example/1", "search:one"),
        ("http://www.a.example/2/", "search:two"),
        ("https://b.example/1", "search:two"),
        ("https://a.example/3", "search:one"),
    ]
    assert hits.found == 4
    assert hits.take([("one", first)]) == []
    assert hits.found == 4


def test_addresses_lose_their_tracking() -> None:
    urls = [
        "https://a.example/x?utm_source=n&id=3&fbclid=1",
        "https://a.example/x?gclid=2&id=3",
        "https://a.example/x?id=3&mc_cid=4&mc_foo=5",
        "https://a.example/x?ID=3",
    ]
    _, found = taken(SearchOrder(("t",)), ("t", [hit(url) for url in urls]))
    assert found == ["https://a.example/x?id=3", "https://a.example/x?ID=3"]


@pytest.mark.parametrize(
    "host",
    [
        *("localhost", "localhost:8080", "127.0.0.1", "169.254.169.254", "192.168.1.1:81"),
        *("10.0.0.1", "[::1]", "[fd00::1]", "2130706433", "127.1", "0x7f.0.0.1", "nas"),
        *("printer.local", "wiki.internal", "a.localhost", "nas."),
    ],
)
def test_hits_inside_of_a_network_are_left_out(host: str) -> None:
    order = SearchOrder(("x",))
    hits, urls = taken(order, ("x", [hit(f"http://{host}/1"), hit("https://8.8.8.8/")]))
    assert urls == ["https://8.8.8.8/"]
    assert hits.found == 1


def test_what_does_not_fit_is_counted() -> None:
    order = SearchOrder(("t",), allowed=("a.example",), blocked=("shop.a.example",), period="week")
    old = (START - timedelta(days=20)).isoformat()
    new = (START - timedelta(days=5)).replace(tzinfo=None).isoformat()
    hits, found = taken(
        order,
        (
            "t",
            [
                hit("https://b.example/1"),
                hit("https://shop.a.example/1"),
                hit("https://a.example/old", published=old),
                hit("https://a.example/new", published=new),
                hit("https://news.a.example/undated", published="yesterday"),
                hit("not an address"),
            ],
        ),
    )
    assert found == ["https://a.example/new", "https://news.a.example/undated"]
    assert (hits.found, hits.outside) == (2, 3)


def test_the_words_of_a_hit() -> None:
    hits = Hits(SearchOrder(("t",)), START)
    pages = hits.take(
        [
            (
                "t",
                [
                    hit("https://a.example/1", snippet="  Some\n text ", published="2026-12-20"),
                    hit("https://a.example/2", title="https://a.example/2", snippet="x " * 5000),
                ],
            )
        ]
    )
    assert (pages[0].title, pages[0].snippet, pages[0].lastmod) == (
        "Title",
        "Some text",
        "2026-12-20",
    )
    assert pages[1].title is None
    assert len(pages[1].snippet or "") <= 500
    (long,) = hits.take([("t", [hit("https://a.example/3", title="x " * 50_000)])])
    assert len(long.title or "") <= 300
    assert (long.title or "").endswith("…")


# A search


def test_a_search_from_start_to_end(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {
                "climate": [{"url": "https://a.example/1", "title": "One", "snippet": "About one"}],
                "weather": ["https://b.example/1?utm_medium=x"],
            }
            source_id = order_for(tools, "climate", "weather", language="de", period="week")
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.error_code, view.warnings) == ("finished", None, [])
            assert (view.found, view.added, view.outside, view.missing) == (2, 2, 0, 0)
            assert view.stage == "search"
            pages = pages_of(tools, source_id)
            one = pages["https://a.example/1"]
            assert (one.title, one.snippet, one.origin) == ("One", "About one", "search:climate")
            assert (one.decision, one.decided_by) == ("open", None)
            assert pages["https://b.example/1"].origin == "search:weather"
            assert fake.searches[0] == {
                "query": "climate",
                "page": 1,
                "max_results": 50,
                "language": "de",
                "time_range": "month",  # the worker knows no week, so the rest is done here
            }

    run(test)


def test_the_same_hits_every_day_bring_nothing(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"climate": some(10)}
            source_id = order_for(tools)
            async with tools.running():
                await tools.discover(source_id)
                before = pages_of(tools, source_id)
                asked = len(fake.searches)
                fake.hits["climate"] = [f"{url}?utm_campaign=today" for url in some(10)]
                view = await tools.discover(source_id)
                assert (view.found, view.added, view.missing) == (10, 0, 0)
                # What is known already does not lead to further pages of results.
                assert len(fake.searches) == asked + 1
                assert pages_of(tools, source_id) == before
                fake.hits["climate"] = ["https://new.example/1", *some(9)]
                view = await tools.discover(source_id)
            assert view.added == 1
            assert len(pages_of(tools, source_id)) == 11

    run(test)


def test_never_more_new_hits_than_wanted(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"one": some(30), "two": some(30, "b.example")}
            source_id = order_for(tools, "one", "two", most_new=25)
            async with tools.running():
                view = await tools.discover(source_id)
                assert (view.added, view.warnings) == (25, ["most_new_reached"])
                hosts = [url.split("/")[2] for url in pages_of(tools, source_id)]
                assert sorted((hosts.count("a.example"), hosts.count("b.example"))) == [12, 13]
                # The next one goes on with what was left.
                view = await tools.discover(source_id)
            assert (view.added, len(pages_of(tools, source_id))) == (25, 50)

    run(test)


def test_it_looks_at_some_pages_of_results_only(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"climate": some(200), "weather": some(3, "b.example")}
            source_id = order_for(tools, "climate", "weather", most_new=500)
            async with tools.running():
                view = await tools.discover(source_id)
            assert view.added == MOST_PAGES * 10 + 3
            asked = [body["query"] for body in fake.searches]
            assert (asked.count("climate"), asked.count("weather")) == (MOST_PAGES, 2)

    run(test)


def test_a_thousand_domains(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.search_page = 50
            terms = [f"term {n}" for n in range(MAX_TERMS)]
            for n, term in enumerate(terms):
                fake.hits[term] = [f"https://site-{n}-{m}.example/" for m in range(50)]
            source_id = order_for(tools, *terms, most_new=500)
            async with tools.running():
                await tools.discover(source_id)
                await tools.discover(source_id)
            assert tools.sources.card(source_id).found == 1000
            (*shown, rest) = tools.sources.tree(source_id, most=50)
            assert (len(shown), rest.more) == (50, 950)

    run(test)


def searched(
    tools: Tools, source_id: int, hits: dict[str, list[Any]], errors: dict[str, Any] | None = None
) -> tuple[DiscoveryView, list[tuple[str, int]]]:
    """How the search ends, and what the worker was asked for: each question with its page."""

    async def test() -> tuple[DiscoveryView, list[tuple[str, int]]]:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits, fake.search_errors = hits, errors or {}
            async with tools.running():
                view = await tools.discover(source_id)
            return view, [(one["query"], one["page"]) for one in fake.searches]

    return asyncio.run(test())


def test_of_one_to_three_websites_only_these_are_asked_for(tools: Tools) -> None:
    source_id = order_for(tools, "optics", "lenses", allowed=("a.example", "b.example"))
    hits = {
        "optics site:a.example": [*some(12), "https://elsewhere.example/1"],
        "optics site:b.example": some(1, "www.b.example"),
        "lenses site:a.example": some(1),
    }
    view, asked = searched(tools, source_id, hits)

    assert asked[:4] == [
        ("optics site:a.example", 1),
        ("optics site:b.example", 1),
        ("lenses site:a.example", 1),
        ("lenses site:b.example", 1),
    ]
    assert asked[4:6] == [("optics site:a.example", 2), ("optics site:b.example", 2)]
    assert (view.state, view.added, view.outside) == ("finished", 13, 1)
    assert {one.origin for one in pages_of(tools, source_id).values()} == {"search:optics"}


def test_one_of_two_websites_fails(tools: Tools) -> None:
    source_id = order_for(tools, "optics", allowed=("a.example", "b.example"))
    hits = {"optics site:b.example": some(2, "b.example")}
    view, _ = searched(tools, source_id, hits, {"optics site:a.example": DOWN})
    assert (view.state, view.added, view.warnings) == ("finished", 2, ["term_failed"])


def test_of_many_domains_the_whole_web_is_asked(tools: Tools) -> None:
    source_id = order_for(tools, "optics", allowed=[f"{one}.example" for one in "abcd"])
    assert searched(tools, source_id, {})[1] == [("optics", 1)]


def test_a_search_in_one_website_is_called_like_it(tools: Tools) -> None:
    source_id = order_for(tools, "optics", "lenses", allowed=("xn--mnchen-3ya.example",))
    assert tools.sources.get(source_id).name == "optics · münchen.example"


def test_what_a_user_has_left_out_does_not_come_back(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits["climate"] = [
                "https://a.example/1",
                "https://b.example/1",
                "https://c.example/0",
            ]
            source_id = order_for(tools, take="all", most_new=3)
            async with tools.running():
                await tools.discover(source_id)
                pages = pages_of(tools, source_id)
                assert {page.decision for page in pages.values()} == {"selected"}
                tools.sources.decide_pages(source_id, [pages["https://a.example/1"].id], False)
                tools.sources.decide_node(source_id, "b.example/", "", False)
                tools.sources.block_domain(source_id, "c.example")
                fake.hits["climate"] = [
                    "https://a.example/1",
                    "https://b.example/2",
                    "https://www.c.example/2",
                    "https://news.c.example/2",
                    "https://d.example/1",
                ]
                view = await tools.discover(source_id)
            assert view.added == 1
            decisions = {url: page.decision for url, page in pages_of(tools, source_id).items()}
            assert decisions == {
                "https://a.example/1": "rejected",
                "https://b.example/1": "rejected",
                "https://c.example/0": "rejected",
                "https://d.example/1": "selected",
            }

    run(test)


def test_a_domain_that_is_blocked_while_the_search_runs(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"one": some(1), "two": some(1, "b.example")}
            source_id = order_for(tools, "one", "two")
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: len(fake.searches) == 1)
                tools.sources.block_domain(source_id, "a.example")
                await tools.until(lambda: tools.over(source_id))
            assert set(pages_of(tools, source_id)) == {"https://b.example/0"}

    run(test)


def test_blocking_and_allowing_again(tools: Tools) -> None:
    source_id = order_for(tools)

    def add(*urls: str) -> int:
        pages = Hits(SearchOrder(("climate",)), START).take([("climate", [hit(u) for u in urls])])
        with tools.database.write() as session:
            return tools.sources.add_hits(session, source_id, pages, 10).added

    assert add("https://a.example/1", "https://shop.a.example/1", "https://b.example/1") == 3
    change(tools, source_id, blocked=("a.example",))
    states = {url: page.decision for url, page in pages_of(tools, source_id).items()}
    assert states == {
        "https://a.example/1": "rejected",
        "https://shop.a.example/1": "rejected",
        "https://b.example/1": "open",
    }
    tools.sources.block_domain(source_id, "a.example")  # twice does no harm
    order = tools.sources.get(source_id).search
    assert order
    assert order.blocked == ("a.example",)
    assert add("https://a.example/2") == 0
    change(tools, source_id, blocked=())
    assert add("https://a.example/1", "https://a.example/2") == 1
    with pytest.raises(ValueError, match="search order"):
        tools.sources.block_domain(tools.website(), "a.example")
    with tools.database.write() as session:
        session.execute(update(Source).values(removing_at=tools.time()))
    with pytest.raises(SourceBusyError):
        tools.sources.block_domain(source_id, "b.example")


# What can go wrong


def test_one_term_fails_and_one_engine_is_down(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"one": some(2)}
            fake.search_errors["two"] = DOWN
            fake.engines_down = ["bing"]
            source_id = order_for(tools, "one", "two")
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.added) == ("finished", 2)
            assert set(view.warnings) == {"term_failed", "engines_failed"}
            assert [body["query"] for body in fake.searches].count("two") == 2

    run(test)


def test_all_terms_fail(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.search_errors = {"one": DOWN, "two": DOWN | {"retryable": False}}
            source_id = order_for(tools, "one", "two")
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.error_code) == ("failed", "search_failed")
            assert len(fake.searches) == 3
            assert pages_of(tools, source_id) == {}

    run(test)


def test_no_hits_are_no_error(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            source_id = order_for(tools)
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.found, len(fake.searches)) == ("finished", 0, 1)

    run(test)


def test_it_waits_for_a_worker_that_can_search(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake, tools.fake() as other:
            fake.features["search"] = False
            other.hits = {"climate": some(1)}
            other.search_max_results = 5
            tools.register(fake, "Plain")
            source_id = order_for(tools)
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).waits == "no_search_worker")
                tools.register(other, "Other")
                tools.dispatcher.wake()
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).added == 1
            assert not fake.searches
            assert {body["max_results"] for body in other.searches} == {5}

    run(test)


def test_only_the_chosen_workers_search(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as first, tools.fake() as second:
            tools.register(first, "One")
            chosen = tools.register(second, "Two")
            source_id = order_for(tools, "one", "two")
            tools.sources.set_workers(source_id, [chosen])
            async with tools.running():
                await tools.discover(source_id)
            assert (len(first.searches), len(second.searches)) == (0, 2)

    run(test)


def test_a_search_is_cancelled(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            source_id = order_for(tools, *(f"term {n}" for n in range(20)))
            async with tools.running():
                discovery_id = tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: len(fake.searches) > 1)
                tools.discoveries.cancel(discovery_id)
                await tools.time.sleep(6)
                asked = len(fake.searches)
                await tools.time.sleep(6)
            assert (tools.latest(source_id).state, len(fake.searches)) == ("cancelled", asked)
            assert asked < 20

    run(test)


def test_two_seconds_between_all_searches(tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    times: list[float] = []
    search = WorkerClient.search

    def watched(self: Any, body: dict[str, Any]) -> Any:
        times.append(tools.time.timestamp())
        return search(self, body)

    monkeypatch.setattr(WorkerClient, "search", watched)

    async def test() -> None:
        with tools.fake() as fake, tools.fake() as other:
            tools.register(fake, "One")
            tools.register(other, "Two")
            ids = [order_for(tools, "a", "b", "c") for _ in range(2)]
            async with tools.running():
                for source_id in ids:
                    tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: all(tools.over(one) for one in ids))
            assert len(times) == 6
            assert min(b - a for a, b in pairwise(times)) > 1.5

    run(test)


def test_a_restart_does_not_go_over_the_limit(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.hits = {"climate": some(100)}
            source_id = order_for(tools, most_new=25)
            async with tools.running():
                tools.discoveries.begin(source_id, 1)
                await tools.until(lambda: tools.latest(source_id).added >= 10)
            async with tools.running():
                await tools.until(lambda: tools.over(source_id))
            assert tools.latest(source_id).added == 25
            assert len(pages_of(tools, source_id)) == 25

    run(test)


def test_the_worker_does_not_answer(tools: Tools) -> None:
    async def test() -> None:
        with tools.fake() as fake:
            tools.register(fake)
            fake.answers[SEARCH] = Answer(403, b"{}")
            source_id = order_for(tools)
            async with tools.running():
                view = await tools.discover(source_id)
            assert (view.state, view.error_code) == ("failed", "forbidden")

    run(test)


def test_a_list_still_has_nothing_to_discover(tools: Tools) -> None:
    source_id = tools.sources.create(SourceDraft("list", "List"), 1)
    with pytest.raises(ValueError, match="search order"):
        tools.discoveries.begin(source_id, 1)
    with tools.database.read() as session:
        assert session.scalar(select(Page.id)) is None

"""Cutting the pages of a source into groups."""

import random
from collections import Counter
from collections.abc import Collection
from typing import Any

import pytest
from sqlalchemy import insert, update

from conftest import Clock
from harvester.db import Database
from harvester.selection.groups import (
    MOST,
    NAMED,
    Group,
    NodeCount,
    Sample,
    cut,
    node_counts,
    page_ids,
    samples,
    shape,
)
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.sources.tree import rule_for
from harvester.sources.urls import node_of
from selection.cases import CASES, Case
from sourcing import add_users, insert_records
from speed import cost_of

SITE = "https://e.example"


def rows_of(case: Case) -> list[NodeCount]:
    places = Counter((node_of(page.url), page.origin) for page in case.pages)
    return [NodeCount(*place, count) for place, count in places.items()]


def check(rows: Collection[NodeCount], groups: Collection[Group]) -> None:
    """Every page is in exactly one group, the one that a rule for it would decide."""
    assert len(groups) <= MOST
    assert [one.number for one in groups] == list(range(1, len(groups) + 1))
    keys = dict.fromkeys((one.key for one in groups), None)
    assert len(keys) == len(groups)
    pages: Counter[tuple[str, str]] = Counter()
    for row in rows:
        key = rule_for(keys, row.node, row.origin)
        assert key is not None or ("", "") in keys, row
        pages[key or ("", "")] += row.pages
    assert {one.key: one.pages for one in groups} == {k: n for k, n in pages.items() if n}


def by_key(groups: Collection[Group]) -> dict[tuple[str, str], int]:
    return {one.key: one.pages for one in groups}


@pytest.mark.parametrize("name", CASES)
def test_every_page_in_one_group(name: str) -> None:
    rows = rows_of(CASES[name])
    groups = cut(rows, {})
    check(rows, groups)
    assert groups == cut(reversed(rows), {})  # whatever the order


@pytest.mark.parametrize("seed", range(60))
def test_every_page_in_one_group_of_a_random_tree(seed: int) -> None:
    dice = random.Random(seed)  # noqa: S311
    names = ["blog", "2019", "2020", "2021", "2022", "2023", "a", "b7", "shop", "img_1", "mai"]
    names += [f"n{n}" for n in range(dice.choice([3, 90]))]
    hosts = [f"h{n}.example" for n in range(dice.choice([1, 2, 80]))]
    rows: dict[tuple[str, str], NodeCount] = {}
    for _ in range(dice.choice([5, 60, 800])):
        path = [dice.choice(names) for _ in range(dice.randrange(5))]
        place = ("/".join([dice.choice(hosts), *path, ""]), dice.choice(["link", "feed", "file"]))
        rows[place] = NodeCount(*place, dice.choice([1, 2, 30, 500]))
    some = dice.sample(sorted(rows), min(len(rows), dice.choice([0, 3, 70])))
    rules = {
        (node, origin if dice.random() < 0.3 else ""): dice.choice([True, False, None])
        for node, origin in some
    }
    groups = cut(rows.values(), rules)
    check(rows.values(), groups)
    if len(rules) < 20 and len(hosts) < 3:
        deciding = {rule_for(rules, *place) for place in rows} - {None}
        assert deciding <= by_key(groups).keys()


def test_the_lists_of_a_website_stay_apart() -> None:
    groups = by_key(cut(rows_of(CASES["wordpress"]), {}))
    home = "slow-letters.example/"
    assert groups[home, "wordpress:post"] == 800
    assert groups[home, "wordpress:page"] == 59
    assert groups[home, "sitemap:attachment-sitemap.xml"] == 140
    assert groups[f"{home}tag/", ""] == 180
    assert groups[f"{home}author/", ""] == 20


def test_years_stay_together_and_next_year_follows_them() -> None:
    groups = cut(rows_of(CASES["news"]), {})
    home = "tagblatt-nord.example/"
    found = by_key(groups)
    assert found[home, ""] == 4300
    assert found[home, "link"] == 3  # the imprint is not one of them
    assert found[f"{home}liveblog/", ""] == 120
    assert (groups[0].node, groups[0].is_rest) == (home, True)
    rules = dict.fromkeys(found, None)
    assert rule_for(rules, f"{home}2027/01/", "sitemap:sitemap-news.xml") == (home, "")


def test_four_years_are_four_folders() -> None:
    rows = [NodeCount(f"e.example/{year}/", "link", 10) for year in range(2020, 2024)]
    assert len(cut(rows, {})) == 4
    rows.append(NodeCount("e.example/2024/", "link", 10))
    assert by_key(cut(rows, {})) == {("e.example/", ""): 50}


def test_all_in_one_folder() -> None:
    rows = [NodeCount("e.example/de/wiki/", "link", 9)]
    assert by_key(cut(rows, {})) == {("e.example/de/wiki/", ""): 9}
    assert by_key(cut(rows, {("e.example/", ""): None})) == {("e.example/", ""): 9}
    # The next year belongs to this one.
    assert by_key(cut([NodeCount("e.example/2024/05/", "link", 9)], {})) == {("e.example/", ""): 9}


def test_a_rule_is_always_a_group() -> None:
    rows = rows_of(CASES["news"])
    home = "tagblatt-nord.example/"
    rules = {
        (home, ""): True,
        (f"{home}2021/", ""): False,
        (f"{home}2022/03/", "sitemap:sitemap-news.xml"): None,
        (f"{home}gone/", ""): False,  # without a page
    }
    groups = by_key(cut(rows, rules))
    assert rules.keys() - groups.keys() == {(f"{home}gone/", "")}
    # Many of them: the largest ones count.
    rows = [NodeCount(f"e.example/{n % 7}/f{n}x/", "link", n + 1) for n in range(100)]
    many = {(row.node, ""): True for row in rows}
    groups = by_key(cut(rows, many))
    assert len(groups) == MOST
    assert (rows[-1].node, "") in groups
    assert (rows[0].node, "") not in groups
    check(rows, cut(rows, many))


def test_what_is_selected_now() -> None:
    rows = [
        NodeCount("e.example/a/", "link", 3, 3),
        NodeCount("e.example/b/", "link", 3, 1),
        NodeCount("e.example/c/", "link", 3),
    ]
    assert {one.node[-2]: one.now for one in cut(rows, {})} == {
        "a": "all",
        "b": "some",
        "c": "none",
    }


def test_more_hosts_than_groups() -> None:
    rows = [NodeCount(f"h{n:03}.example/", "file", 1 + (n < 5)) for n in range(500)]
    groups = cut(rows, {})
    check(rows, groups)
    assert groups[0].key == ("", "")
    assert groups[0].is_rest


def test_a_folder_for_every_article() -> None:
    """The small ones do not use up the groups."""
    rows = [NodeCount(f"e.example/r/dish-{chr(97 + n % 26)}{n}y/", "link", 1) for n in range(900)]
    rows += [NodeCount("e.example/shop/", "link", 100), NodeCount("e.example/", "link", 5)]
    groups = by_key(cut(rows, {}))
    assert groups == {
        ("e.example/r/", ""): 900,
        ("e.example/shop/", ""): 100,
        ("e.example/", ""): 5,
    }


def equal_folders(count: int, pages: int) -> list[NodeCount]:
    return [
        NodeCount(f"e.example/{chr(97 + n % 26)}-{shape_free(n)}/", "link", pages)
        for n in range(count)
    ]


def shape_free(n: int) -> str:
    """A word of its own for each number, so that no two folders have names of one shape."""
    return "".join(chr(97 + int(digit)) for digit in str(n))


@pytest.mark.parametrize("count", [59, 60, 61, 99, 100, 101, 300, 5000])
def test_no_folder_disappears_without_a_word(count: int) -> None:
    rows = equal_folders(count, 40)
    groups = cut(rows, {})
    check(rows, groups)
    assert len(groups) == min(count, MOST)
    rest = [one for one in groups if one.is_rest]
    if count <= MOST:
        assert rest == []
        return
    (others,) = rest
    left = count - (MOST - 1)
    assert (others.key, others.pages, others.folders) == (("e.example/", ""), left * 40, left)
    assert others.is_crowded is (left > NAMED)
    # It names some of them, and none that has a group.
    own = {one.node for one in groups}
    assert len(others.names) == min(left, NAMED)
    assert all(f"e.example/{name}/" not in own for name in others.names)
    assert all((one.folders, one.is_crowded) == (0, False) for one in groups if one != others)


def test_small_folders_use_only_the_room_that_is_left() -> None:
    """Hundreds of small ones in one folder do not keep the others from being divided."""
    rows = [NodeCount(f"e.example/r/{shape_free(n)}/", "link", 4) for n in range(900)]
    rows += [NodeCount(f"e.example/shop/{one}/", "link", 700) for one in ("ware", "filter")]
    rows += [NodeCount("e.example/r/tiny/", "link", 1)]
    groups = cut(rows, {})
    check(rows, groups)
    found = by_key(groups)
    assert {("e.example/shop/ware/", ""), ("e.example/shop/filter/", "")} <= found.keys()
    assert len(groups) == MOST
    assert ("e.example/r/tiny/", "") not in found


def test_a_group_names_the_folders_in_it() -> None:
    (years, *_) = cut(rows_of(CASES["news"]), {})
    assert (years.folders, years.is_crowded) == (8, False)  # of one shape, so one kind of pages
    assert sorted(years.names) == [str(year) for year in range(2019, 2027)]
    rows = [NodeCount(f"e.example/r/dish-{shape_free(n)}/", "link", 1) for n in range(900)]
    (dishes,) = cut(rows, {})
    assert (dishes.node, dishes.folders, dishes.is_crowded) == ("e.example/r/", 900, False)


@pytest.mark.parametrize(
    ("names", "same"),
    [
        (("2024", "7", "12345"), "#"),
        (("mai", "October", "dez"), "month"),
        (("2024-05-01", "2023-11-30"), "#-#-#"),
        (("kapitel-1", "kapitel-12"), "kapitel-#"),
        (("0f8e2a91", "a3b9-44ce-91f0", "x7k2m9qa"), "id"),
        (("blog", "impressum", "Fächer"), None),
    ],
)
def test_shapes(names: tuple[str, ...], same: str | None) -> None:
    assert {shape(name) for name in names} == {same}


def test_a_page_that_says_nothing() -> None:
    def page(title: str, **more: Any) -> bool:
        return Sample(1, title, SITE, **({"has_title": False} | more)).is_bare

    assert page("12345")
    assert page("index id 77")
    assert not page("12345", has_title=True)
    assert not page("12345", text="Preis")
    assert not page("roter eimer")


# From the database


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    add_users(database)
    return SourceService(database, clock)


@pytest.fixture
def site(sources: SourceService) -> int:
    return sources.create(SourceDraft("website", start_url=SITE), 1)


def test_samples(sources: SourceService, site: int, database: Database, clock: Clock) -> None:
    pages = [FoundPage(f"{SITE}/blog/{n:03}-a-post", "link", f"Post {n}") for n in range(100)]
    pages += [FoundPage(f"{SITE}/shop/green-shoe", "link", type_guess="product", snippet="Shoe")]
    with database.write() as session:
        sources.add_found(session, site, pages)
        moment = clock()
        insert_records(
            session,
            [
                {
                    **{"page_id": 1, "source_id": site, "status": "new", "state": "success"},
                    **{"word_count": 2, "format": "text", "content_hash": "x", "title": "Read"},
                    **{"warnings": [], "page_data": {}, "content": "Wort " * 200},
                    **{"first_read_at": moment, "last_changed_at": moment},
                    **{"last_checked_at": moment},
                }
            ],
        )
        session.execute(update(Page).where(Page.id == 101).values(gone_at=None))
        session.execute(update(Page).where(Page.id == 50).values(gone_at=moment))
    sources.decide_pages(site, [3, 4], True)
    with database.read() as session:
        groups = cut(node_counts(session, site), {})
        blog, shop = (one.number for one in groups)
        shown = samples(session, site, groups)
        assert [one.title for one in shown[blog]][:2] == ["Read", "Post 14"]
        assert len(shown[blog]) == 8
        assert shown[blog][-1].title == "Post 99"
        assert len(shown[blog][0].text) in range(290, 301)
        (shoe,) = shown[shop]
        assert (shoe.title, shoe.has_title, shoe.type_guess) == ("green shoe", False, "product")
        assert shoe.text == "Shoe"
        assert len(samples(session, site, groups, 3)[blog]) == 3
        assert page_ids(session, site, groups, "selected") == {blog: [3, 4], shop: []}
        assert len(page_ids(session, site, groups, without_own=True)[blog]) == 97
        assert [one.pages for one in node_counts(session, site, "open")] == [97, 1]


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize("flat", [True, False])
def test_200_000_pages(site: int, database: Database, clock: Clock, flat: bool) -> None:
    def row(n: int) -> dict[str, Any]:
        path = f"/a{n % 80}b/{n}" if flat else f"/{2000 + n % 20}/{n % 997}/w{n}w"
        return {
            **{"source_id": site, "url": SITE + path, "url_key": path, "last_seen_at": clock()},
            **{"node": f"e.example{path.rpartition('/')[0]}/", "decision": "open"},
            **{"origin": f"sitemap:{n % 10}", "first_seen_at": clock(), "title": "T" * 60},
            "snippet": "s" * 100,
        }

    for start in range(0, 200_000, 20_000):
        with database.write() as session:
            session.connection().execute(
                insert(Page), [row(n) for n in range(start, start + 20_000)]
            )
    with database.read() as session:
        groups = cut(node_counts(session, site), {})
        shown = samples(session, site, groups)
        cost = cost_of(lambda: samples(session, site, cut(node_counts(session, site), {})), 6)
    print(f"groups with samples {cost:.2f} s")
    assert sum(one.pages for one in groups) == 200_000
    assert all(len(some) == 8 for some in shown.values())
    assert cost < 6

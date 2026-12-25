"""The rows of the tree, on a real database."""

from collections.abc import Iterable

import pytest
from sqlalchemy import select

from conftest import Clock
from harvester.db import Database
from harvester.sources.errors import NodeNotFoundError
from harvester.sources.models import Page
from harvester.sources.search import SearchOrder
from harvester.sources.service import FoundPage, PageFilter, SourceDraft, SourceService
from harvester.sources.tree import MAX_ROWS, Decision, TreeNode, decide
from sourcing import add_users

SITE = "https://example.org"


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    return SourceService(database, clock)


@pytest.fixture
def source_id(sources: SourceService, database: Database) -> int:
    add_users(database)
    return sources.create(SourceDraft("website", start_url=SITE), 1)


def add(
    sources: SourceService,
    database: Database,
    source_id: int,
    paths: Iterable[str],
    origin: str = "link",
) -> None:
    with database.write() as session:
        found = [FoundPage(SITE + path, origin) for path in paths]
        sources.add_found(session, source_id, found)


def shape(rows: Iterable[TreeNode]) -> list[tuple[str, int, bool]]:
    return [(row.label, row.total, row.has_children) for row in rows]


def test_the_most_specific_rule_wins() -> None:
    rules: dict[tuple[str, str], bool | None] = {
        ("a.org/", ""): True,
        ("a.org/b/", ""): False,
        ("a.org/b/", "feed"): True,
        ("a.org/b/c/", ""): True,
    }
    assert decide(rules, "a.org/x/y/", "link") == "selected"
    assert decide(rules, "a.org/b/", "link") == "rejected"
    assert decide(rules, "a.org/b/", "feed") == "selected"
    # A rule with an origin is about the pages directly in its node, as its row in the tree is.
    assert decide(rules, "a.org/b/d/", "feed") == "rejected"
    assert decide(rules, "a.org/b/c/", "link") == "selected"
    assert decide(rules, "b.org/", "link") == "open"
    assert decide(rules, "a.org.evil/", "link") == "open"


def test_a_rule_that_asks_shadows_the_one_above() -> None:
    rules: dict[tuple[str, str], bool | None] = {
        ("e/", ""): True,
        ("e/blog/", ""): None,
        ("e/blog/", "feed"): False,
        ("e/blog/2021/", ""): False,
    }
    assert decide(rules, "e/blog/2020/", "link") == "open"
    assert decide(rules, "e/blog/", "link") == "open"
    assert decide(rules, "e/blog/", "feed") == "rejected"
    assert decide(rules, "e/blog/2021/x/", "link") == "rejected"
    assert decide(rules, "e/x/", "link") == "selected"


def test_the_roots_are_the_hosts(
    sources: SourceService, database: Database, source_id: int
) -> None:
    with database.write() as session:
        sources.add_found(
            session,
            source_id,
            [
                FoundPage(url, "file")
                for url in (
                    "https://www.b.example/only/here/x",
                    "http://b.example/only/here/y",
                    "https://xn--bcher-kva.example/",
                    "https://b.example:8080/a",
                )
            ],
        )

    first, *others = sources.tree(source_id)
    assert (first.key, first.label, first.depth) == ("b.example/", "b.example", 0)
    assert (first.total, first.has_children, first.state) == (2, True, "none")
    assert [(row.label, row.has_children) for row in others] == [
        ("b.example:8080", False),
        ("bücher.example", False),
    ]
    assert sources.tree(source_id, "nowhere.example/") == []


def test_a_chain_is_one_row(sources: SourceService, database: Database, source_id: int) -> None:
    add(sources, database, source_id, ["/2024/01/02/a", "/2024/01/02/b", "/own/x", "/own/deep/y"])
    add(sources, database, source_id, ["/%C3%9Cbung/1/a", "/%C3%9Cbung/2/a", "/%C3%9Cbung/2/b"])

    rows = sources.tree(source_id, "example.org/")
    assert shape(rows) == [("Übung/", 3, True), ("2024/01/02/", 2, False), ("own/", 2, True)]
    assert [row.key for row in rows[1:]] == ["example.org/2024/01/02/", "example.org/own/"]
    assert [row.depth for row in rows] == [1, 3, 1]
    assert shape(sources.tree(source_id, rows[0].key)) == [("2/", 2, False), ("1/", 1, False)]
    assert shape(sources.tree(source_id, "example.org/own/")) == [("deep/", 1, False)]


def test_names_that_begin_alike_are_not_mixed_up(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add(sources, database, source_id, ["/a/1", "/a-b/1", "/a-b/2", "/ab/1", "/a/b/1"])

    assert shape(sources.tree(source_id, "example.org/")) == [
        ("a-b/", 2, False),
        ("a/", 2, True),
        ("ab/", 1, False),
    ]


def test_many_pages_of_several_origins_get_rows_of_their_own(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add(sources, database, source_id, [f"/{n}" for n in range(15)], "wordpress:post")
    add(sources, database, source_id, ["/a", "/b", "/c", "/d"], "feed")
    add(sources, database, source_id, ["/deep/1"])
    assert shape(sources.tree(source_id, "example.org/")) == [("deep/", 1, False)]  # 19 pages

    add(sources, database, source_id, ["/e"], "feed")
    (host,) = sources.tree(source_id)
    assert host.has_children
    rows = sources.tree(source_id, "example.org/")
    assert [(row.key, row.origin, row.label, row.total) for row in rows] == [
        ("example.org/", "wordpress:post", "", 15),
        ("example.org/", "feed", "", 5),
        ("example.org/deep/", "", "deep/", 1),
    ]

    sources.decide_node(source_id, "example.org/", "feed", True)
    assert [row.state for row in sources.tree(source_id, "example.org/")] == ["none", "all", "none"]
    # Without a folder below, the rows by origin alone make a node one that opens.
    add(sources, database, source_id, [f"/flat/{n}" for n in range(19)], "feed")
    add(sources, database, source_id, ["/flat/x"], "link")
    (flat,) = (row for row in sources.tree(source_id, "example.org/") if row.label == "flat/")
    assert flat.has_children


def test_many_children_end_in_one_row(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add(sources, database, source_id, [f"/d{n}/x" for n in range(MAX_ROWS + 5)])
    add(sources, database, source_id, ["/d204/y"])
    sources.decide_node(source_id, "example.org/", "", True)

    rows = sources.tree(source_id, "example.org/")
    assert len(rows) == MAX_ROWS + 1
    assert rows[0].label == "d204/"  # the largest first
    rest = rows[-1]
    assert (rest.key, rest.more, rest.total, rest.selected) == ("example.org/", 5, 5, 5)
    assert not rest.has_children
    assert all(row.more == 0 for row in rows[:-1])


def test_samples_are_titles_or_words(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add(sources, database, source_id, ["/a/erste-seite.html", "/b/zweite_seite"])
    with database.write() as session:
        titled = [FoundPage(f"{SITE}/a/{n}", "feed", title=f" Titel\n {n} ") for n in range(2)]
        sources.add_found(session, source_id, titled)

    a, b = sources.tree(source_id, "example.org/")
    assert a.samples == ["Titel 0", "Titel 1", "erste seite"]
    assert b.samples == ["zweite seite"]


def test_the_numbers_of_a_row(sources: SourceService, database: Database, clock: Clock) -> None:
    add_users(database)
    source_id = sources.create(SourceDraft("list", "Liste"), 1)
    sources.replace_list(source_id, [FoundPage(f"{SITE}/{n}", "file") for n in range(5)], 1)
    sources.replace_list(source_id, [FoundPage(f"{SITE}/{n}", "file") for n in range(1, 5)], 1)
    ids = [page.id for page in sources.pages(source_id, PageFilter()).items]
    sources.decide_pages(source_id, ids[:1], False)

    (row,) = sources.tree(source_id)
    assert (row.total, row.selected, row.rejected, row.news, row.gone) == (4, 3, 1, 0, 1)
    assert row.state == "some"
    sources.decide_node(source_id, row.key, "", True)
    assert sources.tree(source_id)[0].state == "all"


FLAT = {
    "sitemap:portal-sitemap.xml": 12,
    "sitemap:portal-sitemap2.xml": 9,
    "sitemap:post-sitemap.xml": 6,
    "wordpress:posts": 5,
    "wordpress:pages": 4,
    "sitemap:category-sitemap.xml": 3,
    "sitemap:post_tag-sitemap.xml": 2,
    "link": 1,
}
HOST = "example.org/"


def add_flat(sources: SourceService, database: Database, source_id: int) -> None:
    """A website that has all its pages side by side."""
    for origin, count in FLAT.items():
        name = origin.partition(":")[2] or origin
        add(sources, database, source_id, [f"/{name}-{n}" for n in range(count)], origin)


def test_a_flat_website_has_a_row_for_each_kind_of_page(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add_flat(sources, database, source_id)
    rows = sources.tree(source_id, HOST)
    assert [(row.origin, row.total) for row in rows] == [
        *(("~portal", 21), ("~post", 11), ("~/lists", 5), ("wordpress:pages", 4), ("link", 1)),
    ]
    assert rows[0].origins == ("sitemap:portal-sitemap.xml", "sitemap:portal-sitemap2.xml")
    assert rows[0].samples == [f"portal sitemap xml {n}" for n in range(3)]
    assert [row.has_children for row in rows] == [False, False, True, False, False]
    lists = [(one.origin, one.total) for one in rows[2].inside]
    assert lists == [("sitemap:category-sitemap.xml", 3), ("sitemap:post_tag-sitemap.xml", 2)]


def test_a_row_of_several_origins_is_decided_for_each(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add_flat(sources, database, source_id)
    sources.decide_node(source_id, HOST, "~portal", True)
    sources.decide_node(source_id, HOST, "~/lists", False)
    states = {row.origin: row.state for row in sources.tree(source_id, HOST)}
    assert states["~portal"] == "all"
    assert states["~post"] == "none"
    assert sources.pages(source_id, PageFilter(node=HOST, origin="~portal")).total == 21
    assert sources.pages(source_id, PageFilter(decision="rejected")).total == 5
    # What comes later follows the file in which it is.
    add(sources, database, source_id, ["/new"], "sitemap:portal-sitemap2.xml")
    assert sources.pages(source_id, PageFilter(decision="selected")).total == 22
    with pytest.raises(NodeNotFoundError):
        sources.decide_node(source_id, HOST, "~video", True)


def test_files_that_differ_only_by_a_number_are_no_reason_for_rows(
    sources: SourceService, database: Database, source_id: int
) -> None:
    for n in (1, 2):
        names = [f"/{n}-{m}" for m in range(15)]
        add(sources, database, source_id, names, f"sitemap:post-sitemap{n}.xml")
    (host,) = sources.tree(source_id)
    assert not host.has_children
    assert sources.tree(source_id, HOST) == []


def test_all_none_and_only_one(sources: SourceService, database: Database, source_id: int) -> None:
    add_flat(sources, database, source_id)
    add(sources, database, source_id, ["/a/b/1", "/a/b/2", "/a/c/1"])

    def chosen() -> int:
        return sources.pages(source_id, PageFilter(decision="selected")).total

    sources.decide_all(source_id, True)
    assert chosen() == 45
    sources.decide_node(source_id, "example.org/a/c/", "", False)
    sources.decide_all(source_id, False)
    assert chosen() == 0
    add(sources, database, source_id, ["/a/late"])
    assert chosen() == 0  # it was left out like all the rest

    sources.decide_only(source_id, "example.org/a/b/", "")
    assert chosen() == 2
    sources.decide_only(source_id, HOST, "~portal")
    assert chosen() == 21
    add(sources, database, source_id, ["/a/b/3"])
    add(sources, database, source_id, ["/p"], "sitemap:portal-sitemap2.xml")
    assert chosen() == 22
    sources.decide_only(source_id, HOST, "")
    assert chosen() == 48
    with pytest.raises(NodeNotFoundError):
        sources.decide_only(source_id, "nowhere.example/", "")
    assert chosen() == 48


def test_what_stays_selected_has_not_moved(
    sources: SourceService, database: Database, source_id: int, clock: Clock
) -> None:
    """Or others would hear that it is new."""
    add(sources, database, source_id, ["/a/1", "/b/1"])
    sources.decide_all(source_id, True)
    with database.read() as session:
        before = {url: at for url, at in session.execute(select(Page.url, Page.moved_at))}
    clock.advance(hours=1)
    sources.decide_only(source_id, "example.org/a/", "")
    with database.read() as session:
        after = {url: at for url, at in session.execute(select(Page.url, Page.moved_at))}
    assert after[f"{SITE}/a/1"] == before[f"{SITE}/a/1"]
    assert after[f"{SITE}/b/1"] == clock()


def test_the_choice_of_all_hits_is_none_for_later_ones(
    sources: SourceService, database: Database, source_id: int
) -> None:
    order = SearchOrder(terms=("klima",), take="review")
    search = sources.create(SourceDraft("search", "S", search=order), 1)

    def hit(host: str, path: str) -> None:
        with database.write() as session:
            found = [FoundPage(f"https://{host}.example/{path}", "search:klima")]
            sources.add_found(session, search, found)

    def count(decision: Decision) -> int:
        return sources.pages(search, PageFilter(decision=decision)).total

    hit("a", "1")
    hit("b", "1")
    sources.decide_all(search, True)
    assert count("selected") == 2
    hit("a", "2")
    assert count("open") == 1
    sources.decide_only(search, "b.example/", "")
    assert (count("selected"), count("rejected"), count("open")) == (1, 2, 0)
    hit("a", "3")
    assert count("open") == 1


def test_a_search_finds_kinds_of_pages_by_their_names(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add_flat(sources, database, source_id)
    add(sources, database, source_id, ["/portal/x"])
    words = {"~portal": "Portal", "~/lists": "Listing pages", "sitemap:category-sitemap.xml": "Cat"}

    def found(name: str) -> list[tuple[str, str, str, int]]:
        rows = sources.find_folders(source_id, name, 50, lambda key: words.get(key, key))
        return [(row.key, row.origin, row.label, row.total) for row in rows]

    assert found("PORTAL") == [
        (HOST, "~portal", "example.org/", 21),
        ("example.org/portal/", "", "example.org/portal/", 1),
    ]
    assert found("cat") == [(HOST, "sitemap:category-sitemap.xml", "example.org/", 3)]
    assert found("listing") == [(HOST, "~/lists", "example.org/", 5)]


def test_a_further_file_follows_the_others_of_its_kind(
    sources: SourceService, database: Database, source_id: int
) -> None:
    add_flat(sources, database, source_id)
    sources.decide_only(source_id, HOST, "~portal")

    def late(name: str) -> str:
        add(sources, database, source_id, [f"/late-{name}"], f"sitemap:{name}.xml")
        (page,) = sources.pages(source_id, PageFilter(text=f"late-{name}")).items
        return page.decision

    assert late("portal-sitemap3") == "selected"
    assert late("video-sitemap") == "rejected"
    # Where the files differ, or one has no rule of its own, nobody knows.
    sources.decide_node(source_id, HOST, "sitemap:portal-sitemap2.xml", False)
    assert late("portal-sitemap4") == "rejected"  # as the host
    sources.decide_node(source_id, HOST, "sitemap:post-sitemap.xml", True)
    assert late("post-sitemap2") == "rejected"


def test_a_new_kind_of_list_follows_the_others(
    sources: SourceService, database: Database, source_id: int
) -> None:
    """The tree has one row for all pages that only list others."""
    add_flat(sources, database, source_id)
    sources.decide_node(source_id, HOST, "", True)
    sources.decide_node(source_id, HOST, "~/lists", False)

    def late(name: str) -> str:
        add(sources, database, source_id, [f"/late-{name}"], f"sitemap:{name}.xml")
        (page,) = sources.pages(source_id, PageFilter(text=f"late-{name}")).items
        return page.decision

    assert late("author-sitemap") == "rejected"
    assert late("video-sitemap") == "selected"
    # Where they differ nobody knows, so what is said above counts.
    sources.decide_node(source_id, HOST, "sitemap:category-sitemap.xml", True)
    assert late("post_format-sitemap") == "selected"


def test_all_leaves_the_blocked_domains_out(sources: SourceService, database: Database) -> None:
    add_users(database)
    order = SearchOrder(("x",))
    source_id = sources.create(SourceDraft("search", search=order), 1)
    pages = [FoundPage(f"https://{one}.example/1", "search") for one in ("good", "spam")]
    with database.write() as session:
        sources.add_hits(session, source_id, pages, 100)
    sources.block_domain(source_id, "spam.example")

    def decided() -> dict[str, str]:
        found = sources.pages(source_id, PageFilter()).items
        return {one.url.split("/")[2].partition(".")[0]: one.decision for one in found}

    sources.decide_all(source_id, True)
    assert decided() == {"good": "selected", "spam": "rejected"}
    sources.decide_all(source_id, False)
    found = [("good.example/", ""), ("spam.example/", "")]
    sources.decide_nodes(source_id, found, True, spares_blocked=True)
    assert decided() == {"good": "selected", "spam": "rejected"}
    # A press on the domain itself still counts.
    sources.decide_node(source_id, "spam.example/", "", True)
    assert decided()["spam"] == "selected"
    sources.decide_only(source_id, "spam.example/", "")
    assert decided() == {"good": "rejected", "spam": "selected"}
    sources.decide_all(source_id, True)
    assert decided() == {"good": "selected", "spam": "selected"}

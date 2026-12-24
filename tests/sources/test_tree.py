"""The rows of the tree, on a real database."""

from collections.abc import Iterable

import pytest

from conftest import Clock
from harvester.db import Database
from harvester.sources.service import FoundPage, PageFilter, SourceDraft, SourceService
from harvester.sources.tree import MAX_ROWS, TreeNode, decide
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

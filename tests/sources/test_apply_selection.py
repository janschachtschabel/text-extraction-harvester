"""A whole selection in one step, and the mark that tells whether it still fits."""

import random
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from conftest import Clock
from harvester.db import Database
from harvester.queue.models import Run
from harvester.sources.errors import (
    NodeNotFoundError,
    SourceBusyError,
    SourceChangedError,
    SourceNotFoundError,
)
from harvester.sources.models import Page, SelectionRule
from harvester.sources.search import SearchOrder
from harvester.sources.service import (
    MAX_CHOICES,
    Applied,
    Choice,
    FoundPage,
    PageFilter,
    SourceDraft,
    SourceService,
    decide_hits,
    note_fit,
    unjudged_hits,
)
from harvester.sources.tree import decide, rule_for
from sourcing import add_users
from speed import cost_of, in_turns

SITE = "https://e.example"
BEN = 2


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    add_users(database)
    return SourceService(database, clock)


@pytest.fixture
def site(sources: SourceService) -> int:
    return sources.create(SourceDraft("website", start_url=SITE), BEN)


def add(
    sources: SourceService, source_id: int, *paths: str, origin: str = "link", site: str = SITE
) -> None:
    with sources._database.write() as session:
        found = [FoundPage(site + path, origin) for path in paths]
        sources.add_found(session, source_id, found)


def pages(database: Database, source_id: int) -> dict[str, Page]:
    with database.read() as session:
        query = select(Page).where(Page.source_id == source_id).order_by(Page.id)
        return {one.url.split("/", 3)[3]: one for one in session.scalars(query)}


def decisions(database: Database, source_id: int) -> dict[str, tuple[str, str | None]]:
    return {
        path: (one.decision, one.decided_by) for path, one in pages(database, source_id).items()
    }


def rules(database: Database, source_id: int) -> dict[tuple[str, str], bool | None]:
    with database.read() as session:
        query = select(SelectionRule).where(SelectionRule.source_id == source_id)
        return {(one.node, one.origin): one.take for one in session.scalars(query)}


def apply(
    sources: SourceService,
    source_id: int,
    choices: Sequence[Choice] = (),
    singles: dict[int, bool] | None = None,
    **more: Any,
) -> Applied:
    more = {"seen": sources.selection_mark(source_id)} | more
    return sources.apply_selection(source_id, choices, singles or {}, BEN, **more)


def test_apply_selection_is_one_step(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/a", "/shop/1", "/blog/1", "/blog/2020/1", "/blog/2020/2", "/blog/old/1")
    add(sources, site, "/blog/2", origin="feed")
    known = pages(database, site)
    sources.decide_node(site, "e.example/blog/old/", "", take=False)  # a rule of the user
    sources.decide_node(site, "e.example/shop/", "", take=True)  # one that no choice names
    sources.decide_pages(site, [known["blog/2020/2"].id], take=True)
    clock.advance(hours=1)

    seen: list[set[tuple[str, str | None]]] = []
    with database.read() as other:
        other.execute(select(Page.id)).all()  # its state of the database is from now on
        done = apply(
            sources,
            site,
            [
                Choice("e.example/blog/2020/", "", None),  # the order does not matter
                Choice("e.example/blog/", "feed", take=False),
                Choice("e.example/", "", take=False),
                Choice("e.example/blog/", "", take=True),
                Choice("e.example/blog/old/", "", take=False),
            ],
            wish="Alle Artikel",
        )
        seen.append({(one.decision, one.decided_by) for one in other.scalars(select(Page))})

    assert decisions(database, site) == {
        "a": ("rejected", "rule"),
        "shop/1": ("rejected", "rule"),
        "blog/1": ("selected", "rule"),
        "blog/2020/1": ("open", "rule"),  # which asks
        "blog/2020/2": ("selected", "user"),
        "blog/old/1": ("rejected", "rule"),
        "blog/2": ("rejected", "rule"),
    }
    assert done == Applied(selected=1, left=4, open=1, kept=1)
    assert rules(database, site) == {
        ("e.example/", ""): False,
        ("e.example/blog/", ""): True,
        ("e.example/blog/", "feed"): False,
        ("e.example/blog/2020/", ""): None,
        ("e.example/blog/old/", ""): False,
    }
    assert ("selected", "rule") in seen[0]  # the shop, as before
    assert sources.get(site).wish == "Alle Artikel"


def test_a_page_moves_only_if_its_place_is_another_one_in_the_end(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    """The folder above is left, but nobody has ever left the page."""
    add(sources, site, "/blog/1", "/x/1")
    sources.decide_node(site, "e.example/", "", take=True)
    before = clock()
    clock.advance(hours=1)
    choices = [Choice("e.example/", "", take=False), Choice("e.example/blog/", "", take=True)]
    apply(sources, site, choices)
    after = pages(database, site)
    assert (after["blog/1"].moved_at, after["x/1"].moved_at) == (before, clock())


def test_single_pages_change_no_rule(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/1", "/2", "/3", "/4")
    other = sources.create(SourceDraft("website", start_url="https://f.example"), BEN)
    add(sources, other, "/9", site="https://f.example")
    known = {path: one.id for path, one in pages(database, site).items()}
    foreign = pages(database, other)["9"].id
    sources.decide_pages(site, [known["3"], known["4"]], take=False)

    done = apply(
        sources,
        site,
        [Choice("e.example/", "", None)],
        {known["1"]: True, known["2"]: False, known["3"]: True, foreign: True},
    )

    assert decisions(database, site) == {
        "1": ("selected", "user"),
        "2": ("rejected", "user"),
        "3": ("selected", "user"),
        "4": ("rejected", "user"),
    }
    assert done == Applied(selected=2, left=1, open=0, kept=1)
    assert decisions(database, other) == {"9": ("open", None)}
    # And without a rule at all.
    assert apply(sources, site, singles={known["2"]: True}) == Applied(1, 0, 0, 0)
    assert rules(database, site) == {("e.example/", ""): None}


def test_what_is_found_below_a_rule_that_asks(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/x/1", "/blog/1")
    choices = [Choice("e.example/", "", take=True), Choice("e.example/blog/", "", None)]
    apply(sources, site, choices)
    # Also what was there before the first reading waits for a decision, and says so.
    assert sources.card(site).news == 1
    with database.write() as session:
        session.add(
            Run(
                **{"title": "R", "kind": "harvest", "state": "finished", "contract": False},
                **{"options": {}, "pages_per_minute": 1, "pages_at_once": 1, "source_id": site},
                created_at=clock(),
            )
        )
    clock.advance(hours=1)
    add(sources, site, "/x/2", "/blog/2", "/blog/2027/1")
    assert decisions(database, site) == {
        "x/1": ("selected", "rule"),
        "blog/1": ("open", "rule"),
        "x/2": ("selected", "rule"),
        "blog/2": ("open", "rule"),
        "blog/2027/1": ("open", "rule"),
    }
    assert sources.card(site).news == 3
    assert {row.key: row.news for row in sources.tree(site, "e.example/")}["e.example/blog/"] == 3
    news = sources.pages(site, PageFilter(is_news=True)).items
    assert [one.url for one in news] == [f"{SITE}/blog/{one}" for one in ("1", "2", "2027/1")]
    # A tick in the tree decides about the folder, as always.
    sources.decide_node(site, "e.example/blog/", "", take=False)
    assert rules(database, site)[("e.example/blog/", "")] is False
    assert sources.card(site).news == 0


def test_such_a_rule_also_holds_for_the_hits_of_a_search_that_takes_all(
    sources: SourceService, database: Database
) -> None:
    order = SourceDraft("search", search=SearchOrder(("x",), take="all"))
    source_id = sources.create(order, BEN)
    with database.write() as session:
        sources.add_hits(session, source_id, [FoundPage(f"{SITE}/1", "search:x")], 9)
    apply(sources, source_id, [Choice("e.example/", "", None)])
    with database.write() as session:
        hits = [FoundPage(f"{SITE}/2", "search:x"), FoundPage("https://f.example/3", "search:x")]
        sources.add_hits(session, source_id, hits, 9)
    assert decisions(database, source_id) == {
        "1": ("selected", "user"),
        "2": ("open", "rule"),
        "3": ("selected", "user"),
    }


def test_the_mark(sources: SourceService, site: int, database: Database, clock: Clock) -> None:
    add(sources, site, "/a/1", "/a/2", "/b/1")
    known = pages(database, site)
    one, two = known["a/1"].id, known["a/2"].id

    def gone(page_id: int) -> None:
        with database.write() as session:
            session.execute(update(Page).where(Page.id == page_id).values(gone_at=clock()))

    def swap() -> None:
        """As many are selected as before."""
        clock.advance(seconds=1)
        sources.decide_pages(site, [one], take=False)
        sources.decide_pages(site, [two], take=True)

    def one_goes_and_one_comes() -> None:
        gone(known["b/1"].id)
        add(sources, site, "/b/2")

    steps: list[Callable[[], object]] = [
        lambda: sources.decide_pages(site, [one], take=True),
        swap,
        lambda: sources.decide_node(site, "e.example/nowhere-else/", "", take=True),
        lambda: add(sources, site, "/nowhere-else/1"),
        lambda: sources.decide_node(site, "e.example/nowhere-else/", "", take=True),
        lambda: sources.decide_node(site, "e.example/nowhere-else/", "", take=False),
        lambda: apply(sources, site, [Choice("e.example/nowhere-else/", "", None)]),
        one_goes_and_one_comes,
        # The same decision, but now that of a user.
        lambda: sources.decide_pages(site, [known["b/1"].id], take=False),
        # A page moves to another line of the tree and of a card.
        lambda: add(sources, site, "/a/1", origin="sitemap:a.xml"),
    ]
    marks = [sources.selection_mark(site)]
    for step in steps:
        clock.advance(seconds=1)
        try:
            step()
        except NodeNotFoundError:
            assert sources.selection_mark(site) == marks[-1]
            continue
        marks.append(sources.selection_mark(site))
        assert sources.selection_mark(site) == marks[-1]
    assert len(set(marks)) == len(marks) == len(steps)
    # What does not concern the selection.
    sources.update(site, SourceDraft("website", "Other", start_url=SITE), BEN)
    assert sources.selection_mark(site) == marks[-1]
    add(sources, site, "/a/1", "/a/2")  # they are found once more
    assert sources.selection_mark(site) == marks[-1]
    with pytest.raises(SourceNotFoundError):
        sources.selection_mark(99)


def test_refusals_change_nothing(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/a/1")
    seen = sources.selection_mark(site)
    sources.decide_node(site, "e.example/a/", "", take=True)
    before = decisions(database, site)
    everything = [Choice("e.example/", "", take=False)]
    with pytest.raises(SourceChangedError):
        apply(sources, site, everything, seen=seen, wish="x")
    for node in ("", "e.example", "/"):
        with pytest.raises(NodeNotFoundError):
            apply(sources, site, [Choice(node, "", take=False)])
    sources.queue.changing_sources.add(site)
    with pytest.raises(SourceBusyError):
        apply(sources, site, everything)
    with pytest.raises(SourceNotFoundError):
        sources.apply_selection(99, everything, {}, BEN, seen="")
    assert decisions(database, site) == before
    assert sources.get(site).wish is None


def test_as_many_choices_as_a_card_may_have(
    sources: SourceService, site: int, database: Database
) -> None:
    """Side by side, which is the hardest for the database."""
    add(sources, site, *(f"/{n}/1" for n in range(MAX_CHOICES)))
    choices = [Choice(f"e.example/{n}/", "", take=True) for n in range(MAX_CHOICES)]
    assert apply(sources, site, choices).selected == MAX_CHOICES
    with pytest.raises(ValueError, match="too many"):
        apply(sources, site, [*choices, Choice("e.example/x/", "", take=True)])


def test_random_selections_agree_with_the_rules(
    sources: SourceService, site: int, database: Database
) -> None:
    """Whatever stands in the database is what `decide` says about a page that comes later."""
    chance = random.Random(7)  # noqa: S311 - no secret
    folders = ["", *(f"{a}/" for a in "xyz"), *(f"{a}/{b}/" for a in "xyz" for b in "pq")]
    for origin in ("link", "feed"):
        add(sources, site, *(f"/{one}{origin}{n}" for one in folders for n in "12"), origin=origin)
    for _ in range(40):
        some = chance.sample(folders, chance.randint(1, 5))
        choices = [
            Choice(
                f"e.example/{one}",
                chance.choice(["", "", "feed"]),
                chance.choice([True, False, None]),
            )
            for one in some
        ]
        before = rules(database, site)
        done = apply(sources, site, choices)
        after = rules(database, site)
        named = {(one.node, one.origin): one.take for one in choices}
        covered = {
            key: any(
                key == (node, origin) if origin else key[0].startswith(node)
                for node, origin in named
            )
            for key in before
        }
        assert after == {k: v for k, v in before.items() if not covered[k]} | named
        for page in pages(database, site).values():
            assert page.decision == decide(after, page.node, page.origin), page.url
            is_ruled = rule_for(after, page.node, page.origin) is not None
            assert page.decided_by == ("rule" if is_ruled else None)
        assert done.kept == 0


@pytest.mark.xdist_group("measured")
def test_200_000_pages(sources: SourceService, site: int, database: Database, clock: Clock) -> None:
    """60 folders, a flat one that is split by 10 origins, and somebody who reads meanwhile."""
    count = 200_000

    def row(n: int) -> dict[str, Any]:
        flat = n % 2 == 0
        path = f"/flat/{n}" if flat else f"/f{n % 59}/{n % 997}/{n}"
        return {
            **{"source_id": site, "url": SITE + path, "url_key": path, "last_seen_at": clock()},
            **{"node": f"e.example{path.rpartition('/')[0]}/", "decision": "open"},
            **{"origin": f"sitemap:{n // 2 % 10}", "first_seen_at": clock(), "title": "T" * 60},
            "snippet": "s" * 100,
        }

    for start in range(0, count, 20_000):
        with database.write() as session:
            session.connection().execute(
                insert(Page), [row(n) for n in range(start, start + 20_000)]
            )
    choices = [
        Choice("e.example/", "", take=False),
        *(Choice(f"e.example/f{n}/", "", [True, False, None][n % 3]) for n in range(1, 50)),
        *(Choice("e.example/flat/", f"sitemap:{n}", take=n % 2 == 0) for n in range(10)),
    ]
    assert len(choices) == 60
    waits: list[float] = []
    over = threading.Event()

    def look() -> None:
        while not over.is_set():
            began = time.perf_counter()
            sources.selection_mark(site)
            waits.append(time.perf_counter() - began)
            time.sleep(0.05)

    seen = sources.selection_mark(site)
    mark = cost_of(lambda: sources.selection_mark(site), 0.2)
    assert mark < 0.2
    reader = threading.Thread(target=look)
    reader.start()
    began, worked = time.perf_counter(), time.process_time()
    done = sources.apply_selection(site, choices, {}, BEN, seen=seen)
    took, work = time.perf_counter() - began, time.process_time() - worked
    over.set()
    reader.join()
    print(f"mark {mark:.3f} s, 60 choices {work:.2f} s, mark meanwhile {max(waits):.3f} s")
    assert work < 10
    assert in_turns(waits, took)
    assert done.selected + done.left + done.open == count
    assert done.selected > 50_000
    # Nothing is warm after so many changes.
    cold = cost_of(lambda: sources.selection_mark(site), 0.4, tries=1)
    print(f"cold {cold:.3f}")
    assert cold < 0.4


# What the language model says


def test_a_doubt_lasts_until_a_user_decides(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/blog/1", "/blog/2", "/blog/3", "/x/1")
    sources.decide_node(site, "e.example/", "", True)
    ids = {path: one.id for path, one in pages(database, site).items()}
    sources.decide_pages(site, [ids["blog/2"]], True)

    def say(**found: str | None) -> None:
        clock.advance(hours=1)
        with database.write() as session:
            said = {ids[path.replace("_", "/")]: why for path, why in found.items()}
            note_fit(session, site, said, clock())

    mark, before = sources.selection_mark(site), clock()
    say(blog_1="Ein Termin", blog_2="Ein Termin", blog_3=None, x_1="")
    now = pages(database, site)
    # A user has decided about the second one.
    assert [now[path].doubt for path in ids] == ["Ein Termin", None, None, ""]
    assert [now[path].moved_at == clock() for path in ids] == [True, False, False, True]
    assert {one.decision for one in now.values()} == {"selected"}
    assert sources.selection_mark(site) != mark
    card = sources.card(site)
    assert (card.selected, card.doubtful, card.kept_back) == (4, 2, 2)
    found = sources.pages(site, PageFilter(is_doubtful=True))
    assert [(one.id, one.doubt) for one in found.items] == [
        (ids["blog/1"], "Ein Termin"),
        (ids["x/1"], ""),
    ]
    # The same once more is no move, and a page that fits after all comes back.
    said_at = clock()
    say(blog_1="Doch ein Termin")
    assert pages(database, site)["blog/1"].moved_at == said_at > before
    say(blog_1=None)
    fitting = pages(database, site)["blog/1"]
    assert (fitting.doubt, fitting.moved_at) == (None, clock())

    # Every decision of a user ends it, also one that changes nothing else.
    for decide_it, moves in (
        (lambda: sources.decide_pages(site, [ids["x/1"]], True), True),
        (lambda: sources.decide_node(site, "e.example/x/", "", True), True),
        (lambda: sources.decide_node(site, "e.example/x/", "", False), False),
        (lambda: sources.decide_filtered(site, PageFilter(is_doubtful=True), True), True),
        (lambda: apply(sources, site, [Choice("e.example/", "", True)]), True),
        (lambda: apply(sources, site, [Choice("e.example/", "", False)]), False),
        (lambda: apply(sources, site, [], {ids["x/1"]: False}), False),
    ):
        with database.write() as session:
            session.execute(
                update(Page)
                .where(Page.id == ids["x/1"])
                .values(doubt="Nein", decision="selected", decided_by="rule", moved_at=before)
            )
        clock.advance(hours=1)
        decide_it()
        one = pages(database, site)["x/1"]
        assert one.doubt is None
        assert one.moved_at == (clock() if moves else before)  # it was kept back already


def test_hits_that_a_model_decides_about(
    sources: SourceService, database: Database, clock: Clock
) -> None:
    order = SearchOrder(("a",), take="fitting")
    source_id = sources.create(SourceDraft("search", search=order), BEN, wish="Artikel")
    assert sources.get(source_id).wish == "Artikel"
    sources.update(source_id, SourceDraft("search", search=order), BEN)
    assert sources.get(source_id).wish == "Artikel"
    sources.update(source_id, SourceDraft("search", search=order), BEN, wish="")
    assert sources.get(source_id).wish is None

    found = [FoundPage(f"{SITE}/{path}", "search:a") for path in ("1", "2", "3", "4", "ask/5")]
    with database.write() as session:
        sources.add_hits(session, source_id, found, 100)
        session.add(SelectionRule(source_id=source_id, node="e.example/ask/", take=None))
    assert {one.decision for one in pages(database, source_id).values()} == {"open"}
    ids = [one.id for one in pages(database, source_id).values()]
    sources.decide_pages(source_id, [ids[1]], False)
    with database.write() as session:
        assert unjudged_hits(session, source_id) == [ids[0], ids[2], ids[3]]
        decide_hits(session, source_id, ids[:2], {ids[1]: "Nein", ids[2]: "Nein"}, clock())
    now = list(pages(database, source_id).values())
    assert [(one.decision, one.decided_by, one.doubt) for one in now[:4]] == [
        ("selected", "user", None),
        ("rejected", "user", None),  # a user was faster
        ("open", None, "Nein"),
        ("open", None, None),
    ]
    assert now[0].moved_at == clock()
    assert now[2].moved_at is None  # it was not among those that others get
    with database.read() as session:
        assert unjudged_hits(session, source_id) == [ids[3]]
    card = sources.card(source_id)
    assert (card.doubtful, card.kept_back) == (1, 0)


@pytest.mark.parametrize("way", ["settings", "card"])
def test_another_wish_ends_the_doubts(
    sources: SourceService, database: Database, clock: Clock, way: str
) -> None:
    draft = SourceDraft("website", start_url=SITE)
    source_id = sources.create(draft, BEN, wish="Artikel")
    add(sources, source_id, "/a/1", "/a/2", "/b/1")
    sources.decide_node(source_id, "e.example/a/", "", True)

    def change(wish: str) -> None:
        clock.advance(hours=1)
        if way == "settings":
            sources.update(source_id, draft, BEN, wish=wish)
        else:
            apply(sources, source_id, wish=wish)

    with database.write() as session:
        ids = [one.id for one in session.scalars(select(Page).order_by(Page.id))]
        note_fit(session, source_id, {ids[0]: "Ein Termin"}, clock())
        decide_hits(session, source_id, [], {ids[2]: "Ein Termin"}, clock())
    change("Artikel")  # the same one
    now = pages(database, source_id)
    assert [one.doubt for one in now.values()] == ["Ein Termin", None, "Ein Termin"]
    change("Termine")
    now = pages(database, source_id)
    assert [one.doubt for one in now.values()] == [None] * 3
    # Only the first one is among the results again.
    assert [one.moved_at == clock() for one in now.values()] == [True, False, False]


def test_a_page_that_is_found_again_with_a_doubt(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/a/1", "/a/2")
    sources.decide_node(site, "e.example/a/", "link", True)
    apply(sources, site, [Choice("e.example/a/", "sitemap", False)])
    ids = [one.id for one in pages(database, site).values()]
    with database.write() as session:
        note_fit(session, site, dict.fromkeys(ids, "Ein Termin"), clock())
    kept_back_at = clock()
    clock.advance(hours=1)
    add(sources, site, "/a/1")
    one = pages(database, site)["a/1"]
    assert (one.decision, one.doubt, one.moved_at) == ("selected", "Ein Termin", kept_back_at)
    # A better origin brings it under another rule. It was not given out before either.
    add(sources, site, "/a/1", origin="sitemap")
    one = pages(database, site)["a/1"]
    assert (one.decision, one.doubt, one.moved_at) == ("rejected", None, kept_back_at)
    assert sources.card(site).doubtful == 1
    # And a user who adds the page by hand has decided about it.
    with database.write() as session:
        sources.add_found(session, site, [FoundPage(f"{SITE}/a/2", "hand")], decision="selected")
    two = pages(database, site)["a/2"]
    assert (two.decision, two.decided_by, two.doubt) == ("selected", "user", None)
    assert two.moved_at == clock()


def test_a_page_that_a_user_has_taken_on_a_card_is_never_doubted(
    sources: SourceService, site: int, database: Database, clock: Clock
) -> None:
    add(sources, site, "/a/1", "/a/2")
    ids = [one.id for one in pages(database, site).values()]
    apply(sources, site, [Choice("e.example/a/", "", True)], {ids[0]: True}, wish="Artikel")
    with database.write() as session:
        note_fit(session, site, dict.fromkeys(ids, "Ein Termin"), clock())
    assert [one.doubt for one in pages(database, site).values()] == [None, "Ein Termin"]

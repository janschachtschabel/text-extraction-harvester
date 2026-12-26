"""Sources, found pages and the selection."""

import random
import time
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from conftest import Clock, in_parallel
from harvester.db import Database
from harvester.llm.errors import ProfileNotFoundError
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.metadata.definition import parse_definition
from harvester.metadata.errors import ExtensionNotFoundError, SetNotFoundError
from harvester.metadata.service import MetadataService
from harvester.queue.models import Run, Task
from harvester.queue.store import QueueStore
from harvester.records.models import Record
from harvester.secrets import SecretBox
from harvester.sources import service as module
from harvester.sources.errors import (
    AdminNeededError,
    NodeNotFoundError,
    NothingToReadError,
    SourceBusyError,
    SourceChangedError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.models import Discovery, Page, SelectionRule, Source
from harvester.sources.service import (
    Added,
    FoundPage,
    PageFilter,
    SourceDraft,
    SourceLlm,
    SourceMetadata,
    SourceService,
    settings_mark,
)
from harvester.workers.client import Selector
from sourcing import add_users

SITE = "https://example.org"
ANNA, BEN = 1, 2
WEBSITE = SourceDraft("website", start_url=SITE)


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    add_users(database)
    return SourceService(database, clock)


@pytest.fixture
def site(sources: SourceService) -> int:
    return sources.create(WEBSITE, BEN)


def found(*paths: str, origin: str = "link", **values: Any) -> list[FoundPage]:
    return [FoundPage(SITE + path, origin, **values) for path in paths]


def add(
    sources: SourceService,
    database: Database,
    source_id: int,
    pages: Iterable[FoundPage],
    **values: Any,
) -> Added:
    with database.write() as session:
        return sources.add_found(session, source_id, pages, **values)


def stored(database: Database, source_id: int) -> dict[str, Page]:
    """The pages by the path of their address."""
    with database.read() as session:
        pages = session.scalars(select(Page).where(Page.source_id == source_id).order_by(Page.id))
        return {page.url.removeprefix(SITE): page for page in pages}


def decisions(database: Database, source_id: int) -> dict[str, tuple[str, str | None]]:
    pages = stored(database, source_id)
    return {path: (page.decision, page.decided_by) for path, page in pages.items()}


def change_page(database: Database, page_id: int, **values: Any) -> None:
    with database.write() as session:
        session.execute(update(Page).where(Page.id == page_id).values(**values))


# Sources


def test_a_new_website(sources: SourceService, clock: Clock) -> None:
    draft = SourceDraft(
        "website",
        start_url=" www.Example.org ",
        overview_urls=["example.org/a", "https://example.org/a"],
        languages=["de", "en"],
        contract_note="nobody asked",
    )
    view = sources.get(sources.create(draft, BEN))

    assert (view.name, view.start_url) == ("www.example.org", "https://www.example.org/")
    assert view.overview_urls == ["https://example.org/a"]
    assert (view.mode, view.format, view.languages) == ("auto", "markdown", ["de", "en"])
    assert (view.contract, view.contract_note) == (False, None)
    assert (view.created_by, view.created_at, view.updated_at) == (BEN, clock(), clock())


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"start_url": None}, "start_url_missing"),
        ({"start_url": "Startseite"}, "start_url_invalid"),
        ({"overview_urls": ["x"]}, "overview_urls_invalid"),
        ({"overview_urls": [f"a.example/{n}" for n in range(51)]}, "overview_urls_invalid"),
        ({"kind": "list"}, "name_missing"),
        ({"name": "a\nb"}, "name_invalid"),
        ({"name": "a" * 201}, "name_invalid"),
        ({"max_pages": 0}, "max_pages_range"),
        ({"max_pages": 200_001}, "max_pages_range"),
        ({"depth": 11}, "depth_range"),
        ({"pages_per_minute": 0}, "pages_per_minute_range"),
        ({"pages_at_once": 0}, "pages_at_once_range"),
        ({"languages": ["Deutsch"]}, "languages_invalid"),
        ({"mode": "magic"}, "mode_invalid"),
        ({"format": "html"}, "format_invalid"),
        ({"contract": True, "contract_note": " "}, "contract_note_missing"),
    ],
)
def test_values_that_are_refused(
    sources: SourceService, site: int, changes: dict[str, Any], problem: str
) -> None:
    draft = replace(WEBSITE, **changes)
    for call in (lambda: sources.create(draft, ANNA), lambda: sources.update(site, draft, ANNA)):
        with pytest.raises(SourceInputError) as caught:
            call()
        assert caught.value.problem == problem


def test_only_an_admin_steers_contract_mode(sources: SourceService, site: int) -> None:
    contract = replace(WEBSITE, contract=True, contract_note="Mail of 1 December")
    with pytest.raises(AdminNeededError):
        sources.create(contract, BEN)
    with pytest.raises(AdminNeededError):
        sources.update(site, contract, BEN)
    sources.update(site, contract, ANNA)
    assert sources.get(site).contract_note == "Mail of 1 December"
    with pytest.raises(AdminNeededError):
        sources.update(site, WEBSITE, BEN)
    sources.update(site, WEBSITE, ANNA)
    assert sources.get(site).contract is False


def test_update(sources: SourceService, database: Database, site: int, clock: Clock) -> None:
    add(sources, database, site, found("/a"))
    clock.advance(minutes=1)
    sources.update(site, replace(WEBSITE, name="Beispiel", depth=2), BEN)

    view = sources.get(site)
    assert (view.name, view.depth) == ("Beispiel", 2)
    assert view.updated_at - view.created_at == timedelta(minutes=1)
    assert len(stored(database, site)) == 1
    with pytest.raises(ValueError, match="kind"):
        sources.update(site, SourceDraft("list", "Liste"), BEN)


def test_a_source_that_is_not_there(sources: SourceService, database: Database) -> None:
    for call in (
        lambda: sources.get(9),
        lambda: sources.card(9),
        lambda: sources.update(9, WEBSITE, ANNA),
        lambda: sources.remove(9, BEN),
        lambda: sources.start_run(9, ANNA, only_unread=False),
        lambda: sources.decide_node(9, "example.org/", "", True),
        lambda: sources.decide_pages(9, [1], True),
        lambda: sources.replace_list(9, found("/a"), BEN),
        lambda: add(sources, database, 9, found("/a")),
    ):
        with pytest.raises(SourceNotFoundError):
            call()


def test_the_cards(sources: SourceService, database: Database, site: int, clock: Clock) -> None:
    paper = sources.create(SourceDraft("list", "a list"), BEN)
    sources.replace_list(paper, found(*(f"/{n}" for n in range(6))), BEN)
    sources.replace_list(paper, found(*(f"/{n}" for n in range(1, 6))), BEN)
    pages = stored(database, paper)
    for path, state in (("/1", "success"), ("/2", "partial"), ("/3", "failed")):
        change_page(database, pages[path].id, read_state=state)
    sources.decide_pages(paper, [pages["/4"].id], False)
    add(sources, database, site, found("/x"))

    first, second = sources.list_sources()
    assert (first.source.name, second.source.name) == ("a list", "example.org")
    assert (first.found, first.selected, first.news, first.read, first.failed) == (5, 4, 0, 2, 1)
    assert first.unread == 2  # "/3" and "/5"
    assert (second.found, second.news, second.last_run, second.running) == (1, 0, None, False)

    run_id = sources.start_run(paper, BEN, only_unread=True)
    card = sources.card(paper)
    assert card.running
    assert card.last_run is not None
    assert (card.last_run.id, card.last_run.state) == (run_id, "active")
    QueueStore(database, clock).cancel(run_id)
    assert not sources.card(paper).running
    with database.write() as session:
        session.add(Discovery(source_id=site, state="waiting", created_at=clock()))
    assert [card.running for card in sources.list_sources()] == [False, True]


def add_record(database: Database, clock: Clock, source_id: int, page_id: int) -> None:
    now = clock()
    with database.write() as session:
        record = Record(
            page_id=page_id,
            source_id=source_id,
            status="new",
            state="success",
            word_count=1,
            format="text",
            content_hash="",
            first_read_at=now,
            last_changed_at=now,
            last_checked_at=now,
        )
        session.add(record)


def test_a_removal_that_breaks_off_goes_on(
    sources: SourceService, database: Database, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_REMOVE_CHUNK", 2)
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    sources.replace_list(paper, found(*(f"/{n}" for n in range(9))), BEN)
    run_id = sources.start_run(paper, BEN, only_unread=False)
    with database.write() as session:
        session.execute(update(Run).values(state="finished"))
        session.execute(update(Task).values(state="failed"))
    delete_pages, calls = sources._delete_pages, []

    def fail_later(some: Any) -> int:
        calls.append(1)
        if len(calls) == 3:
            raise OSError("disk full")
        return delete_pages(some)

    monkeypatch.setattr(sources, "_delete_pages", fail_later)
    with pytest.raises(OSError, match="disk full"):
        sources.remove(paper, BEN)

    # As after a restart: another service, which has nothing in memory.
    again = SourceService(database, clock)
    assert again.get(paper).removing_at == clock()
    assert len(stored(database, paper)) == 5
    for call in (
        lambda: again.start_run(paper, BEN, only_unread=False),
        lambda: again.replace_list(paper, found("/x"), BEN),
        lambda: add(again, database, paper, found("/x")),
        lambda: QueueStore(database, clock).retry_failed(run_id),
    ):
        with pytest.raises(SourceBusyError):
            call()
    assert len(stored(database, paper)) == 5
    again.remove(paper, BEN)
    with pytest.raises(SourceNotFoundError):
        again.get(paper)
    # Its id is not used again, nor are those of its pages.
    new = again.create(SourceDraft("list", "Liste"), BEN)
    again.replace_list(new, found("/a"), BEN)
    assert new > paper
    assert stored(database, new)["/a"].id > 9


@pytest.mark.parametrize("first", ["remove", "upload"])
def test_nothing_begins_while_a_source_changes(
    sources: SourceService,
    database: Database,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    """All that others may try between two transactions of a change is refused, without a trace."""
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    sources.replace_list(paper, found("/a", "/b", "/c"), BEN)
    run_id = sources.start_run(paper, BEN, only_unread=False)
    with database.write() as session:
        session.execute(update(Run).values(state="finished"))
        session.execute(update(Task).values(state="failed"))
    delete_pages = sources._delete_pages  # both come by here
    refused: list[object] = []

    def meddle(some: Any) -> int:
        for call in (
            lambda: sources.remove(paper, BEN),
            lambda: sources.replace_list(paper, found("/x"), BEN),
            lambda: sources.update(paper, SourceDraft("list", "Andere", max_pages=1), BEN),
            lambda: sources.start_run(paper, BEN, only_unread=False),
            lambda: sources._queue.retry_failed(run_id),
            lambda: add(sources, database, paper, found("/x")),
        ):
            with pytest.raises(SourceBusyError) as caught:
                call()
            refused.append(caught.value)
        return delete_pages(some)

    monkeypatch.setattr(sources, "_delete_pages", meddle)
    if first == "remove":
        sources.remove(paper, BEN)
        with pytest.raises(SourceNotFoundError):
            sources.get(paper)
    else:
        monkeypatch.setattr(module, "MAX_PAGES", 2)  # so that old pages have to go
        assert sources.replace_list(paper, found("/d"), BEN) == Added(added=1)
        live = [one for one, page in stored(database, paper).items() if page.gone_at is None]
        assert live == ["/d"]
        assert sources.replace_list(paper, found("/e"), BEN) == Added(added=1)  # it is free again
    assert len(refused) >= 5


def test_two_at_the_same_moment(
    sources: SourceService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two uploads, or two runs, one is done and the other refused, or one after the other."""
    monkeypatch.setattr(module, "_CHUNK", 5)
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    lists = {name: found(*(f"/{name}{n}" for n in range(60))) for name in "ab"}
    results = in_parallel(
        [lambda name=name: sources.replace_list(paper, lists[name], BEN) for name in lists]  # type: ignore[misc]
    )
    done = [one for one in results if isinstance(one, Added)]
    assert done
    assert all(isinstance(one, Added | SourceBusyError) for one in results)
    live = [path for path, page in stored(database, paper).items() if page.gone_at is None]
    assert len(live) == 60
    assert len({path[:2] for path in live}) == 1

    runs = in_parallel([lambda: sources.start_run(paper, BEN, only_unread=False)] * 3)
    assert sum(isinstance(one, int) for one in runs) == 1
    assert sum(isinstance(one, SourceBusyError) for one in runs) == 2


def test_a_paused_run_keeps_the_source(sources: SourceService, database: Database) -> None:
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    sources.replace_list(paper, found("/a"), BEN)
    run_id = sources.start_run(paper, BEN, only_unread=False)
    sources._queue.pause(run_id)
    with pytest.raises(SourceBusyError):
        sources.replace_list(paper, found("/b"), BEN)
    with pytest.raises(SourceBusyError):
        sources.remove(paper, BEN)
    assert list(stored(database, paper)) == ["/a"]
    assert sources.get(paper).removing_at is None


def test_only_admins_change_a_source_with_an_agreement(
    sources: SourceService, database: Database
) -> None:
    """With contract mode on, a list decides which websites are read against their wishes."""
    draft = SourceDraft("list", "Liste", contract=True, contract_note="Frau Muster")
    paper = sources.create(draft, ANNA)
    sources.replace_list(paper, found("/a"), ANNA)

    with pytest.raises(AdminNeededError):
        sources.replace_list(paper, found("/b"), BEN)
    with pytest.raises(AdminNeededError):
        sources.remove(paper, BEN)
    assert list(stored(database, paper)) == ["/a"]
    assert sources.get(paper).removing_at is None

    assert sources.start_run(paper, BEN, only_unread=False)  # he may read it, though


def test_remove(
    sources: SourceService,
    database: Database,
    site: int,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "_REMOVE_CHUNK", 2)
    other = sources.create(WEBSITE, BEN)
    for source_id in (site, other):
        add(sources, database, source_id, found(*(f"/{n}" for n in range(5))))
        sources.decide_node(source_id, "example.org/", "", True)
    run_id = sources.start_run(site, BEN, only_unread=False)
    with database.write() as session:
        discovery = Discovery(source_id=site, state="running", created_at=clock())
        session.add(discovery)
    add_record(database, clock, site, 1)

    with pytest.raises(SourceBusyError):
        sources.remove(site, BEN)
    QueueStore(database, clock).cancel(run_id)
    with pytest.raises(SourceBusyError):
        sources.remove(site, BEN)
    with database.write() as session:
        session.execute(update(Discovery).values(state="finished"))
    sources.remove(site, BEN)

    with database.read() as session:
        assert session.scalars(select(Source.id)).all() == [other]
        assert set(session.scalars(select(Page.source_id))) == {other}
        assert set(session.scalars(select(SelectionRule.source_id))) == {other}
        assert session.scalars(select(Record)).all() == []
        assert session.scalars(select(Discovery)).all() == []
        # What the run did stays in the queue.
        assert session.scalars(select(Run.source_id)).all() == [None]
        assert session.scalars(select(Task.page_id)).all() == [None] * 5


# Found pages


def test_found_pages(sources: SourceService, database: Database, site: int, clock: Clock) -> None:
    pages = [
        FoundPage(f"{SITE}/a", "link", title="Kurz"),
        FoundPage("http://www.example.org/a/?utm_source=x", "sitemap:a.xml", "Lang", "content"),
        FoundPage("nonsense", "link"),
        FoundPage(f"{SITE}/b", "feed", title=" \n", lastmod="2026-12-01", extra={"Fach": "Mathe"}),
    ]
    assert add(sources, database, site, pages) == Added(added=2, known=1, invalid=1)
    first = clock()
    clock.advance(minutes=1)
    again = [
        FoundPage("http://example.org/a", "feed", title="\ud83d Neu"),
        FoundPage(f"{SITE}/b", "wordpress:post"),
    ]
    assert add(sources, database, site, again) == Added(known=2)

    a, b = stored(database, site).values()
    assert (a.url, a.origin, a.title) == (f"{SITE}/a", "sitemap:a.xml", "? Neu")
    assert (a.type_guess, a.first_seen_at, a.last_seen_at) == ("content", first, clock())
    assert (b.origin, b.title, b.lastmod, b.extra) == (
        "wordpress:post",  # a list of the website says more than its feed
        None,
        "2026-12-01",
        {"Fach": "Mathe"},
    )
    assert (a.decision, a.decided_by) == ("open", None)


def test_a_link_gives_way_and_the_rules_are_asked_again(
    sources: SourceService, database: Database, site: int
) -> None:
    add(sources, database, site, found("/a", "/b", "/c"))
    add(sources, database, site, found("/d", origin="feed"))
    sources.decide_node(site, "example.org/", "feed", True)
    sources.decide_pages(site, [stored(database, site)["/b"].id], False)

    add(sources, database, site, found("/a", "/b", origin="feed"))
    assert decisions(database, site) == {
        "/a": ("selected", "rule"),
        "/b": ("rejected", "user"),
        "/c": ("open", None),
        "/d": ("selected", "rule"),
    }


def test_a_page_added_by_hand(sources: SourceService, database: Database, site: int) -> None:
    add(sources, database, site, found("/a"))
    sources.decide_node(site, "example.org/", "", False)
    added = add(sources, database, site, found("/a", "/b", origin="hand"), decision="selected")
    assert added == Added(added=1, known=1)
    assert set(decisions(database, site).values()) == {("selected", "user")}


def test_the_limit_of_a_source(
    sources: SourceService, database: Database, site: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "MAX_PAGES", 3)
    assert add(sources, database, site, found("/1", "/2")) == Added(added=2)
    result = add(sources, database, site, found("/2", "/3", "/4", "/5"))
    assert result == Added(added=1, known=1, over_limit=2)
    assert add(sources, database, site, found("/9", "/1")) == Added(known=1, over_limit=1)


def test_a_list_that_is_replaced_often(
    sources: SourceService,
    database: Database,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    monkeypatch.setattr(module, "MAX_PAGES", 20)
    monkeypatch.setattr(module, "_CHUNK", 3)

    def upload(name: str, count: int) -> Added:
        clock.advance(minutes=1)
        return sources.replace_list(paper, found(*(f"/{name}{n}" for n in range(count))), BEN)

    def live() -> set[str]:
        return {path for path, page in stored(database, paper).items() if page.gone_at is None}

    assert upload("a", 10) == Added(added=10)
    add_record(database, clock, paper, stored(database, paper)["/a9"].id)
    for name in "bcde":
        assert upload(name, 10) == Added(added=10)
        assert live() == {f"/{name}{n}" for n in range(10)}
    # The oldest without a record have made room.
    kept = stored(database, paper).keys() - live()
    assert kept == {"/a9", *(f"/d{n}" for n in range(1, 10))}

    assert upload("f", 25) == Added(added=20, over_limit=5)
    assert live() == {f"/f{n}" for n in range(20)}
    # Pages that are gone take no room from others, but those that come back do.
    sources.replace_list(paper, found(*(f"/f{n}" for n in range(19))), BEN)
    again = add(sources, database, paper, found("/a9", "/x"), decision="selected")
    assert again == Added(known=1, over_limit=1)


def test_an_upload_that_breaks_off(
    sources: SourceService, database: Database, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_CHUNK", 2)
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    sources.replace_list(paper, found("/a", "/b"), BEN)
    store, calls = sources._store, []

    def fail_later(*args: Any, **values: Any) -> Added:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return store(*args, **values)

    new = found("/b", "/c", "/d", "/e")
    monkeypatch.setattr(sources, "_store", fail_later)
    with pytest.raises(OSError, match="disk full"):
        sources.replace_list(paper, new, BEN)
    # Old and new ones together: nothing is lost.
    assert [path for path, page in stored(database, paper).items() if page.gone_at is None] == [
        *("/a", "/b", "/c")
    ]
    assert sources.replace_list(paper, new, BEN) == Added(added=2, known=2)
    gone = [path for path, page in stored(database, paper).items() if page.gone_at is not None]
    assert gone == ["/a"]


def test_who_has_made_a_page_go_decides_what_brings_it_back(
    sources: SourceService, database: Database, clock: Clock
) -> None:
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    sources.replace_list(paper, found("/a", "/b", "/c"), BEN)
    pages = stored(database, paper)
    change_page(database, pages["/a"].id, gone_at=clock(), gone_by="answer")
    change_page(database, pages["/b"].id, gone_at=clock(), gone_by="missing", missed=2)

    add(sources, database, paper, found("/a", "/b"))
    pages = stored(database, paper)
    assert pages["/a"].gone_by == "answer"  # websites name pages for long that are gone
    assert (pages["/b"].gone_at, pages["/b"].gone_by, pages["/b"].missed) == (None, None, 0)

    # A new list is the word of a user, on both sides.
    sources.replace_list(paper, found("/a"), BEN)
    pages = stored(database, paper)
    assert (pages["/a"].gone_at, pages["/a"].gone_by) == (None, None)
    assert {pages["/b"].gone_by, pages["/c"].gone_by} == {"list"}


def test_the_text_of_a_link_replaces_no_good_title(
    sources: SourceService, database: Database, site: int
) -> None:
    def title() -> str | None:
        return stored(database, site)["/a"].title

    add(sources, database, site, found("/a", title="hier"))
    add(sources, database, site, found("/a", title="Seine Seite"))
    assert title() == "Seine Seite"  # the page's own title comes as that of a link, too
    add(sources, database, site, found("/a", origin="sitemap:a.xml", title="Guter Titel"))
    add(sources, database, site, found("/a", title="hier"))
    assert title() == "Guter Titel"
    add(sources, database, site, found("/a", origin="feed", title="Neuer Titel"))
    assert title() == "Neuer Titel"
    # The same within one call.
    both = [*found("/b", title="hier"), *found("/b", origin="feed", title="Alt")]
    add(sources, database, site, [*both, *found("/b", origin="feed", title="Neu"), both[0]])
    assert stored(database, site)["/b"].title == "Neu"
    add(sources, database, site, found("/c", origin="feed"))
    add(sources, database, site, found("/c", title="Text"))
    assert stored(database, site)["/c"].title == "Text"


def test_a_list(
    sources: SourceService, database: Database, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_CHUNK", 2)
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    first = [*found("/a", "/b/", "/b/c", origin="file"), FoundPage("b.example", "file")]
    assert sources.replace_list(paper, [*first, *first[:1]], BEN) == Added(added=4, known=1)
    assert set(decisions(database, paper).values()) == {("selected", "rule")}
    with database.read() as session:
        rules = session.scalars(select(SelectionRule).order_by(SelectionRule.node)).all()
    assert [(rule.node, rule.take) for rule in rules] == [
        ("b.example/", True),
        ("example.org/", True),
    ]

    sources.decide_node(paper, "example.org/b/", "", False)
    sources.decide_node(paper, "b.example/", "", False)
    sources.decide_pages(paper, [stored(database, paper)["/a"].id], False)
    clock.advance(minutes=1)
    second = [
        FoundPage("http://example.org/b/", "file"),
        *(FoundPage(f"{host}.example/x", "file") for host in ("b", "c")),
        *found("/b/d", origin="file"),
    ]
    assert sources.replace_list(paper, second, BEN) == Added(added=3, known=1)
    pages = stored(database, paper)
    gone = {path for path, page in pages.items() if page.gone_at is not None}
    assert gone == {"/a", "/b/c", "https://b.example/"}
    assert decisions(database, paper) == {
        "/a": ("rejected", "user"),
        "http://example.org/b/": ("selected", "rule"),  # as the list has it now, and beside /b/c
        "/b/c": ("rejected", "rule"),
        "https://b.example/": ("rejected", "rule"),
        "https://b.example/x": ("rejected", "rule"),
        "https://c.example/x": ("selected", "rule"),  # a host that is new
        "/b/d": ("rejected", "rule"),
    }
    sources.replace_list(paper, first, BEN)
    pages = stored(database, paper)
    assert pages["/a"].gone_at is None
    assert (pages["/a"].decision, pages["/a"].decided_by) == ("rejected", "user")
    assert pages["https://c.example/x"].gone_at == clock()

    assert sources.replace_list(paper, [FoundPage("?", "file")], BEN) == Added(invalid=1)
    assert stored(database, paper)["/a"].gone_at is None


def test_a_website_is_not_replaced(sources: SourceService, site: int) -> None:
    with pytest.raises(ValueError, match="list"):
        sources.replace_list(site, found("/a"), BEN)


# The selection


def test_a_second_discovery(sources: SourceService, database: Database, site: int) -> None:
    """The user ticks a node, unticks one below, unticks a page, and the site has grown."""
    add(sources, database, site, found("/a/1", "/a/2", "/a/b/1", "/c/1"))
    sources.decide_node(site, "example.org/a/", "", True)
    sources.decide_node(site, "example.org/a/b/", "", False)
    sources.decide_pages(site, [stored(database, site)["/a/2"].id], False)

    add(sources, database, site, found("/a/1", "/a/2", "/a/b/1", "/c/1"))
    add(sources, database, site, found("/a/3", "/a/x/1", "/a/b/2", "/a/b/c/1", "/c/2"))
    assert decisions(database, site) == {
        "/a/1": ("selected", "rule"),
        "/a/2": ("rejected", "user"),
        "/a/b/1": ("rejected", "rule"),
        "/c/1": ("open", None),
        "/a/3": ("selected", "rule"),
        "/a/x/1": ("selected", "rule"),
        "/a/b/2": ("rejected", "rule"),
        "/a/b/c/1": ("rejected", "rule"),
        "/c/2": ("open", None),
    }


def test_a_tick_replaces_what_was_decided_below(
    sources: SourceService, database: Database, site: int
) -> None:
    add(sources, database, site, found("/a/1", "/a/b/1", "/ab/1"))
    add(sources, database, site, found("/a/2", origin="feed"))
    pages = stored(database, site)
    sources.decide_node(site, "example.org/a/b/", "", False)
    sources.decide_node(site, "example.org/a/", "feed", False)
    sources.decide_node(site, "example.org/ab/", "", False)
    sources.decide_pages(site, [pages["/a/1"].id], False)

    sources.decide_node(site, "example.org/a/", "", True)
    assert decisions(database, site) == {
        "/a/1": ("selected", "rule"),
        "/a/b/1": ("selected", "rule"),
        "/ab/1": ("rejected", "rule"),
        "/a/2": ("selected", "rule"),
    }
    with database.read() as session:
        rules = session.execute(select(SelectionRule.node, SelectionRule.origin)).all()
    assert sorted(rules) == [("example.org/a/", ""), ("example.org/ab/", "")]


def test_a_tick_on_an_origin(sources: SourceService, database: Database, site: int) -> None:
    add(sources, database, site, found("/1", "/2", "/a/1"))
    add(sources, database, site, found("/3", "/a/2", origin="feed"))
    sources.decide_node(site, "example.org/", "", False)
    sources.decide_node(site, "example.org/", "feed", True)
    assert {path for path, (one, _) in decisions(database, site).items() if one == "selected"} == {
        "/3"
    }


@pytest.mark.parametrize("node", ["", "/", "example.org", "example.org/x", "example.org/x/", "e/"])
def test_a_tick_where_nothing_is(
    sources: SourceService, database: Database, site: int, node: str
) -> None:
    add(sources, database, site, found("/a/1"))
    with pytest.raises(NodeNotFoundError):
        sources.decide_node(site, node, "", True)
    with pytest.raises(NodeNotFoundError):
        sources.decide_node(site, "example.org/a/", "feed", True)


def test_decisions_agree_with_a_slow_reference(
    sources: SourceService, database: Database, site: int
) -> None:
    dice = random.Random(3)  # noqa: S311 - no secret
    pages: dict[str, tuple[str, str]] = {}  # path: node and origin
    rules: dict[tuple[str, str], bool] = {}
    by_hand: dict[str, bool] = {}
    origins = ("link", "feed", "sitemap:a.xml")

    def about(rule: tuple[str, str], page: tuple[str, str]) -> bool:
        node, origin = rule
        return page == rule if origin else page[0].startswith(node)

    def expected(path: str) -> tuple[str, str | None]:
        if path in by_hand:
            return ("selected" if by_hand[path] else "rejected"), "user"
        fitting = [rule for rule in rules if about(rule, pages[path])]
        if not fitting:
            return "open", None
        best = max(fitting, key=lambda rule: (len(rule[0]), rule[1] != ""))
        return ("selected" if rules[best] else "rejected"), "rule"

    for _ in range(200):
        action = dice.choice(("add", "add", "tick", "tick", "hand")) if pages else "add"
        take = dice.random() < 0.5
        if action == "add":
            folders = "".join(f"{dice.choice('ab')}/" for _ in range(dice.randrange(4)))
            origin = dice.choice(origins)
            paths = {f"/{folders}{dice.randrange(6)}" for _ in range(3)}
            for path in paths:
                before = pages.get(path, ("", "link"))[1]
                worth = {"link": 0, "feed": 1, "sitemap:a.xml": 2}
                kept = origin if worth[origin] > worth[before] else before
                pages[path] = (f"example.org/{folders}", kept)
            add(sources, database, site, found(*paths, origin=origin))
        elif action == "tick":
            node, origin = pages[dice.choice(list(pages))]
            rule = (node, dice.choice(("", "", origin)))
            for other in [
                one for one in rules if one == rule or (not rule[1] and about(rule, one))
            ]:
                del rules[other]
            for path in [one for one in by_hand if about(rule, pages[one])]:
                del by_hand[path]
            rules[rule] = take
            sources.decide_node(site, *rule, take)
        else:
            path = dice.choice(list(pages))
            by_hand[path] = take
            sources.decide_pages(site, [stored(database, site)[path].id], take)
        assert decisions(database, site) == {path: expected(path) for path in pages}
    assert len({one for one, _ in decisions(database, site).values()}) > 1


# Lists of pages


def paths(items: Sequence[Any]) -> list[str]:
    return [item.url.removeprefix(SITE) for item in items]


def test_the_filter(sources: SourceService, database: Database, site: int, clock: Clock) -> None:
    add(sources, database, site, found("/a/1", "/a/b/1", "/ab/1", title="Ein Titel"))
    add(sources, database, site, found("/a/100%25_x", origin="feed"))
    pages = stored(database, site)
    sources.decide_pages(site, [pages["/a/1"].id], True)
    change_page(database, pages["/ab/1"].id, read_state="failed", gone_at=clock())

    def listed(**values: Any) -> list[str]:
        return sorted(paths(sources.pages(site, PageFilter(**values)).items))

    assert listed() == ["/a/1", "/a/100%25_x", "/a/b/1"]
    assert listed(node="example.org/a/", below=False) == ["/a/1", "/a/100%25_x"]
    assert listed(node="example.org/a/") == ["/a/1", "/a/100%25_x", "/a/b/1"]
    assert listed(origin="feed") == ["/a/100%25_x"]
    assert listed(decision="selected") == ["/a/1"]
    assert listed(decision="open", read_state="unread") == ["/a/100%25_x", "/a/b/1"]
    assert listed(gone=True) == ["/ab/1"]
    assert listed(gone=None, read_state="failed") == ["/ab/1"]
    assert listed(text="TITEL") == ["/a/1", "/a/b/1"]
    assert listed(text="0%25_") == ["/a/100%25_x"]
    assert listed(text="1_") == []  # not a wildcard
    add(sources, database, site, found("/u", title="Übung: ÄPFEL auf der Straße"))
    for text in ("übung: äpfel", "ÜBUNG", "strasse", "STRASSE", "Straße"):
        assert listed(text=text) == ["/u"], text
    change_page(database, stored(database, site)["/u"].id, gone_at=clock(), title="U")
    assert len(listed(node="")) == 3  # the row "and n more" of the hosts

    sources.decide_filtered(site, PageFilter(text="titel", gone=None), False)
    assert decisions(database, site) == {
        "/a/1": ("rejected", "user"),
        "/a/b/1": ("rejected", "user"),
        "/ab/1": ("rejected", "user"),
        "/a/100%25_x": ("open", None),
        "/u": ("open", None),
    }


def test_a_decision_about_very_many_pages(
    sources: SourceService, database: Database, site: int
) -> None:
    add(sources, database, site, found("/a", "/b"))
    sources.decide_pages(site, range(2, 300_000), True)
    assert decisions(database, site) == {"/a": ("open", None), "/b": ("selected", "user")}


def test_pages_come_in_portions(sources: SourceService, database: Database, site: int) -> None:
    add(sources, database, site, found(*(f"/{n:03}" for n in range(120)), "/a/1"))
    first = sources.pages(site, PageFilter())
    assert (len(first.items), first.total, first.page, first.pages) == (50, 121, 1, 3)
    last = sources.pages(site, PageFilter(), 99)
    assert (len(last.items), last.page) == (21, 3)
    assert paths(last.items)[-1] == "/a/1"
    empty = sources.pages(site, PageFilter(origin="feed"), 0)
    assert (empty.items, empty.total, empty.page, empty.pages) == ([], 0, 1, 1)


# Runs


def test_start_run(sources: SourceService, database: Database, clock: Clock) -> None:
    draft = SourceDraft(
        *("list", "Liste"),
        mode="browser",
        format="text",
        languages=["de"],
        contract=True,
        contract_note="Mail",
        pages_per_minute=30,
        pages_at_once=2,
    )
    paper = sources.create(draft, ANNA)
    with pytest.raises(NothingToReadError):
        sources.start_run(paper, BEN, only_unread=False)
    sources.replace_list(paper, found("/gone", "/a", "/b", "/c", "/d"), ANNA)
    sources.replace_list(paper, found("/a", "/b", "/c", "/d"), ANNA)
    ids = {path: page.id for path, page in stored(database, paper).items()}
    sources.decide_pages(paper, [ids["/d"]], False)
    change_page(database, ids["/a"], read_state="success")
    change_page(database, ids["/b"], read_state="failed")

    queue = QueueStore(database, clock)
    everything = sources.start_run(paper, BEN, only_unread=False)
    with pytest.raises(SourceBusyError):
        sources.start_run(paper, BEN, only_unread=True)
    (view,) = queue.runs(run_id=everything)
    assert (view.title, view.source_id, view.created_by) == ("Liste", paper, BEN)
    assert (view.contract, view.pages_per_minute, view.pages_at_once) == (True, 30, 2)
    queue.cancel(everything)
    rest = sources.start_run(paper, BEN, only_unread=True)
    with database.read() as session:
        query = select(Task.run_id, Task.page_id).order_by(Task.id)
        tasks = session.execute(query).all()
        options = session.get_one(Run, rest).options
    assert tasks == [
        *((everything, ids[path]) for path in ("/a", "/b", "/c")),
        *((rest, ids[path]) for path in ("/b", "/c")),
    ]
    assert (options["mode"], options["format"], options["languages"]) == ("browser", "text", ["de"])
    assert options["contract"] is True
    assert [run.id for run in queue.runs(source_id=paper)] == [rest, everything]
    assert queue.runs(source_id=paper + 1) == []

    queue.cancel(rest)
    change_page(database, ids["/b"], read_state="partial")
    change_page(database, ids["/c"], read_state="success")
    with pytest.raises(NothingToReadError):
        sources.start_run(paper, BEN, only_unread=True)


# Size


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize("shape", ["flat", "deep"])
def test_a_large_source(sources: SourceService, shape: str) -> None:
    def path(n: int) -> str:
        return f"/{n}" if shape == "flat" else f"/{n % 40}/{n % 12:02}/{n % 27:02}/{n}/x"

    pages = [
        FoundPage(SITE + path(n), "link" if n % 3 else "feed", f"Titel {n}" if n % 2 else None)
        for n in range(50_000)
    ]
    times: dict[str, float] = {}

    def timed(name: str, call: Any) -> Any:
        began = time.process_time()
        result = call()
        times[name] = round(time.process_time() - began, 3)
        return result

    paper = sources.create(SourceDraft("list", "Groß"), BEN)
    timed("add", lambda: sources.replace_list(paper, pages, BEN))
    timed("again", lambda: sources.replace_list(paper, pages, BEN))
    (root,) = timed("roots", lambda: sources.tree(paper))
    assert root.total == 50_000
    rows = timed("tree", lambda: sources.tree(paper, root.key))
    assert len(rows) == (2 if shape == "flat" else 40)
    timed("list", lambda: sources.pages(paper, PageFilter()))
    timed("last page", lambda: sources.pages(paper, PageFilter(), 1000))
    timed("search", lambda: sources.pages(paper, PageFilter(text="titel 77")))
    timed("node", lambda: sources.pages(paper, PageFilter(node=root.key, decision="selected")))
    timed("untick", lambda: sources.decide_node(paper, root.key, "", False))
    timed("tick", lambda: sources.decide_node(paper, root.key, "", True))
    timed("cards", sources.list_sources)
    timed("run", lambda: sources.start_run(paper, BEN, only_unread=False))
    print(times)
    for name in ("roots", "tree", "list", "last page", "search", "node", "cards"):
        assert times[name] < 0.5, name
    assert max(times["untick"], times["tick"]) < 2


@pytest.mark.parametrize(
    ("known", "other", "better"),
    [
        ("link", "feed", "feed"),
        ("feed", "link", "feed"),
        ("feed", "wordpress:posts", "wordpress:posts"),
        ("overview", "sitemap:a.xml", "sitemap:a.xml"),
        ("wordpress:posts", "feed", "wordpress:posts"),
        ("sitemap:a.xml", "wordpress:posts", "sitemap:a.xml"),  # the first of two lists
    ],
)
def test_which_origin_says_more(
    sources: SourceService, database: Database, site: int, known: str, other: str, better: str
) -> None:
    pages = [FoundPage(f"{SITE}/a", one) for one in (known, other)]
    assert module.better_origin(known, other) == better
    add(sources, database, site, pages)  # both at once
    assert stored(database, site)["/a"].origin == better
    for page in pages:
        add(sources, database, site, [FoundPage(f"{SITE}/b", page.origin)])
    assert stored(database, site)["/b"].origin == better


@pytest.mark.parametrize(
    ("start_url", "name"),
    [
        ("example.org", "example.org"),
        ("example.org/sitemap.xml", "example.org/sitemap.xml"),
        ("example.org/schule/", "example.org/schule"),
    ],
)
def test_sources_of_one_website_have_their_own_names(
    sources: SourceService, start_url: str, name: str
) -> None:
    source_id = sources.create(SourceDraft("website", start_url=start_url), BEN)
    assert sources.get(source_id).name == name


def test_a_page_has_the_title_that_was_read(
    sources: SourceService, database: Database, site: int, clock: Clock
) -> None:
    add(sources, database, site, [FoundPage(f"{SITE}/a", "link", "mehr")])
    add_record(database, clock, site, stored(database, site)["/a"].id)
    (page,) = sources.pages(site, PageFilter()).items
    assert page.title == "mehr"  # the page itself has none
    with database.write() as session:
        session.execute(update(Record).values(title="Brüche kürzen"))
    for text in ("", "kürzen"):
        (page,) = sources.pages(site, PageFilter(text=text)).items
        assert page.title == "Brüche kürzen"
    assert sources.pages(site, PageFilter(text="mehr")).items == []


# Metadata


def test_a_source_says_which_metadata_it_gets(
    sources: SourceService, database: Database, clock: Clock, site: int
) -> None:
    extension = {"key": "e", "label": {"de": "E"}, "by_llm": False}
    definition = parse_definition({"extensions": [extension]})
    set_id = MetadataService(database, clock).create(definition, "S", "", BEN)
    view = sources.get(site)
    assert (view.metadata_set_id, view.extension) == (None, None)
    assert not (view.fixed_values)
    assert not (view.selectors)
    assert not (view.import_map)

    metadata = SourceMetadata(
        set_id, "e", {"a": ["x"]}, {"b": Selector(css="h1", attr="id")}, {"Spalte": "c"}
    )
    sources.change_metadata(site, metadata, BEN)
    view = sources.get(site)
    assert (view.metadata_set_id, view.extension) == (set_id, "e")
    assert view.fixed_values == {"a": ["x"]}
    assert view.selectors == {"b": {"css": "h1", "attr": "id", "all": False}}
    assert view.import_map == {"Spalte": "c"}

    with pytest.raises(SetNotFoundError):
        sources.change_metadata(site, SourceMetadata(99), BEN)
    for wrong in (SourceMetadata(set_id, "f"), SourceMetadata(None, "e")):
        with pytest.raises(ExtensionNotFoundError):
            sources.change_metadata(site, wrong, BEN)
    assert sources.get(site) == view


def test_two_who_change_the_metadata_of_a_source(
    sources: SourceService, database: Database, clock: Clock, site: int
) -> None:
    metadata = MetadataService(database, clock)
    field = {"key": "a", "label": {"de": "A"}, "type": "text"}
    set_id = metadata.create(parse_definition({"fields": [field]}), "S", "", BEN)
    seen = sources.metadata_mark(site)
    first = SourceMetadata(set_id, None, {"a": "x"}, {}, {"C": "a", "D": "a"})
    sources.change_metadata(site, first, ANNA, seen=seen)
    view = sources.get(site)
    for other in (
        SourceMetadata(),
        replace(first, fixed_values={}),
        replace(first, selectors={"a": Selector(css="h1")}),
        replace(first, import_map={"D": "a", "C": "a"}),
    ):
        with pytest.raises(SourceChangedError):
            sources.change_metadata(site, other, BEN, seen=seen)
        assert sources.get(site) == view
    sources.change_metadata(site, first, ANNA, seen=seen)  # a double click

    seen = sources.metadata_mark(site)
    sources.update(site, replace(WEBSITE, name="Other"), BEN)
    assert sources.metadata_mark(site) == seen
    metadata.save(set_id, parse_definition({}), "S", "", expected_edits=1)
    with pytest.raises(SourceChangedError):
        sources.change_metadata(site, SourceMetadata(set_id), BEN, seen=seen)
    sources.change_metadata(site, SourceMetadata(set_id), BEN, seen=sources.metadata_mark(site))


def test_the_columns_of_a_list(sources: SourceService) -> None:
    paper = sources.create(SourceDraft("list", "Liste"), BEN)
    assert sources.columns(paper) == []
    sources.replace_list(paper, found("/old", extra={"Weg": "x"}), BEN)
    pages = [
        *found("/a", extra={"Titel": "Brüche", "Stufe": "5"}),
        *found("/b", extra={"Titel": "Addition", "Fach": "Mathe", "Stufe": "6"}),
    ]
    sources.replace_list(paper, pages, BEN)
    assert sorted((one.name, one.example) for one in sources.columns(paper)) == [
        ("Fach", "Mathe"),
        ("Stufe", "5"),
        ("Titel", "Addition"),
    ]
    assert sources.has_page(paper, pages[0].url)
    assert not sources.has_page(paper, f"{pages[0].url}x")


def test_the_metadata_of_a_source_have_the_rights_of_its_settings(
    sources: SourceService, site: int
) -> None:
    sources.update(site, replace(WEBSITE, contract=True, contract_note="Mail"), ANNA)
    with pytest.raises(AdminNeededError):
        sources.change_metadata(site, SourceMetadata(), BEN)
    sources.change_metadata(site, SourceMetadata(), ANNA)
    with sources._changing(site, ANNA, removing=True), pytest.raises(SourceBusyError):
        sources.change_metadata(site, SourceMetadata(), ANNA)
    with pytest.raises(SourceNotFoundError):
        sources.change_metadata(99, SourceMetadata(), ANNA)


def test_the_language_model_of_a_source(
    sources: SourceService, database: Database, secrets: SecretBox, clock: Clock, site: int
) -> None:
    view = sources.get(site)
    assert (view.llm_enabled, view.llm_profile_id, view.llm_cap) == (False, None, None)
    profiles = ProfileService(database, secrets, clock)
    profile = profiles.create(ProfileData("One"), "sk-1").id
    chosen, metadata = SourceLlm(True, profile, Decimal("0.5")), SourceMetadata()
    seen = sources.metadata_mark(site)
    sources.change_metadata(site, metadata, BEN, llm=chosen, seen=seen)
    view = sources.get(site)
    assert (view.llm_enabled, view.llm_profile_id, view.llm_cap) == (True, profile, Decimal("0.5"))
    with pytest.raises(SourceChangedError):  # somebody else had the page before that
        sources.change_metadata(site, metadata, ANNA, llm=SourceLlm(False, None, None), seen=seen)
    sources.change_metadata(site, metadata, BEN)  # says nothing about it
    assert sources.get(site) == view

    for cap in ("0", "-1", "100001"):
        with pytest.raises(SourceInputError) as error:
            sources.change_metadata(site, metadata, BEN, llm=SourceLlm(True, None, Decimal(cap)))
        assert error.value.problem == "llm_cap_invalid"
    with pytest.raises(ProfileNotFoundError):
        sources.change_metadata(site, metadata, BEN, llm=SourceLlm(True, 99, None))
    assert sources.get(site) == view

    sources.update(site, replace(WEBSITE, contract=True, contract_note="Mail"), ANNA)
    with pytest.raises(AdminNeededError):
        sources.change_metadata(site, metadata, BEN, llm=SourceLlm(True, None, None))
    sources.change_metadata(site, metadata, ANNA, llm=SourceLlm(True, None, None))
    assert sources.get(site).llm_cap is None


def test_an_order_wants_only_the_texts(sources: SourceService, site: int) -> None:
    assert (sources.get(site).purpose, sources.get(site).with_metadata) == ("keep", True)
    order = sources.create(SourceDraft("list", name="A", purpose="once"), 2)
    assert (sources.get(order).purpose, sources.get(order).with_metadata) == ("once", False)
    rich = SourceDraft("list", name="B", purpose="once", with_metadata=True)
    assert sources.get(sources.create(rich, 2)).with_metadata


def test_a_source_goes_without_metadata_and_takes_them_up_again(
    sources: SourceService, database: Database, site: int
) -> None:
    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True, fixed_values={"a": "b"}))
    seen = sources.metadata_mark(site)
    sources.want_only_texts(site, 2, seen=seen)
    source = sources.get(site)
    assert (source.with_metadata, source.llm_enabled) == (False, False)
    assert source.fixed_values == {"a": "b"}
    with pytest.raises(SourceChangedError):
        sources.change_metadata(site, SourceMetadata(None), 2, seen=seen)
    sources.change_metadata(site, SourceMetadata(None), 2)
    assert sources.get(site).with_metadata


def test_some_settings_alone(sources: SourceService, database: Database, site: int) -> None:
    def mark() -> str:
        with database.read() as session:
            return settings_mark(session, site)

    seen = mark()
    sources.update(site, replace(WEBSITE, max_pages=7, preview_public=False), BEN)
    assert mark() == seen  # this is none of them
    sources.change_settings(site, {"name": "N", "languages": ["de"]}, BEN, seen=seen)
    view = sources.get(site)
    assert (view.name, view.languages, view.max_pages, view.format, view.preview_public) == (
        *("N", ["de"], 7, "markdown"),
        False,
    )
    with pytest.raises(SourceChangedError):
        sources.change_settings(site, {"name": "M"}, BEN, seen=seen)
    with pytest.raises(SourceInputError):
        sources.change_settings(site, {"pages_per_minute": 0}, BEN, seen=mark())
    for name in ("contract", "kind", "overview_urls"):
        with pytest.raises(ValueError, match="settings"):
            sources.change_settings(site, {name: True}, BEN, seen=mark())

    def fails(*_: object) -> None:
        raise RuntimeError

    with pytest.raises(RuntimeError):
        sources.change_settings(site, {"name": "M"}, BEN, seen=mark(), on_changed=fails)
    assert sources.get(site).name == "N"
    sources.update(site, replace(WEBSITE, contract=True, contract_note="n"), ANNA)
    with pytest.raises(AdminNeededError):
        sources.change_settings(site, {"name": "M"}, BEN, seen=mark())
    sources.change_settings(site, {"name": "M"}, ANNA, seen=mark())
    assert (sources.get(site).name, sources.get(site).contract_note) == ("M", "n")

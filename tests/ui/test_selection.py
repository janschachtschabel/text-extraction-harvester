"""The tree of a source, the list beside it, and the ticks: with htmx and without a script."""

import re
import time
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, sheet_of, text_of
from ui.source_data import (
    HTMX,
    SITE,
    add_discovery,
    add_list,
    add_records,
    add_run,
    add_website,
    article,
    decisions,
    names,
    page_ids,
    sources_of,
    ticks,
    titles,
)

ARTICLES = "school.example/articles/"
OLD = f"{ARTICLES}old/"


@pytest.fixture
def school(app: FastAPI, database: Database) -> int:
    return add_website(app, database)


def view(client: TestClient, source_id: int, address: str = "", **more: Any) -> str:
    """The live part, as htmx asks for it."""
    data = {"next": f"/sources/{source_id}{address}"} | more
    answer = client.post(f"/sources/{source_id}/view", data=data, headers=HTMX)
    assert answer.status_code == 200
    assert "<html" not in answer.text
    return answer.text


def decide(client: TestClient, source_id: int, address: str = "", **more: Any) -> str:
    data = {"next": f"/sources/{source_id}{address}"} | more
    answer = client.post(f"/sources/{source_id}/decide", data=data, headers=HTMX)
    assert answer.status_code == 200
    return answer.text


def test_the_first_sight(ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}").text
    # The only website is open at once; its pages are not all shown one below the other.
    assert names(page)[:2] == ["school.example", "articles"]
    states = ticks(page)
    assert states["Read school.example"] == "false"
    assert len(titles(page)) == 25
    assert "67 pages" in text_of(page)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert" not in page
    # Everything is undecided, so to say so would be noise.
    assert "waiting for your decision" not in text_of(page)
    # Nothing is chosen, so nothing can be started, and the next step is said.
    assert 'aria-describedby="start-hint">Continue</button>' in page
    assert "No selection" in text_of(page)


def test_a_tick(
    app: FastAPI, ben: TestClient, school: int, database: Database, clock: Clock
) -> None:
    part = decide(ben, school, take=ARTICLES)
    assert "Continue with 65 pages" in text_of(part)
    assert ticks(part)["Read articles"] == "true"
    assert ticks(part)["Read school.example"] == "mixed"

    part = decide(ben, school, f"?node={OLD}", leave=OLD, loaded=[ARTICLES])
    states = ticks(part)
    assert (states["Read articles"], states["Read old"]) == ("mixed", "false")
    assert "Continue with 60 pages" in text_of(part)
    assert titles(part) == [f"Old {n}" for n in range(1, 6)]
    assert re.search(r'id="view-path"[^>]*value="/sources/1\?node=school.example%2Farticles', part)

    one = page_ids(database, school)[f"{SITE}articles/old/3"]
    part = decide(ben, school, f"?node={OLD}", take=str(one), loaded=[ARTICLES])
    assert ticks(part)["Read old"] == "mixed"
    assert ticks(part)["Read Old 3"] == "true"
    part = decide(ben, school, f"?node={OLD}", leave=str(one), loaded=[ARTICLES])
    assert ticks(part)["Read Old 3"] == "false"
    assert decisions(database, school)[f"{SITE}articles/old/3"] == "rejected"

    # What was there and has no tick was left out on purpose: nobody has to decide about it.
    add_run(database, clock, school)
    assert "please decide:" not in text_of(ben.get(f"/sources/{school}").text)
    clock.advance(hours=1)

    # Found later: the rules decide what they cover, the rest waits for the reader.
    decide(ben, school, leave="school.example/about/")
    with database.write() as session:
        news = [
            article(99),
            FoundPage(f"{SITE}news/1", "link"),
            FoundPage(f"{SITE}articles/old/9", "link"),
        ]
        sources_of(app).add_found(session, school, news)
    known = decisions(database, school)
    assert known[f"{SITE}articles/99"] == "selected"
    assert known[f"{SITE}articles/old/9"] == "rejected"
    assert known[f"{SITE}news/1"] == "open"
    page = ben.get(f"/sources/{school}").text
    assert "New, please decide: 1 page " in text_of(page)
    assert "show=news" in page


def test_a_row_for_each_kind_of_page(app: FastAPI, ben: TestClient, database: Database) -> None:
    """A flat website: its parts are what the website says about its pages."""
    pages = [FoundPage(f"{SITE}p{n}", "wordpress:posts") for n in range(18)]
    pages += [FoundPage(f"{SITE}q{n}", "wordpress:pages") for n in range(3)]
    for n in (1, 2):
        file = f"sitemap:portal-sitemap{n}.xml"
        pages += [FoundPage(f"{SITE}portal-{n}{m}", file) for m in range(5)]
    source_id = add_website(app, database, pages)
    page = ben.get(f"/sources/{source_id}").text
    assert names(page) == ["school.example", "Posts", "Portal", "Pages"]
    assert 'title="portal-sitemap1.xml, portal-sitemap2.xml">Portal<' in page
    assert 'title="WordPress: posts">Posts<' in page
    part = decide(ben, source_id, take="school.example/ wordpress:posts")
    assert "Continue with 18 pages" in text_of(part)
    query = urlencode({"node": "school.example/", "origin": "wordpress:pages"})
    assert len(titles(view(ben, source_id, f"?{query}"))) == 3
    part = decide(ben, source_id, only="school.example/ ~portal")
    assert "Continue with 10 pages" in text_of(part)
    assert ticks(part)["Read Posts"] == "false"
    part = view(ben, source_id, f"?{urlencode({'node': 'school.example/', 'origin': '~portal'})}")
    assert "10 pages" in text_of(part)
    assert re.search(r'id="pages-title">Portal<', part)


def test_all_and_none(ben: TestClient, school: int) -> None:
    part = decide(ben, school, tree="take")
    assert "67 of 67 pages chosen" in text_of(part)
    assert set(ticks(part).values()) == {"true"}
    part = decide(ben, school, tree="leave")
    assert "0 of 67 pages chosen" in text_of(part)
    assert '<button id="source-start" disabled' in part
    part = decide(ben, school, only=OLD, loaded=[ARTICLES])
    assert "5 of 67 pages chosen" in text_of(part)
    assert ticks(part)["Read old"] == "true"
    # Made by hand, or the last page has gone: nothing happens.
    for more in ({"only": "nowhere/"}, {"only": "x"}, {"only": f"{ARTICLES} ~"}, {"tree": "x"}):
        assert "5 of 67 pages chosen" in text_of(decide(ben, school, **more))
    path = f"/sources/{school}"
    answer = ben.post(f"{path}/decide", data={"next": path, "tree": "take"})
    assert answer.headers["location"] == f"{path}#tree"


def test_all_that_somebody_looks_for(ben: TestClient, school: int) -> None:
    """The buttons say that they are about these alone."""
    page = view(ben, school, "?find=art")
    assert "0 of 65 shown pages chosen" in text_of(page)
    assert "Choose those shown" in text_of(page)
    part = decide(ben, school, "?find=art", tree="take")
    assert "65 of 65 shown pages chosen" in text_of(part)
    assert "Continue with 65 pages" in text_of(part)
    part = decide(ben, school, "?find=old", tree="leave")
    assert "0 of 5 shown pages chosen" in text_of(part)
    assert "Continue with 60 pages" in text_of(part)
    part = decide(ben, school, "?find=nothing", tree="take")
    assert "Continue with 60 pages" in text_of(part)
    assert 'name="tree"' not in part


def test_the_branches(ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}").text
    assert "old" not in names(page)
    assert f"tree?node={ARTICLES.replace('/', '%2F')}" in page or f"tree?node={ARTICLES}" in page
    answer = ben.get(f"/sources/{school}/tree", params={"node": ARTICLES}, headers=HTMX)
    assert "old" in names(answer.text)
    assert f'name="loaded" value="{ARTICLES}"' in answer.text
    assert "<html" not in answer.text
    assert "new" not in text_of(answer.text)  # before the first decision, everything is
    # What is open stays open.
    assert "old" in names(view(ben, school, loaded=[ARTICLES]))
    assert "old" not in names(view(ben, school))
    # Without a script the link opens the way to the node.
    page = ben.get(f"/sources/{school}", params={"node": ARTICLES}).text
    assert "old" in names(page)
    assert 'aria-current="true"' in page
    # Made by hand, none of it is an error.
    for node in ("", "nowhere/", "%00"):
        ben.get(f"/sources/{school}/tree", params={"node": node}, headers=HTMX)
        assert ben.get(f"/sources/{school}", params={"node": node}).status_code == 200


def test_without_a_script(ben: TestClient, school: int, database: Database) -> None:
    path = f"/sources/{school}?node={ARTICLES.replace('/', '%2F')}&page=2"
    answer = ben.post(f"/sources/{school}/decide", data={"next": path, "take": ARTICLES})
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{path}#tree"
    page = ben.get(answer.headers["location"]).text
    assert "Continue with 65 pages" in text_of(page)
    assert sheet_of(page) == (2, 3)
    # A filter is a form of its own; its answer is an address that can be kept.
    answer = ben.post(f"/sources/{school}/view", data={"text": "Old", "show": "selected"})
    assert answer.headers["location"] == f"/sources/{school}?show=selected&text=Old"


def test_the_filters(ben: TestClient, school: int, database: Database, clock: Clock) -> None:
    part = view(ben, school, "?text=Old")
    assert len(titles(part)) == 5
    part = decide(ben, school, "?text=Old", all="take")
    assert "Continue with 5 pages" in text_of(part)
    part = decide(ben, school, "?text=Old", all="leave")
    assert '<button id="source-start" disabled' in part
    # Without a filter that would be everything, for which there is the tree.
    decide(ben, school, all="take")
    assert "selected" not in decisions(database, school).values()

    ids = page_ids(database, school)
    states = {1: "success", 2: "partial", 3: "failed"}
    with database.write() as session:
        for n, state in states.items():
            changes = {"read_state": state, "error_code": "not_found" if n == 3 else None}
            where = Page.id == ids[f"{SITE}articles/{n}"]
            session.execute(update(Page).where(where).values(**changes))
        where = Page.id == ids[f"{SITE}articles/4"]
        session.execute(update(Page).where(where).values(gone_at=clock()))
    for show, title in (("read", 1), ("partial", 2), ("failed", 3), ("gone", 4)):
        part = view(ben, school, f"?show={show}")
        assert titles(part) == [f"Article {title}"]
        assert CATALOGUES["en"][f"pages_shown.{show}"] in text_of(part)
    assert CATALOGUES["en"]["error.not_found.what"] in text_of(view(ben, school, "?show=failed"))
    assert "Read Article 4" not in ticks(view(ben, school, "?show=gone"))
    assert titles(view(ben, school, "?text=nothing")) == []
    assert len(titles(view(ben, school, "?show=nonsense&page=x"))) == 25


def test_a_foreign_page_is_not_decided(
    app: FastAPI, ben: TestClient, school: int, database: Database
) -> None:
    other = add_list(app, ["https://a.example/1"])
    (page_id,) = page_ids(database, other).values()
    decide(ben, school, leave=str(page_id))
    decide(ben, school, take="nowhere.example/")
    decide(ben, school, take="9" * 30)
    assert set(decisions(database, other).values()) == {"selected"}
    assert set(decisions(database, school).values()) == {"open"}


def test_the_pages_that_are_gone_are_in_the_head(
    app: FastAPI, ben: TestClient, database: Database, school: int
) -> None:
    """So that its figures add up to those of a run."""
    path = f"/sources/{school}"
    assert "<dt>Gone</dt>" not in ben.get(path).text
    with database.write() as session:
        some = Page.url.in_([article(1).url, article(2).url])
        session.execute(update(Page).where(some).values(gone_at=app.state.now()))
    assert "Found 65 Chosen 0 Gone 2" in text_of(ben.get(path).text)


def test_a_grey_button_says_what_is_missing(ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}").text
    assert re.search(r'<button id="source-start" disabled aria-describedby="start-hint">', page)
    assert re.search(r'id="start-hint">Tick pages below first\.<', page)
    page = decide(ben, school, take=f"{ARTICLES} ")
    assert "start-hint" not in page


def test_what_an_upload_brought_is_in_sentences(ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}?list=new&added=3&known=1&invalid=2").text
    assert re.search(r"[a-z]\. 1 address was in it twice\. 2 rows have", " ".join(page.split()))


def test_it_refreshes_only_while_something_changes(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    assert "data-poll" not in ben.get(f"/sources/{source_id}").text
    add_discovery(database, clock, source_id, state="running", finished_at=None, found=67)
    page = ben.get(f"/sources/{source_id}").text
    assert "every 5s" in page
    assert "Find pages Running 67 pages found." in text_of(page)
    assert 'id="source-search"' not in page


@pytest.mark.parametrize("language", ["en", "de"])
def test_how_a_search_ended(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, language: Any
) -> None:
    texts = CATALOGUES[language]
    client = browse(app, language=language, token=ben.cookies["harvester_session"])

    def news(tab: str = "", **values: Any) -> str:
        source_id = add_website(app, database, name="x")
        add_discovery(database, clock, source_id, **values)
        return text_of(client.get(f"/sources/{source_id}{tab}").text)

    page = news(
        "/runs",
        found=67,
        added=60,
        stage={"missing": 2},
        outside=3,
        blocked=4,
        warnings=["limits_lowered"],
    )
    for key, count in (("added", 60), ("missing", 2), ("outside", 3), ("blocked", 4)):
        assert texts[f"search.{key}.other"].format(count=count) in page
    assert texts["search.more_pages"] not in page  # a lower limit alone is no news
    page = news(found=67, warnings=["limits_lowered", "max_pages_reached", "links_truncated"])
    assert texts["search.more_pages"] in page
    assert texts["search.more_pages_user"] in page
    assert "SITE_MAX_PAGES" not in page
    assert texts["search_note.links_truncated"] not in page  # this is told with the jobs
    page = news("/runs", found=67, warnings=["links_truncated"])
    assert texts["search_note.links_truncated"] in page
    page = news(state="failed", error_code="bot_protection")
    assert texts["error.bot_protection.what"] in page
    assert texts["search_advice.bot_protection"] in page
    assert texts["error.bot_protection.do"] not in page
    page = news(state="failed", error_code="timeout")
    assert texts["error.timeout.do"] in page
    page = news("/runs", found=3, warnings=["brand_new_warning"])
    assert "brand_new" not in page
    assert texts["error.unknown.what"] in page


def test_a_source_that_was_read(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    urls = ["https://a.example/1", "https://a.example/2"]
    source_id = add_list(app, urls)
    add_records(database, clock, source_id, urls)
    page = ben.get(f"/sources/{source_id}").text
    assert 'id="source-results"' in page
    assert 'id="source-start"' not in page
    with database.write() as session:
        session.execute(update(Page).where(Page.url == urls[0]).values(read_state="failed"))
    page = ben.get(f"/sources/{source_id}").text
    assert "Try 1 page again" in text_of(page)


def urls_of(shape: str, count: int) -> list[str]:
    if shape == "flat":
        return [f"{SITE}page-{n}" for n in range(count)]
    return [f"{SITE}a{n % 7}/b{n % 91}/c{n % 1009}/d/e/page-{n}" for n in range(count)]


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize("shape", ["flat", "deep"])
def test_a_large_source_is_fast(
    app: FastAPI, ben: TestClient, database: Database, shape: str, clock: Clock
) -> None:
    """50,000 pages, all with an entry of a sitemap. No answer needs half a second here; twice as
    much and more is left for a slower computer."""
    urls = urls_of(shape, 50_000)
    pages = [FoundPage(url, f"sitemap:{n % 9}", f"T {n}") for n, url in enumerate(urls)]
    source_id = sources_of(app).create(SourceDraft("website", name="Large", start_url=SITE), 1)
    for start in range(0, len(pages), 10_000):
        with database.write() as session:
            sources_of(app).add_found(session, source_id, pages[start : start + 10_000])
    base = f"/sources/{source_id}"
    node = "school.example/" if shape == "flat" else "school.example/a1/"
    data = {"next": f"{base}?node={node}", "loaded": ["school.example/", "school.example/a1/"]}
    calls: dict[str, Any] = {
        "page": lambda: ben.get(base),
        "branch": lambda: ben.get(f"{base}/tree", params={"node": node}, headers=HTMX),
        "take": lambda: ben.post(f"{base}/decide", data=data | {"take": node}, headers=HTMX),
        "leave": lambda: ben.post(f"{base}/decide", data=data | {"leave": node}, headers=HTMX),
        "view": lambda: ben.post(f"{base}/view", data=data, headers=HTMX),
        "text": lambda: ben.get(base, params={"text": "page-49"}),
        "last": lambda: ben.get(base, params={"page": "2000"}),
        "find": lambda: ben.get(base, params={"find": "c1" if shape == "deep" else "school"}),
        "wide": lambda: ben.post(
            f"{base}/view", data=data | {"widen": f"1000 {node}"}, headers=HTMX
        ),
        "all": lambda: ben.post(f"{base}/decide", data=data | {"take": "school.example/"}),
        "start": lambda: ben.get(f"{base}/start"),
        "sources": lambda: ben.get("/sources"),
        "results": lambda: ben.get(f"{base}/results"),
    }
    # Not measured: the first answer after so many new rows once counted the work of other threads,
    # too (2.11 s against 0.47 s alone), since the time is that of the whole process.
    assert ben.get(base).status_code == 200
    seconds = {}
    for name, call in calls.items():
        begun = time.process_time()
        assert call().status_code in (200, 303)
        seconds[name] = round(time.process_time() - begun, 2)
    print(seconds)
    assert max(seconds.values()) < 2, seconds


@pytest.mark.xdist_group("measured")
def test_a_flat_website_with_many_kinds_is_fast(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    kinds = ("portal", "portal2", "portal3", "post", "page", "category", "post_tag", "fach")
    origins = [f"sitemap:{one}-sitemap{n}.xml" for one in kinds for n in (1, 2)]
    pages = [FoundPage(f"{SITE}s-{n}", origins[n % 16], f"T {n}") for n in range(6247)]
    base = f"/sources/{add_website(app, database, pages)}"
    calls: dict[str, Any] = {
        "page": lambda: ben.get(base),
        "all": lambda: ben.post(f"{base}/decide", data={"next": base, "tree": "take"}),
        "only": lambda: ben.post(
            f"{base}/decide", data={"next": base, "only": "school.example/ ~post"}, headers=HTMX
        ),
        "find": lambda: ben.get(base, params={"find": "Posts"}),
    }
    assert ben.get(base).status_code == 200  # not measured, as in the test above
    seconds = {}
    for name, call in calls.items():
        begun = time.process_time()
        assert call().status_code in (200, 303)
        seconds[name] = round(time.process_time() - begun, 2)
    print(seconds)
    assert max(seconds.values()) < 1, seconds

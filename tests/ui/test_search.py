"""Search orders in the pages: a new one, its hits, its domains and its settings."""

import re
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.sources.errors import SourceBusyError
from harvester.sources.hits import Hits
from harvester.sources.search import SearchOrder
from harvester.sources.service import PageFilter, SourceDraft
from harvester.workers.client import SearchHit, WorkerFeatures, WorkerInfo, WorkerLimits
from harvester.workers.service import CheckResult
from queue_tools import ready_worker
from ui.conftest import error_at, text_of
from ui.queue_data import workers_of
from ui.source_data import HTMX, add_discovery, add_website, names, page_ids, sources_of, titles
from ui.test_sources import german, go, mark_in

FORM = {"terms": "climate\n\nweather", "take": "review", "period": "any", "most_new": "50"}


def add_search(app: FastAPI, database: Database, *hits: dict[str, Any], **changes: Any) -> int:
    """A search order with its hits, each for the term ``climate``."""
    order = SearchOrder(**{"terms": ("climate",)} | changes)
    source_id = sources_of(app).create(SourceDraft("search", search=order), 1)
    found = [SearchHit.model_validate({"title": "Title"} | one) for one in hits]
    pages = Hits(order, app.state.now()).take([("climate", found)])
    with database.write() as session:
        sources_of(app).add_hits(session, source_id, pages, 100_000)
    return source_id


HITS = (
    {"url": "https://www.a.example/1", "title": "<b>One</b>", "snippet": "<i>About</i> one"},
    {"url": "https://a.example/news/2", "title": "Two"},
    {"url": "https://b.example/3", "title": "Three"},
)


def add_searcher(app: FastAPI) -> None:
    view = ready_worker(workers_of(app))
    info = WorkerInfo(
        version="0.1.17",
        role="admin",
        features=WorkerFeatures(jobs=True, search=True),
        limits=WorkerLimits(),
    )
    workers_of(app).record_check(view.id, CheckResult(info=info, address="192.0.2.1"))


# A new one


def test_the_form_for_the_whole_web(app: FastAPI, ben: TestClient) -> None:
    add_searcher(app)
    page = german(app, ben).get("/sources/new").text
    assert "Eine Suche im Netz" in text_of(page)
    assert 'action="/sources/search"' in page
    assert '<details id="with-search">' in page
    assert re.search(r'id="take-review"[^>]* checked', page)


def test_without_a_worker_that_searches(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    ready_worker(workers_of(app))
    for client, words in ((anna, "SEARCH_ENABLED"), (ben, "Tell an admin")):
        page = client.get("/sources/new").text
        assert "no connected worker can search the internet" in text_of(page)
        assert words in text_of(page)
        assert 'action="/sources/search"' not in page  # nobody fills it in for nothing
    assert "SEARCH_ENABLED=true" not in ben.get("/sources/new").text


def test_a_search_begins_at_once(app: FastAPI, ben: TestClient) -> None:
    more = {"search_language": "de", "allowed": "a.example, b.example", "blocked": "www.c.example"}
    page = go(ben, ben.post("/sources/search", data=FORM | more))

    (card,) = sources_of(app).list_sources()
    assert (card.source.kind, card.source.name) == ("search", "climate")
    assert card.source.search == SearchOrder(
        ("climate", "weather"),
        language="de",
        allowed=("a.example", "b.example"),
        blocked=("c.example",),
    )
    assert "Find pages Waiting" in text_of(page)
    assert "Search on a.example, b.example: climate, weather" in text_of(page)
    assert "Search on a.example, b.example: climate, weather" in text_of(ben.get("/sources").text)
    assert "climate" in text_of(ben.get("/sources/live?text=WEATHER", headers=HTMX).text)
    # A second click is no error, and a search can be stopped and begun again.
    assert ben.post("/sources/1/discover").headers["location"] == "/sources/1"
    page = go(ben, ben.post("/jobs/search/1/stop", data={"next": "/sources/1"}))
    assert "There are no hits yet" in text_of(page)
    assert 'id="source-search"' in page


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"terms": " \n"}, "terms"),
        ({"most_new": "many"}, "most_new"),
        ({"period": "decade"}, "period"),
        ({"search_language": "Deutsch"}, "search_language"),
        ({"allowed": "nonsense"}, "allowed"),
        ({"blocked": "a.example\nnonsense"}, "blocked"),
    ],
)
def test_a_mistake_in_the_form(
    app: FastAPI, ben: TestClient, changes: dict[str, str], field: str
) -> None:
    answer = german(app, ben).post("/sources/search", data=FORM | changes)
    assert answer.status_code == 422
    assert error_at(answer.text, field)
    assert '<details id="with-search" open>' in answer.text
    assert ('id="search-more" open' in answer.text) == (field != "terms")
    assert sources_of(app).list_sources() == []


def test_an_empty_form(app: FastAPI, ben: TestClient) -> None:
    answer = ben.post("/sources/search", data={})
    assert answer.status_code == 422
    assert "What are you looking for" in text_of(answer.text)


# The hits


def test_the_review_list(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS)
    page = ben.get(f"/sources/{source_id}").text
    assert names(page) == ["a.example", "b.example"]
    rows = [text_of(one) for one in re.findall(r"<tr>\s*<td>.*?</tr>", page, re.DOTALL)]
    assert "a.example <i>About</i> one" in rows[0]
    assert "<b>One</b>" in rows[0]
    assert "<b>One</b>" not in page
    assert 'href="https://www.a.example/1"' in page
    assert 'id="domain-block"' not in page

    page = ben.get(f"/sources/{source_id}?node=a.example%2F").text
    assert 'id="domain-block" name="domain" value="a.example"' in page
    link = re.search(r'id="domain-source" href="([^"]+)"', page)
    assert link
    form = ben.get(link[1]).text
    assert 'value="https://www.a.example/"' in form
    # Other sources have none of this.
    website = add_website(app, database)
    page = ben.get(f"/sources/{website}?node=school.example%2F").text
    assert 'id="domain-block"' not in page


def test_of_several_terms_each_hit_has_its_own(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    source_id = add_search(app, database, *HITS, terms=("climate", "weather"))
    assert "a.example · Search: climate" in text_of(ben.get(f"/sources/{source_id}").text)


def test_never_this_domain(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS)
    page = go(ben, ben.post(f"/sources/{source_id}/block", data={"domain": "a.example"}))
    assert "No more hits come from a.example" in text_of(page)
    assert titles(page) == ["Three"]
    assert "a.example blocked" in text_of(page)
    order = sources_of(app).get(source_id).search
    assert order
    assert order.blocked == ("a.example",)
    page = ben.get(f"/sources/{source_id}?node=a.example%2F&blocked=evil.example").text
    assert "evil.example" not in text_of(page)
    assert "No more hits come from here" in text_of(page)
    assert 'id="domain-block"' not in page

    assert ben.post(f"/sources/{source_id}/block", data={"domain": "?"}).status_code == 422
    website = add_website(app, database)
    answer = ben.post(f"/sources/{website}/block", data={"domain": "a.example"})
    assert answer.headers["location"] == f"/sources/{website}"


def test_a_domain_while_the_source_is_changed(
    app: FastAPI, ben: TestClient, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = add_search(app, database, *HITS)

    def busy(*_: Any) -> None:
        raise SourceBusyError

    monkeypatch.setattr(sources_of(app), "block_domain", busy)
    answer = ben.post(f"/sources/{source_id}/block", data={"domain": "a.example"})
    assert answer.status_code == 409


def test_how_a_search_ended(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_search(app, database, *HITS)
    warnings = ["term_failed", "engines_failed", "most_new_reached"]
    add_discovery(database, clock, source_id, found=3, added=3, outside=2, warnings=warnings)
    words = text_of(german(app, ben).get(f"/sources/{source_id}").text)
    assert "2 Treffer passen" not in words  # here only what somebody has to do something about
    words = text_of(german(app, ben).get(f"/sources/{source_id}/runs").text)
    assert "2 Treffer passen nicht zu deinen Domains" in words
    assert "Nicht alle Suchmaschinen" in words
    assert "Startseite" not in words
    add_discovery(database, clock, source_id, state="failed", error_code="search_failed")
    page = ben.get(f"/sources/{source_id}").text
    assert 'id="search-failed"' in page
    assert 'id="search-with-list"' not in page


# The settings


def test_the_settings(app: FastAPI, anna: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS, blocked=("xn--mnchen-3ya.example",))
    path = f"/sources/{source_id}/settings"
    page = anna.get(path).text
    assert ">climate</textarea>" in page
    assert ">münchen.example</textarea>" in page
    assert 'name="start_url"' not in page
    assert 'name="contract"' not in page

    reading = {"name": "My search", "format": "text", "mode": "auto", "languages": ""}
    reading |= {"pages_per_minute": "60", "pages_at_once": "8", "contract": "on"}
    form = FORM | reading | {"take": "all", "blocked": "münchen.example\nb.example"}
    assert "Saved" in text_of(go(anna, anna.post(path, data=form)))
    source = sources_of(app).get(source_id)
    assert (source.name, source.format, source.contract) == ("My search", "text", False)
    assert source.search == SearchOrder(
        ("climate", "weather"), blocked=("xn--mnchen-3ya.example", "b.example"), take="all"
    )
    left = sources_of(app).pages(source_id, PageFilter(decision="rejected"))
    assert [one.url for one in left.items] == ["https://b.example/3"]

    answer = anna.post(path, data=form | {"terms": ""})
    assert answer.status_code == 422
    assert error_at(answer.text, "terms")


def test_the_hits_are_read_like_any_page(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS)
    page_id = page_ids(database, source_id)["https://b.example/3"]
    go(ben, ben.post(f"/sources/{source_id}/decide", data={"take": str(page_id)}))
    page = ben.get(f"/sources/{source_id}/start").text
    assert 'name="contract"' not in page
    form = {"which": "unread", "format": "markdown", "mode": "auto"}
    form |= {"pages_per_minute": "60", "pages_at_once": "8"}
    go(ben, ben.post(f"/sources/{source_id}/start", data=form))
    order = sources_of(app).get(source_id).search
    assert order == SearchOrder(("climate",))  # the start knows nothing of it, and keeps it


def test_two_clicks_make_one_search(app: FastAPI, ben: TestClient) -> None:
    add_searcher(app)
    sent = FORM | {"mark": mark_in(ben.get("/sources/new").text)}
    first, second = (ben.post("/sources/search", data=sent) for _ in range(2))
    assert first.headers["location"] == second.headers["location"]
    assert len(sources_of(app).list_sources()) == 1
    ben.post("/sources/search", data=sent | {"terms": "other"})
    assert len(sources_of(app).list_sources()) == 2

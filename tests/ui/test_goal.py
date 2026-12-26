"""The way to a new source begins with what somebody wants to have."""

import re

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from fakes.llm import FakeLlm
from harvester.db import Database
from harvester.sources.hits import Hits
from harvester.sources.search import SearchOrder
from harvester.workers.client import SearchHit
from queue_tools import ready_worker
from ui.conftest import error_at, text_of
from ui.judging import connect
from ui.queue_data import workers_of
from ui.source_data import add_website, sources_of
from ui.test_search import HITS, add_search, add_searcher
from ui.test_sources import german, go

TOPIC = {"goal": "topic", "start_url": "www.a.example", "topic": "Optik, Linsen"}


def goals(page: str) -> dict[str, bool]:
    """The choices, and which one is made."""
    found = re.findall(r'<input type="radio" id="goal-(\w+)" name="goal"[^>]*?( checked)?>', page)
    return {name: bool(checked) for name, checked in found}


def test_first_the_goal(app: FastAPI, ben: TestClient) -> None:
    add_searcher(app)
    page = german(app, ben).get("/sources/new").text
    assert goals(page) == {"whole": False, "area": False, "topic": False, "list": False}
    words = text_of(page)
    for one in ("Ganze Website", "Ein Bereich", "Einzelne Seiten zu einem Thema"):
        assert one in words
    assert "Ich habe die Adressen" in words
    assert '<details id="with-search">' in page  # the whole web is folded
    assert 'name="need"' not in page  # nothing would use it without an AI


def test_with_an_address_it_is_the_whole_website(app: FastAPI, ben: TestClient) -> None:
    add_searcher(app)
    page = ben.get("/sources/new?start_url=https%3A%2F%2Fa.example%2F").text
    assert goals(page)["whole"]
    page = ben.get("/sources/new?start_url=a.example&goal=topic&topic=Optik").text
    assert goals(page)["topic"]
    assert re.search(r'name="topic"[^>]* value="Optik"', page)
    assert not any(goals(ben.get("/sources/new?goal=nonsense").text).values())


def test_an_area(app: FastAPI, ben: TestClient) -> None:
    go(ben, ben.post("/sources", data={"goal": "area", "start_url": "a.example/blog"}))
    source = sources_of(app).get(1)
    assert (source.kind, source.scope) == ("website", "path")
    assert source.start_url == "https://a.example/blog/"

    answer = ben.post("/sources", data={"goal": "area", "start_url": "a.example"})
    assert answer.status_code == 422
    assert "example.org/blog/" in error_at(answer.text, "start_url")
    assert goals(answer.text)["area"]


def test_pages_on_a_topic(app: FastAPI, ben: TestClient) -> None:
    add_searcher(app)
    page = go(ben, ben.post("/sources", data=TOPIC))
    source = sources_of(app).get(1)
    assert (source.kind, source.name) == ("search", "Optik · a.example")
    assert source.search == SearchOrder(("Optik", "Linsen"), allowed=("a.example",), take="all")
    assert "Search on a.example: Optik, Linsen" in text_of(page)

    hits = Hits(source.search, app.state.now())
    found = [SearchHit(title="Linsen", url="https://a.example/linsen")]
    with app.state.database.write() as session:
        sources_of(app).add_hits(session, 1, hits.take([("Optik", found)]), 100)
    # They were asked for just now, so nobody has to choose them once more.
    assert sources_of(app).card(1).selected == 1

    answer = ben.post("/sources", data=TOPIC | {"topic": ""})
    assert answer.status_code == 422
    assert error_at(answer.text, "topic")
    assert goals(answer.text)["topic"]
    assert 'value="www.a.example"' in answer.text


def test_the_wish_is_kept(app: FastAPI, ben: TestClient, llm: FakeLlm) -> None:
    add_searcher(app)
    connect(app, llm)
    assert 'name="need"' in ben.get("/sources/new").text
    ben.post("/sources", data=TOPIC | {"need": " Artikel für Klasse 8 "})
    ben.post("/sources", data={"start_url": "b.example", "need": "Artikel"})
    assert [sources_of(app).get(one).wish for one in (1, 2)] == ["Artikel für Klasse 8", "Artikel"]


@pytest.fixture
def llm() -> object:
    with FakeLlm() as fake:
        yield fake


def test_no_topic_without_a_worker(app: FastAPI, anna: TestClient) -> None:
    page = text_of(anna.get("/sources/new").text)
    assert "no worker that could search the internet is connected" in page
    assert "SEARCH_ENABLED" not in page  # that is not what is missing
    assert "internet is connected" in text_of(anna.post("/sources", data=TOPIC).text)


def test_no_topic_without_a_worker_that_searches(
    app: FastAPI, anna: TestClient, ben: TestClient
) -> None:
    ready_worker(workers_of(app))
    for client, words in ((anna, "SEARCH_ENABLED"), (ben, "Tell an admin")):
        page = client.get("/sources/new").text
        assert 'id="topic-missing"' in page
        assert words in text_of(page)
        assert 'name="topic"' not in page
        assert "no connected worker can search the internet" in text_of(page)
    answer = ben.post("/sources", data=TOPIC)
    assert answer.status_code == 409
    assert goals(answer.text)["topic"]
    assert sources_of(app).list_sources() == []


# From the pages on a topic


def test_other_words(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS[:2], allowed=("a.example",))
    page = ben.get(f"/sources/{source_id}").text
    assert 'id="topic-terms" name="terms" type="text" value="climate"' in page
    page = go(ben, ben.post(f"/sources/{source_id}/terms", data={"terms": "wind, weather"}))
    source = sources_of(app).get(source_id)
    assert source.search == SearchOrder(("wind", "weather"), allowed=("a.example",))
    assert source.name == "wind · a.example"  # nobody had typed the old one
    assert "Find pages" in text_of(page)
    assert 'id="topic-terms"' not in page

    app.state.discoveries.cancel(1)
    answer = ben.post(f"/sources/{source_id}/terms", data={"terms": " "})
    assert answer.status_code == 422
    website = add_website(app, database)
    answer = ben.post(f"/sources/{website}/terms", data={"terms": "x"})
    assert answer.headers["location"] == f"/sources/{website}"


def test_the_whole_website_after_all(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_search(app, database, *HITS[:2], allowed=("a.example",))
    page = ben.get(f"/sources/{source_id}").text
    form = re.search(r'<form[^>]*id="topic-whole".*?</form>', page, re.DOTALL)
    assert form
    sent = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form[0]))
    go(ben, ben.post("/sources", data=sent))
    source = sources_of(app).get(source_id + 1)
    assert (source.kind, source.scope) == ("website", "host")
    assert source.start_url == "https://www.a.example/"  # as its first page has it
    # Not with several websites, nor for a search of the whole web.
    several = add_search(app, database, *HITS, allowed=("a.example", "b.example"))
    page = ben.get(f"/sources/{several}").text
    assert 'id="topic-terms"' in page
    assert 'id="topic-whole"' not in page
    assert 'id="topic-terms"' not in ben.get(f"/sources/{add_search(app, database)}").text


def test_other_words_while_a_search_runs(app: FastAPI, ben: TestClient, database: Database) -> None:
    """It has read its words when it began, so new ones would never be searched for."""
    source_id = add_search(app, database, *HITS[:2], allowed=("a.example",))
    path = f"/sources/{source_id}/terms"
    assert ben.post(path, data={"terms": "wind"}).status_code == 303
    assert ben.post(path, data={"terms": "wind"}).status_code == 303  # two clicks
    answer = ben.post(path, data={"terms": "rain"})
    assert answer.status_code == 409
    order = sources_of(app).get(source_id).search
    assert order
    assert order.terms == ("wind",)


def test_the_whole_website_keeps_its_address(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    hits = (
        {"url": "https://blog.good.example/1"},
        {"url": "http://www.good.example:8080/x/1"},
    )
    source_id = add_search(app, database, *hits, allowed=("good.example",))
    page = ben.get(f"/sources/{source_id}").text
    assert 'name="start_url" value="http://www.good.example:8080/"' in page
    nothing = add_search(app, database, allowed=("good.example",))
    page = ben.get(f"/sources/{nothing}").text
    assert 'name="start_url" value="https://good.example/"' in page

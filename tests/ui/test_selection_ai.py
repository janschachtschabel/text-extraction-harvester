"""The language model suggests a selection, from the button to the ticks in the tree. All of it
without a script."""

import re
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from fakes.llm import FakeLlm, Reply, failure
from harvester.accounts.service import AccountService, Language
from harvester.db import Database
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceDraft, note_fit
from harvester.ui.i18n import CATALOGUES
from selection.cases import CASES
from selection.oracle import Oracle, between, user_text
from selection.test_service import verdicts
from ui.conftest import browse, text_of
from ui.judging import card_id, connect, finish, suggest
from ui.source_data import (
    HTMX,
    SITE,
    add_discovery,
    add_update,
    add_website,
    decisions,
    page_ids,
    sources_of,
    ticks,
)
from ui.test_search import add_search, add_searcher


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


def test_nothing_without_profile(
    app: FastAPI, anna: TestClient, ben: TestClient, database: Database
) -> None:
    source_id = add_website(app, database)
    path = f"/sources/{source_id}"
    page = ben.get(path).text
    assert 'id="suggest' not in page
    assert "AI" not in text_of(page)
    page = anna.get(path).text
    assert 'id="suggestion"' not in page
    assert page.count('href="/llm"') == 2  # in the navigation, and this line
    assert CATALOGUES["en"]["suggest.set_up"] in text_of(page)
    # Not where there is nothing to choose from.
    assert "suggestion-setup" not in anna.get(f"/sources/{add_website(app, database, [])}").text
    for client in (anna, ben):
        assert 'id="take-fitting"' not in client.get("/sources/new").text


@pytest.mark.parametrize("language", ["de", "en"])
def test_from_the_button_to_the_ticks(
    app: FastAPI,
    accounts: AccountService,
    anna: TestClient,
    database: Database,
    llm: FakeLlm,
    language: Language,
) -> None:
    connect(app, llm)
    client = browse(app, language=language, token=accounts.log_in("Anna", "correct horse", ""))
    case = CASES["wordpress"]
    wish = case.wishes[0]
    source_id = sources_of(app).create(SourceDraft("website", start_url=case.start_url), 1)
    with database.write() as session:
        sources_of(app).add_found(session, source_id, case.found())
    path, texts = f"/sources/{source_id}", CATALOGUES[language]

    page = client.get(path).text
    assert re.search(rf'id="suggest-wish"[^>]*value="{texts["suggest.usual_wish"]}"', page)
    assert "127.0.0.1" in text_of(page)  # where the titles go

    llm.reply = oracle = Oracle(case, wish)
    page = suggest(app, client, source_id, wish=wish.text)
    proposal_id = card_id(page)
    wanted = {one.url for one in case.pages if one.label in wish.takes}
    shown = f"{len(wanted):,}".replace(",", "." if language == "de" else ",")
    assert re.search(
        rf'proposal-heading"><span class="proposal-of">[^<]+</span> {re.escape(shown)} ', page
    ), text_of(page)
    assert set(decisions(database, source_id).values()) == {"open"}  # nothing has changed yet

    answer = client.post(f"/proposals/{proposal_id}/confirm", data={})
    assert answer.headers["location"] == f"{path}?decided={proposal_id}#suggestion"
    page = client.get(answer.headers["location"]).text
    assert shown in re.findall(r'id="proposal-done">(.*?)<', page)[0]
    now = decisions(database, source_id)
    assert {url for url, one in now.items() if one == "selected"} == wanted
    assert set(ticks(page).values()) >= {"true"}
    assert '<details class="card suggestion"' in page  # it is out of the way now
    assert oracle.calls[0] == "groups"
    assert sources_of(app).get(source_id).wish == wish.text

    # Some pages that do not belong there, by hand; and the way to find them.
    ids = page_ids(database, source_id)
    wrong = [one.url for one in case.pages if one.label not in wish.takes][:4]
    sources_of(app).decide_pages(source_id, [ids[one] for one in wrong], take=True)
    page = suggest(app, client, source_id, among="selected", misfit="")
    proposal_id = card_id(page)
    client.post(f"/proposals/{proposal_id}/confirm", data={})
    now = decisions(database, source_id)
    assert {url for url, one in now.items() if one == "selected"} == wanted


def test_while_it_works(app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm) -> None:
    connect(app, llm)
    source_id = add_website(app, database)
    path = f"/sources/{source_id}"
    wish = "<b>Artikel</b>"
    ben.post(f"{path}/suggest", data={"wish": wish})
    # The second click changes nothing.
    assert ben.post(f"{path}/suggest", data={"wish": "x"}).status_code == 303
    page = ben.post(f"{path}/view", data={"next": path}, headers=HTMX).text
    assert "every 2s" in page
    assert CATALOGUES["en"]["suggest_step.begins"] in page
    assert 'id="suggest-wish"' not in page
    ben.post(f"{path}/suggest/cancel")
    page = ben.get(path).text
    assert "every 2s" not in page
    assert 'id="suggest-wish"' in page
    assert app.state.judgements.latest(source_id).state == "cancelled"
    assert llm.bodies == []
    ben.post(f"{path}/suggest", data={"wish": wish})
    llm.reply = verdicts(articles="take")
    finish(app, source_id)
    page = ben.get(path).text
    assert wish not in page
    assert "&lt;b&gt;Artikel&lt;/b&gt;" in page


def test_it_fails(
    app: FastAPI,
    anna: TestClient,
    ben: TestClient,
    database: Database,
    llm: FakeLlm,
    clock: Clock,
) -> None:
    connect(app, llm)
    source_id = add_website(app, database)
    llm.failures = [failure(401, "invalid_api_key")]
    page = suggest(app, ben, source_id, wish="Artikel")
    texts = CATALOGUES["en"]
    assert texts["ask_error.auth.what"] in page
    assert 'id="suggest-llm"' not in page
    assert 'id="suggest-llm"' in anna.get(f"/sources/{source_id}").text

    # It goes on with the same wish.
    llm.reply = verdicts(articles="take", about="leave")
    page = suggest(app, ben, source_id, goes_on="1")
    assert 'id="suggest-ending"' not in page
    assert "Wanted: Artikel" in text_of(page)
    other = add_website(app, database)
    assert ben.post(f"/sources/{other}/suggest", data={"goes_on": "1"}).status_code == 404

    llm.failures = [failure(401)]
    suggest(app, ben, other, wish="Artikel")
    clock.advance(hours=2)
    assert 'id="suggest-ending"' not in ben.get(f"/sources/{other}").text


def test_no_misfit(app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm) -> None:
    connect(app, llm)
    source_id = add_website(app, database, [FoundPage(f"{SITE}a/gut-{n}", "link") for n in "123"])
    sources_of(app).decide_node(source_id, "school.example/", "", take=True)
    llm.reply = verdicts()
    page = suggest(app, ben, source_id, among="selected", misfit="Termine")
    assert CATALOGUES["en"]["suggest.no_misfit"] in page
    assert "suggest-goes-on" not in page
    assert "Does not belong: Termine" in between(user_text(llm.bodies[0]), "wish")


def test_without_prices(app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm) -> None:
    connect(app, llm, price_input=None, price_cached=None, price_output=None)
    page = ben.get(f"/sources/{add_website(app, database)}").text
    assert "at most 40 requests" in text_of(page)


def test_a_busy_source(app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm) -> None:
    connect(app, llm)
    source_id = add_website(app, database)
    with database.write() as session:
        now = app.state.now()
        session.execute(update(Source).values(removing_at=now))
    answer = ben.post(f"/sources/{source_id}/suggest", data={"wish": "x"})
    assert answer.status_code in (303, 409)


# Search orders


def test_a_search_order_that_takes_what_fits(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, clock: Clock
) -> None:
    connect(app, llm)
    add_searcher(app)
    form = {"terms": "klima", "take": "fitting", "period": "any", "most_new": "50"}
    page = ben.get("/sources/new").text
    assert 'id="take-fitting"' in page
    answer = ben.post("/sources/search", data=form | {"wish": " Arbeitsblätter "})
    source_id = int(answer.headers["location"].rpartition("/")[2])
    source = sources_of(app).get(source_id)
    assert source.search is not None
    assert (source.search.take, source.wish) == ("fitting", "Arbeitsblätter")
    settings = ben.get(f"/sources/{source_id}/settings").text
    assert re.search(r'id="take-fitting"[^>]* checked', settings)
    assert re.search(r'id="wish"[^>]*value="Arbeitsblätter"', settings)
    ben.post(
        f"/sources/{source_id}/settings",
        data=form
        | {"name": "K", "wish": "", "format": "markdown", "mode": "auto"}
        | {"pages_per_minute": "60", "pages_at_once": "5"},
    )
    assert sources_of(app).get(source_id).wish is None


def test_the_button_judges_open_hits(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm
) -> None:
    connect(app, llm)
    hits = [{"url": f"https://hits.example/{one}"} for one in ("gut", "x")]
    source_id = add_search(app, database, *hits)
    path = f"/sources/{source_id}"
    usual = re.search(r'id="suggest-wish"[^>]*value="([^"]*)"', ben.get(path).text)
    assert usual
    llm.reply = verdicts()
    page = suggest(app, ben, source_id, wish=usual[1])
    assert "1 of 2 hits" in text_of(page)
    assert 'name="check_fit"' not in page
    ben.post(f"/proposals/{card_id(page)}/confirm", data={})
    assert set(decisions(database, source_id).values()) == {"selected", "rejected"}
    assert sources_of(app).get(source_id).wish is None  # the terms are no wish


def test_the_page_waits_for_the_model_after_a_search(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, clock: Clock
) -> None:
    connect(app, llm)
    source_id = add_search(app, database, {"url": "https://hits.example/gut"})
    path = f"/sources/{source_id}"
    add_discovery(database, clock, source_id, finished_at=clock())
    assert "every 2s" not in ben.get(path).text
    source = sources_of(app).get(source_id)
    assert source.search is not None
    with database.write() as session:
        stored = source.search.stored() | {"take": "fitting"}
        session.execute(update(Source).values(search=stored))
    assert "every 2s" in ben.get(path).text
    clock.time += timedelta(minutes=1)
    assert "every 2s" not in ben.get(path).text


# What was read and does not fit


def test_a_doubt_is_for_the_user(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    path = f"/sources/{source_id}"
    sources_of(app).decide_node(source_id, "school.example/", "", take=True)
    assert 'value="doubtful"' not in ben.get(path).text
    ids = page_ids(database, source_id)
    first, second = ids[f"{SITE}articles/1"], ids[f"{SITE}articles/2"]
    with database.write() as session:
        note_fit(session, source_id, {first: "Ein <i>Termin</i>", second: ""}, clock())
    page = ben.get(path).text
    assert "2 selected pages may not fit" in text_of(page)
    page = ben.get(f"{path}?show=doubtful").text
    assert "Ein &lt;i&gt;Termin&lt;/i&gt;" in page
    assert ticks(page)["Read Article 1"] == "mixed"
    for name, page_id in (("take", first), ("leave", second)):
        assert f'id="page-{page_id}-{name}" name="{name}" value="{page_id}"' in page
        ben.post(f"{path}/decide", data={name: str(page_id), "next": path})
    now = decisions(database, source_id)
    assert (now[f"{SITE}articles/1"], now[f"{SITE}articles/2"]) == ("selected", "rejected")
    page = ben.get(path).text
    assert "may not fit" not in text_of(page)
    assert 'value="doubtful"' not in page


def test_what_the_choice_of_a_search_costs(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm
) -> None:
    profile_id = connect(app, llm)
    add_searcher(app)
    settings = f"/sources/{add_search(app, database)}/settings"
    for path in ("/sources/new", settings):
        page = text_of(ben.get(path).text)
        assert "at most 0.25 USD per search" in page
        assert "also the hits that are open already" in page
    app.state.llm_profiles.remove(profile_id)
    connect(app, llm, price_input=None, price_cached=None, price_output=None)
    for path in ("/sources/new", settings):
        page = text_of(ben.get(path).text)
        assert "0.25 USD" not in page
        assert "at most 40 requests per search" in page


def test_a_search_whose_hits_the_model_could_not_judge(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, clock: Clock
) -> None:
    """Without an update, which would say it."""
    connect(app, llm)
    hit = {"url": "https://hits.example/gut"}
    source_id = add_search(app, database, hit, take="fitting")
    add_discovery(database, clock, source_id, finished_at=clock())
    llm.reply = lambda _: Reply("garbage")
    finish(app, source_id)
    page = text_of(ben.get(f"/sources/{source_id}").text)
    assert CATALOGUES["en"]["suggest.hits_left"] in page
    assert CATALOGUES["en"]["hits_note.no_answer"] in page


@pytest.mark.parametrize("state", ["cancelled", "failed"])
def test_the_page_does_not_wait_after_a_search_that_was_not_finished(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, clock: Clock, state: str
) -> None:
    connect(app, llm)
    hit = {"url": "https://hits.example/gut"}
    source_id = add_search(app, database, hit, take="fitting")
    add_discovery(database, clock, source_id, finished_at=clock(), state=state)
    assert "every 2s" not in ben.get(f"/sources/{source_id}").text


def test_the_page_does_not_wait_after_the_search_of_an_update(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, clock: Clock
) -> None:
    connect(app, llm)
    hit = {"url": "https://hits.example/gut"}
    source_id = add_search(app, database, hit, take="fitting")
    add_discovery(database, clock, source_id, finished_at=clock())
    search = app.state.discoveries.latest(source_id)
    add_update(database, clock, source_id, state="cancelled", discovery_id=search.id)
    assert "every 2s" not in ben.get(f"/sources/{source_id}").text

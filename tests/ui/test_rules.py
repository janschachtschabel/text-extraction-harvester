"""The page with the rules of a source: where is what, and which words mean what."""

import asyncio
import html
import json
import re
import threading
import time
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from starlette.testclient import TestClient

from conftest import Clock
from fakes import websites
from fakes.llm import FakeLlm
from harvester.db import Database
from harvester.metadata.definition import parse_definition
from harvester.metadata.models import RecordMetadata
from harvester.records.models import Record
from harvester.rules.service import RulesService
from harvester.selection.reading import CannotReadError, RefusedError
from harvester.sources.models import Source
from harvester.sources.service import SourceMetadata
from harvester.ui.i18n import CATALOGUES
from harvester.workers.client import PageResult, Selector
from queue_tools import page_data
from rules.setting import assigning, meaning
from rules.test_service import LEVEL, MATH, OF_SUBJECT, PHYSICS, SUBJECT, SUBJECTS, TITLE
from speed import WAIT
from ui.conftest import browse, text_of
from ui.judging import connect
from ui.source_data import HTMX, add_list, add_records, add_website, compute, sources_of
from ui.test_source_metadata import form_of as metadata_form

WORDS = CATALOGUES["en"]


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def portal(app: FastAPI, ben: TestClient) -> int:
    """A list with the pages of the portal and a set with three fields."""
    source_id = add_list(app, websites.PORTAL, "Portal")
    use_set(app, source_id)
    return source_id


def use_set(app: FastAPI, source_id: int) -> None:
    metadata = app.state.metadata
    metadata.create_vocabulary(SUBJECTS.name, SUBJECTS.entries, key="subjects")
    definition = parse_definition({"fields": [TITLE, SUBJECT, LEVEL]})
    set_id = metadata.create(definition, "Material", "", 1)
    sources_of(app).change_metadata(source_id, SourceMetadata(set_id), 1)


def rules_of(app: FastAPI) -> RulesService:
    service = app.state.rules
    assert isinstance(service, RulesService)
    return service


def finish(app: FastAPI, pages: Mapping[str, str] | None = websites.PORTAL) -> None:
    """What the task in the background does until no job is open. ``pages``: what a worker finds;
    None: there is no worker."""
    service = rules_of(app)

    async def fetch(url: str, _source: Any, _patience: Any, selectors: Any = None) -> Any:
        if pages is None:
            raise CannotReadError
        asked = {name: one.model_dump() for name, one in selectors.items()}
        if websites.refuses(asked):
            raise RefusedError
        if url not in pages:
            return None
        found = {"values": websites.select(pages[url], asked)}
        data = page_data(title=websites.select(pages[url], {"t": H1})["t"][0], structured=found)
        return PageResult.model_validate({"status": "success", "data": data})

    cast(Any, service._reader).fetch = fetch
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(service.start)
    try:
        until = time.monotonic() + WAIT
        while any(
            (view := service.latest(one.source.id, kind)) is not None and view.is_open
            for one in sources_of(app).list_sources()
            for kind in ("places", "words")
        ):
            assert time.monotonic() < until
            time.sleep(0.01)
    finally:
        asyncio.run_coroutine_threadsafe(service.stop(), loop).result(WAIT)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(WAIT)
        loop.close()


H1 = {"css": "h1", "attr": None, "all": True}


def form_of(page: str, name: str) -> dict[str, Any]:
    """What a browser sends for a form as it is."""
    page = page[page.index(f'id="{name}"') :]
    page = page[: page.index("</form>")]
    data: dict[str, Any] = {}
    for tag in re.findall(r"<input\b[^>]*>", page):
        found = {key: html.unescape(text) for key, text in re.findall(r'\b(\w+)="([^"]*)"', tag)}
        if "name" in found and (found.get("type") != "checkbox" or " checked" in tag):
            data.setdefault(found["name"], []).append(found.get("value", ""))
    for key, options in re.findall(
        r'<select\b[^>]*?\bname="([^"]*)".*?>(.*?)</select>', page, re.S
    ):
        chosen = re.search(r'value="([^"]*)" selected', options)
        data.setdefault(html.unescape(key), []).append(html.unescape(chosen[1]) if chosen else "")
    return data


def look(app: FastAPI, client: TestClient, source_id: int, **form: str) -> str:
    """From the button to the page with what was found."""
    path = f"/sources/{source_id}/rules"
    answer = client.post(f"{path}/look", data=form)
    assert (answer.status_code, answer.headers["location"]) == (303, f"{path}#places")
    finish(app)
    return client.get(path).text


def has_read(
    app: FastAPI,
    database: Database,
    clock: Clock,
    source_id: int,
    pages: Mapping[str, str] = websites.PORTAL,
) -> None:
    """The pages were read with the rules that the source has now."""
    add_records(database, clock, source_id, pages)
    selectors = sources_of(app).get(source_id).selectors
    with database.write() as session:
        for record in session.scalars(select(Record).order_by(Record.page_id)):
            html_ = list(pages.values())[record.page_id - 1]
            record.selected_values = websites.select(
                html_, {key: dict(one) for key, one in selectors.items()}
            )
    compute(app)


SELECTORS = {"subject": Selector(css=OF_SUBJECT, all=True)}


# Where is what?


def test_from_the_first_look_to_saved_places(app: FastAPI, ben: TestClient, portal: int) -> None:
    path = f"/sources/{portal}/rules"
    page = ben.get(path).text
    words = text_of(page)
    assert WORDS["rules.places_intro"] in words
    assert WORDS["rules.words"] not in words  # nobody knows them before the pages are read
    assert "https://material.example/1" in page  # the pages can be changed before
    assert 'name="ai"' not in page  # there is none
    assert 'id="places-form"' not in page

    assert ben.post(f"{path}/look", data={}).status_code == 303
    page = ben.get(path).text
    assert "is about to begin" in text_of(page)
    assert 'hx-get="/sources/1/rules/places/live"' in page
    finish(app)
    page = ben.get(path).text
    words = text_of(page)
    assert "This is a suggestion." in words
    # What stands there says it, the selector is small beside it.
    assert "Fach: Mathe · Physik · Deutsch" in words
    assert "Not in a list yet: Mathe, Technik, Informatik" in words
    assert "<code>h1</code>" in page
    assert sources_of(app).get(portal).selectors == {}

    assert WORDS["rules.go_on"] in words
    answer = ben.post(f"{path}/places", data=form_of(page, "places-form") | {"action": "save"})
    # Then the last step, which asks how often to update.
    assert answer.headers["location"] == f"/sources/{portal}/start"
    last = text_of(ben.get(answer.headers["location"]).text)
    assert "How often to update?" in last
    source = sources_of(app).get(portal)
    assert source.rules_on
    assert source.selectors == {
        "title": {"css": "h1", "attr": None, "all": False},
        "subject": {"css": OF_SUBJECT, "attr": None, "all": True},
    }
    page = ben.get(path).text
    assert "This is a suggestion" not in text_of(page)
    assert "pill" not in page[page.index('id="places-form"') : page.index('id="places-save"')]


def test_another_place_from_the_menu_and_an_own_one(
    app: FastAPI, ben: TestClient, portal: int
) -> None:
    path = f"/sources/{portal}/rules"
    form = form_of(look(app, ben, portal), "places-form")
    menu = '["th:-soup-contains(\\"Klassenstufe\\") + td", ""]'
    shown = ben.post(
        f"{path}/places", data=form | {"place/level": menu, "action": "show"}, headers=HTMX
    ).text
    assert "Klasse 6" in shown
    assert f'name="seen" value="{form["seen"][0]}"' in shown
    assert "<html" not in shown

    # What nobody has looked at yet is tried first, also when somebody wants to save it.
    own = form | {"own/level": ".facts a @href", "action": "save"}
    assert ben.post(f"{path}/places", data=own).headers["location"] == f"{path}#places"
    assert sources_of(app).get(portal).selectors == {}
    finish(app)
    page = ben.get(path).text
    assert "/fach/Mathe" in text_of(page)
    assert "<code>.facts a @href</code>" in page
    form = form_of(page, "places-form")
    assert ben.post(f"{path}/places", data=form | {"action": "save"}).status_code == 303
    level = sources_of(app).get(portal).selectors["level"]
    assert level == {"css": ".facts a", "attr": "href", "all": False}


def test_a_selector_that_no_worker_understands_is_not_saved(
    app: FastAPI, ben: TestClient, portal: int
) -> None:
    path = f"/sources/{portal}/rules"
    form = form_of(look(app, ben, portal), "places-form")
    ben.post(f"{path}/places", data=form | {"own/level": "p:has(", "action": "save"})
    finish(app)
    page = ben.get(path).text
    assert WORDS["rules.refused_one"] in text_of(page)
    answer = ben.post(f"{path}/places", data=form_of(page, "places-form") | {"action": "save"})
    assert answer.status_code == 422
    assert "Nothing is saved yet" in text_of(answer.text)
    assert sources_of(app).get(portal).selectors == {}


def test_without_a_worker(app: FastAPI, ben: TestClient, portal: int) -> None:
    path = f"/sources/{portal}/rules"
    ben.post(f"{path}/look", data={})
    finish(app, None)
    assert WORDS["rules_failed.no_worker"] in text_of(ben.get(path).text)
    # Places that are there already can still be changed: nobody can say that they are wrong.
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    form = form_of(ben.get(path).text, "places-form")
    form |= {"own/title": "h2", "action": "save"}
    ben.post(f"{path}/places", data=form)
    finish(app, None)
    form = form_of(ben.get(path).text, "places-form") | {"own/title": "h2", "action": "save"}
    assert ben.post(f"{path}/places", data=form).headers["location"] == f"/sources/{portal}/start"
    assert sources_of(app).get(portal).selectors["title"]["css"] == "h2"


def test_only_what_was_tried_in_vain_is_saved_untried(
    app: FastAPI, ben: TestClient, portal: int
) -> None:
    """And only while there is no worker."""
    path = f"/sources/{portal}/rules"
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)

    def save(css: str) -> str:
        form = form_of(ben.get(path).text, "places-form") | {"own/title": css, "action": "save"}
        return ben.post(f"{path}/places", data=form).headers["location"]

    assert save("h2") == f"{path}#places"
    finish(app, None)
    assert save("h3") == f"{path}#places"  # another one
    finish(app, {})
    assert WORDS["rules_failed.unreadable"] in text_of(ben.get(path).text)
    assert save("h3") == f"{path}#places"
    assert set(sources_of(app).get(portal).selectors) == {"subject"}
    finish(app, None)
    assert save("h3") == f"/sources/{portal}/start"
    assert sources_of(app).get(portal).selectors["title"]["css"] == "h3"


def test_only_pages_of_the_source_and_a_cancel(app: FastAPI, ben: TestClient, portal: int) -> None:
    path = f"/sources/{portal}/rules"
    answer = ben.post(f"{path}/look", data={"urls": "http://169.254.169.254/latest"})
    assert answer.status_code == 422
    assert "not part of the source" in text_of(answer.text)
    assert rules_of(app).latest(portal, "places") is None

    ben.post(f"{path}/look", data={"urls": "https://material.example/2"})
    ben.post(f"{path}/look", data={})  # the second of two clicks
    view = rules_of(app).latest(portal, "places")
    assert view
    assert view.urls == ("https://material.example/2",)
    ben.post(f"{path}/cancel", data={"kind": "places"})
    assert WORDS["rules.places_intro"] in text_of(ben.get(path).text)


def test_ai_matches_the_places(app: FastAPI, ben: TestClient, portal: int, llm: FakeLlm) -> None:
    connect(app, llm, price_input=Decimal(1), price_output=Decimal(5))
    page = ben.get(f"/sources/{portal}/rules").text
    assert "at most" in text_of(page)
    assert re.search(r'id="look-ai"[^>]*checked', page)
    look(app, ben, portal)  # without the tick
    assert not llm.bodies
    assigning(llm, {"Für wen": 'th:-soup-contains("Klassenstufe") + td'})
    page = look(app, ben, portal, ai="on")
    assert "This is a suggestion of the AI." in text_of(page)
    assert "Klasse 6" in text_of(page)
    assert len(llm.bodies) == 1


def test_why_ai_has_not_matched_stays_only_with_the_suggestions(
    app: FastAPI, ben: TestClient, portal: int, llm: FakeLlm
) -> None:
    connect(app, llm)
    llm.key = "another"
    page = look(app, ben, portal, ai="on")
    assert WORDS["rules.ai_failed"] in text_of(page)
    assert "CC BY" not in "".join(re.findall(r"Not in a list yet: [^<]*", page))
    ben.post(
        f"/sources/{portal}/rules/places", data=form_of(page, "places-form") | {"action": "save"}
    )
    assert sources_of(app).get(portal).selectors
    assert WORDS["rules.ai_failed"] not in text_of(ben.get(f"/sources/{portal}/rules").text)


# Which word means what?


def test_words_by_hand(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock
) -> None:
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    path = f"/sources/{portal}/rules"
    page = ben.get(path).text
    assert "Mathe 2 pages" in text_of(page)
    assert 'id="ask-words"' not in page
    for elsewhere in ("metadata", "results"):
        assert "words that are in none of your lists" in text_of(
            ben.get(f"/sources/{portal}/{elsewhere}").text
        )
    assert "Words on 3 pages are in no list" in text_of(ben.get("/").text)
    assert f'href="/sources/{portal}/rules#words"' in ben.get("/sources?state=needs").text

    form = form_of(page, "words-form")
    assert form["word/subject"] == ["mathe", "informatik", "technik"]
    form |= {"entry/subject": [MATH, "", ""], "drop/subject": "technik", "action": "save"}
    answer = ben.post(f"{path}/words", data=form)
    assert answer.headers["location"] == f"{path}?note=words#words"
    assert sources_of(app).get(portal).value_map == {"subject": {"mathe": MATH, "technik": None}}
    compute(app)
    page = ben.get(path).text
    assert "Informatik 1 page" in text_of(page)
    assert "Mathe 2 pages" not in text_of(page)
    assert "mathe → Mathematik" in text_of(page)
    assert "technik → is left out" in text_of(page)

    ben.post(f"{path}/words", data=form_of(page, "words-form") | {"action": "drop_rest"})
    compute(app)
    assert WORDS["rules.words_none"] in text_of(ben.get(path).text)
    # One decision taken back: the word is open again.
    seen = form_of(ben.get(path).text, "decided-1")["seen"]
    ben.post(f"{path}/words", data={"seen": seen, "forget": "subject mathe"})
    compute(app)
    assert "Mathe 2 pages" in text_of(ben.get(path).text)


def test_words_with_ai(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock, llm: FakeLlm
) -> None:
    connect(app, llm)
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    path = f"/sources/{portal}/rules"
    assert 'id="ask-words"' in ben.get(path).text
    meaning(llm, {"Mathe": "Mathematik", "Technik": "Physik"})
    assert ben.post(f"{path}/ask-words").headers["location"] == f"{path}#words"
    finish(app)
    page = ben.get(path).text
    assert WORDS["rules.words_draft"] in text_of(page)
    assert 'id="ask-words"' not in page  # each word is paid once
    assert sources_of(app).get(portal).value_map == {}
    form = form_of(page, "words-form")
    assert form["entry/subject"] == [MATH, "", PHYSICS]
    ben.post(f"{path}/words", data=form | {"action": "save"})
    assert sources_of(app).get(portal).value_map == {"subject": {"mathe": MATH, "technik": PHYSICS}}


def test_ai_that_fails_says_why(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock, llm: FakeLlm
) -> None:
    connect(app, llm)
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    llm.key = "another"
    ben.post(f"/sources/{portal}/rules/ask-words")
    finish(app)
    page = ben.get(f"/sources/{portal}/rules").text
    assert WORDS["ask_error.auth.what"] in text_of(page)
    assert 'id="ask-words"' in page


def test_what_is_no_entry_is_said_at_its_word(
    app: FastAPI,
    ben: TestClient,
    portal: int,
    database: Database,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("harvester.ui.rule_rows._MOST_MENU", 1)  # one types the entry
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    path = f"/sources/{portal}/rules"
    page = ben.get(path).text
    assert '<option value="Mathematik">' in page
    form = form_of(page, "words-form") | {"entry/subject": ["Mathematik", "Quatsch", ""]}
    answer = ben.post(f"{path}/words", data=form | {"action": "save"})
    assert answer.status_code == 422
    assert 'value="Quatsch"' in answer.text
    assert 'value="Mathematik" list=' in answer.text  # and what was right is still there
    assert sources_of(app).get(portal).value_map == {}


def test_a_word_of_an_open_list_is_a_value(app: FastAPI, ben: TestClient, portal: int) -> None:
    metadata = app.state.metadata
    (view,) = [one for one in metadata.list_vocabularies() if one.vocabulary.key == "subjects"]
    known = view.vocabulary
    metadata.save_vocabulary(
        view.id, known.name, known.entries, closed=False, expected_edits=view.edits
    )
    page = text_of(look(app, ben, portal))
    assert "Not in a list yet" not in page


def test_an_entry_that_was_deleted_is_said_to_be_gone(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock
) -> None:
    gone = "https://example.org/gone"
    sources_of(app).change_rules(
        portal, 1, selectors=SELECTORS, value_map={"subject": {"mathe": gone, "technik": None}}
    )
    has_read(app, database, clock, portal)
    page = text_of(ben.get(f"/sources/{portal}/rules").text)
    assert "Mathe 2 pages" in page
    assert f"mathe → {WORDS['rules.entry_gone']}" in page
    assert "technik → is left out" in page


def test_words_of_older_results_are_collected_by_a_click(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock
) -> None:
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    with database.write() as session:
        session.execute(update(RecordMetadata).values(words=None))
    path = f"/sources/{portal}/rules"
    page = text_of(ben.get(path).text)
    assert "4 older results" in page
    assert WORDS["rules.words_none"] not in page  # nobody knows yet
    ben.post(f"{path}/collect")
    assert "4 results are being computed" in text_of(ben.get(path).text)
    compute(app)
    page = text_of(ben.get(path).text)
    assert "older results" not in page
    assert "Mathe 2 pages" in page


# Others at the same time, and who may do it


def test_two_editors(app: FastAPI, ben: TestClient, anna: TestClient, portal: int) -> None:
    path = f"/sources/{portal}/rules"
    look(app, ben, portal)
    mine, theirs = (form_of(one.get(path).text, "places-form") for one in (ben, anna))
    save = {"action": "save"}
    assert anna.post(f"{path}/places", data=theirs | {"place/title": ""} | save).status_code == 303
    answer = ben.post(f"{path}/places", data=mine | save)
    assert answer.status_code == 409
    assert "Somebody has changed" in text_of(answer.text)
    assert set(sources_of(app).get(portal).selectors) == {"subject"}
    # Whoever has read this and saves again means it.
    again = form_of(answer.text, "places-form")
    assert again["place/title"] == mine["place/title"]
    assert ben.post(f"{path}/places", data=again | save).status_code == 303
    assert set(sources_of(app).get(portal).selectors) == {"title", "subject"}


def test_only_admins_change_a_source_with_an_agreement(
    app: FastAPI, anna: TestClient, ben: TestClient, database: Database
) -> None:
    source_id = add_website(app, database, contract=True, contract_note="By mail")
    use_set(app, source_id)
    sources_of(app).change_rules(source_id, 1, selectors=SELECTORS)
    path = f"/sources/{source_id}/rules"
    page = ben.get(path).text
    assert "Only admins" in text_of(page)
    assert "Klassenstufe" not in page
    assert "<form" not in page[page.index('id="places"') : page.index("</main>")]
    for part in ("look", "places", "words", "ask-words", "collect", "cancel", "upload"):
        assert ben.post(f"{path}/{part}", data={"action": "save"}).status_code == 403
    assert anna.post(f"{path}/look", data={}).status_code == 303
    assert browse(app).get(path).status_code == 303


# As a file


def test_out_and_in_again(
    app: FastAPI, ben: TestClient, portal: int, database: Database, clock: Clock
) -> None:
    value_map = {"subject": {"mathe": MATH, "technik": None}}
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS, value_map=value_map)
    answer = ben.get(f"/sources/{portal}/rules.json")
    assert "attachment" in answer.headers["content-disposition"]
    data = answer.json()
    assert data["format"] == "harvester-rules"

    sources_of(app).change_rules(portal, 1, selectors={}, value_map={"subject": {"mathe": None}})
    data["selectors"]["foreign"] = {"css": "h1", "attr": None, "all": False}
    data["value_map"]["subject"]["kunst"] = "https://example.org/no-entry"
    data["value_map"]["foreign"] = {"a": "b"}
    path = f"/sources/{portal}/rules"
    file = {"file": ("rules.json", json.dumps(data).encode(), "application/json")}
    assert ben.post(f"{path}/upload", files=file).headers["location"] == f"{path}#places"
    source = sources_of(app).get(portal)
    # What somebody has decided here goes before the file, and the places wait for a user.
    assert source.value_map == {"subject": {"mathe": None, "technik": None}}
    assert source.selectors == {}
    finish(app)
    page = ben.get(path).text
    assert "This is a suggestion." in text_of(page)
    ben.post(f"{path}/places", data=form_of(page, "places-form") | {"action": "save"})
    assert set(sources_of(app).get(portal).selectors) == {"subject"}

    for wrong in (b"", b"[]", b"{}", b'{"format": "harvester-rules", "version": 1}', b"\xff"):
        file = {"file": ("rules.json", wrong, "application/json")}
        answer = ben.post(f"{path}/upload", files=file)
        assert answer.status_code == 422
        assert WORDS["rules.no_file"] in text_of(answer.text)


# From the metadata of the source


def test_the_choice_where_values_come_from(app: FastAPI, ben: TestClient, portal: int) -> None:
    path = f"/sources/{portal}/metadata"
    page = ben.get(path).text
    assert re.search(r'id="way-page"[^>]*checked', page)
    assert 'id="way-ai"' not in page  # there is none
    form = metadata_form(page) | {"way": "rules", "action": "save"}
    assert ben.post(path, data=form).headers["location"] == f"/sources/{portal}/rules"
    assert sources_of(app).get(portal).rules_on
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    page = ben.get(path).text
    assert re.search(r'id="way-rules"[^>]*checked', page)
    assert "See and change 1 place" in text_of(page)
    # Another choice keeps the places for later, but does not use them.
    form = metadata_form(page) | {"way": "page", "action": "save"}
    assert ben.post(path, data=form).status_code == 303
    source = sources_of(app).get(portal)
    assert (source.rules_on, set(source.selectors)) == (False, {"subject"})


def test_ai_beside_the_rules_needs_a_tick(
    app: FastAPI, ben: TestClient, portal: int, llm: FakeLlm
) -> None:
    profile = connect(app, llm, price_input=Decimal(1), price_output=Decimal(5))
    app.state.llm_profiles.use_for(profile, "metadata")
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    path = f"/sources/{portal}/metadata"
    for way, tick, is_on, uses_ai in (
        *(("rules", {}, True, False), ("rules", {"llm": "on"}, True, True)),
        *(("ai", {}, False, True), ("page", {"llm": "on"}, False, False)),
    ):
        form = metadata_form(ben.get(path).text)
        form.pop("llm", None)
        assert ben.post(path, data=form | {"way": way} | tick).status_code == 303
        source = sources_of(app).get(portal)
        assert (source.rules_on, source.llm_enabled) == (is_on, uses_ai), way


def test_in_german(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, portal: int
) -> None:
    has_read(app, database, clock, portal)
    token = ben.cookies.get("harvester_session")
    german = browse(app, language="de", token=token)
    page = text_of(german.get(f"/sources/{portal}/rules").text)
    assert "Wo steht was?" in page
    assert "Welche Wörter bedeuten was?" in page


# With orders, and with sources of which only the texts are wanted


def test_only_the_texts_has_no_rules_and_no_news(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, portal: int
) -> None:
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    path = f"/sources/{portal}"
    assert 'id="rules-words"' in ben.get(f"{path}/metadata").text
    form = metadata_form(ben.get(f"{path}/metadata").text) | {"wanted": "no", "action": "save"}
    assert ben.post(f"{path}/metadata", data=form).status_code == 303
    assert ben.get(f"{path}/rules").headers["location"] == f"{path}/metadata"
    for one in ("/", "/sources", f"{path}/metadata", f"{path}/results", f"{path}/runs"):
        page = ben.get(one).text
        assert f"{path}/rules#" not in page, one
        assert 'id="read-again"' not in page, one
    # The rules are still there for whoever wants metadata again.
    page = ben.get(f"{path}/metadata").text
    assert re.search(r'id="way-rules"[^>]*checked', page)
    form = metadata_form(page) | {"wanted": "yes", "action": "save"}
    assert ben.post(f"{path}/metadata", data=form).status_code == 303
    source = sources_of(app).get(portal)
    assert (source.with_metadata, source.rules_on, set(source.selectors)) == (
        *(True, True),
        {"subject"},
    )


def test_an_order_with_rules_from_the_file_to_a_source(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, portal: int
) -> None:
    """The way through the pages: with metadata, by rules, read, and then kept up to date."""
    csv = "url\n" + "\n".join(websites.PORTAL)
    answer = ben.post("/orders", data={"metadata": "yes"}, files={"file": ("a.csv", csv.encode())})
    path = answer.headers["location"].partition("/metadata")[0]
    order = int(path.rpartition("/")[2])
    set_id = sources_of(app).get(portal).metadata_set_id
    form = metadata_form(ben.get(f"{path}/metadata?set={set_id}").text)
    form |= {"wanted": "yes", "way": "rules", "action": "save"}
    assert ben.post(f"{path}/metadata", data=form).headers["location"] == f"{path}/rules"
    page = look(app, ben, order)
    form = form_of(page, "places-form") | {"action": "save"}
    assert ben.post(f"{path}/rules/places", data=form).headers["location"] == f"{path}/start"
    assert "How often to update?" not in text_of(ben.get(f"{path}/start").text)
    assert sources_of(app).get(order).is_order

    ben.post(f"{path}/keep", data={"every": "weekly", "at": "06:00", "weekday": "0"})
    source = sources_of(app).get(order)
    assert (source.is_order, source.rules_on, source.schedule) == (False, True, "weekly")
    assert "subject" in source.selectors
    assert 'id="to-rules"' in ben.get(f"{path}/metadata").text


def test_an_order_whose_words_nobody_knows_waits_among_the_orders(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, portal: int
) -> None:
    sources_of(app).change_rules(portal, 1, selectors=SELECTORS)
    has_read(app, database, clock, portal)
    link = f'href="/sources/{portal}/rules#words"'
    needs = {one: ben.get(f"{one}?state=needs").text for one in ("/sources", "/orders")}
    assert [link in page for page in needs.values()] == [True, False]
    with database.write() as session:
        session.execute(update(Source).values(purpose="once", schedule="never"))
    needs = {one: ben.get(f"{one}?state=needs").text for one in ("/sources", "/orders")}
    assert [link in page for page in needs.values()] == [False, True]
    assert link in ben.get("/").text

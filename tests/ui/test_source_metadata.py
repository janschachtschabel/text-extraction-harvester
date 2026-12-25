"""Step 3 of a new source and the tab "Metadata": which set, and what comes from where."""

import re
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.metadata.service import MetadataService
from harvester.queue.dispatcher import NoWorkerError
from harvester.records.models import Record
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata
from harvester.ui.i18n import CATALOGUES
from harvester.workers.client import Selector
from harvester.workers.errors import WorkerError
from queue_tools import ready_worker
from ui.conftest import browse, error_at, text_of
from ui.source_data import HTMX, SITE, StubDispatcher, add_records, add_website, sources_of

URLS = [f"{SITE}articles/{n}" for n in range(1, 4)]
SUBJECT = "http://w3id.org/openeduhub/vocabs/discipline/380"  # Mathematik


@pytest.fixture
def sets(app: FastAPI) -> dict[str, int]:
    """The ids of the templates."""
    service: MetadataService = app.state.metadata
    return {one.builtin_key or "": one.id for one in service.list_sets()}


@pytest.fixture
def new(app: FastAPI, sets: dict[str, int]) -> int:
    """A list with four columns, of which nothing has been read."""
    source_id = sources_of(app).create(SourceDraft("list", name="Links"), 1)
    extra = {"Titel": "Brüche", "ccm:taxonid": "Mathe", "Notiz": "gut"}
    pages = [FoundPage(url, "file", "Brüche", extra=extra) for url in URLS]
    sources_of(app).replace_list(source_id, pages, 1)
    return source_id


@pytest.fixture
def old(app: FastAPI, database: Database, clock: Clock, sets: dict[str, int]) -> int:
    """A website of which pages have been read."""
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    sources_of(app).start_run(source_id, 1, only_unread=True)
    add_records(database, clock, source_id, URLS)
    return source_id


def form_of(page: str) -> dict[str, Any]:
    """What a browser sends for the form as it is."""
    page = page[page.index('id="metadata-form"') :]
    page = page[: page.index("</form>")]
    data: dict[str, Any] = {}
    for tag in re.findall(r"<input\b[^>]*>", page):
        name = re.search(r'\bname="([^"]*)"', tag)
        value = re.search(r'\bvalue="([^"]*)"', tag)
        ticked = " checked" in tag or ('type="radio"' not in tag and 'type="checkbox"' not in tag)
        if name and ticked:
            data.setdefault(name[1], []).append(value[1] if value else "")
    for name, options in re.findall(
        r'<select\b[^>]*\bname="([^"]*)".*?>(.*?)</select>', page, re.DOTALL
    ):
        chosen = re.search(r'value="([^"]*)" selected', options)
        data.setdefault(name, []).append(chosen[1] if chosen else "")
    return data


def test_the_way_to_a_new_source(
    ben: TestClient, app: FastAPI, new: int, sets: dict[str, int]
) -> None:
    base = f"/sources/{new}"
    page = ben.get(base).text
    assert f'href="{base}/metadata">Continue with 3 pages' in page

    page = ben.get(f"{base}/metadata").text
    words = text_of(page)
    assert "3 Metadata" in words
    assert re.search(r'aria-current="step"><span class="step-number">3', page)
    assert 'id="tab-metadata"' not in page
    assert re.search(r'type="radio"[^>]*checked[^>]*>\s*<div[^>]*><label[^>]*>WLO Basic<', page)
    assert "This set only takes what the pages say themselves" not in words
    for section in ("columns", "fixed", "selectors"):  # all of it can stay folded
        assert re.search(rf'<details class="fold" id="{section}">', page)

    # Columns with the name of a field are proposed.
    assert "2 of 3 assigned" in words
    answer = ben.post(f"{base}/metadata", data=form_of(page) | {"action": "save"})
    assert answer.headers["location"] == f"{base}/start"
    source = sources_of(app).get(new)
    assert source.metadata_set_id == sets["wlo_base"]
    assert not source.llm_enabled
    assert source.import_map == {"Titel": "cclom:title", "ccm:taxonid": "ccm:taxonid"}

    page = ben.get(f"{base}/start").text
    assert re.search(r'aria-current="step"><span class="step-number">4', page)
    assert f'href="{base}/metadata"' in page


def test_nothing_is_chosen_yet(
    ben: TestClient, app: FastAPI, database: Database, sets: Any
) -> None:
    """The set can be chosen before the pages."""
    source_id = add_website(app, database)
    base = f"/sources/{source_id}"
    answer = ben.get(f"{base}/metadata")
    assert answer.status_code == 200
    form = form_of(answer.text) | {"set": [str(sets["wlo_base"])], "action": "save"}
    answer = ben.post(f"{base}/metadata", data=form)
    assert answer.headers["location"] == f"{base}?note=choose"
    assert sources_of(app).get(source_id).metadata_set_id == sets["wlo_base"]
    words = "Saved. Choose which pages are read."
    assert words in text_of(ben.get(f"{base}?note=choose").text)
    assert words not in text_of(ben.get(base).text)


def test_another_set_brings_its_fields(
    ben: TestClient, app: FastAPI, new: int, sets: dict[str, int]
) -> None:
    sources_of(app).change_metadata(new, SourceMetadata(), 1)
    path = f"/sources/{new}/metadata"
    form = form_of(ben.get(path).text) | {"set": [str(sets["wlo_base"])]}
    part = ben.post(path, data=form | {"action": "show"}, headers=HTMX).text
    assert "<html" not in part
    assert "2 of 3 assigned" in text_of(part)  # the subject, too
    assert sources_of(app).get(new).metadata_set_id is None

    # Without a script the button "Continue" is enough.
    assert ben.post(path, data=form | {"action": "save"}).status_code == 303
    source = sources_of(app).get(new)
    assert source.metadata_set_id == sets["wlo_base"]
    assert source.import_map == {"Titel": "cclom:title", "ccm:taxonid": "ccm:taxonid"}


def test_types_of_content(ben: TestClient, app: FastAPI, new: int, sets: dict[str, int]) -> None:
    path = f"/sources/{new}/metadata"
    form = form_of(ben.get(path).text) | {"set": [str(sets["wlo_full"])]}
    page = ben.post(path, data=form | {"action": "show"}).text
    assert "Different from page to page" in text_of(page)
    before = page.split('id="new_fixed"')[1].split("</select>")[0]
    assert "ccm:oeh_extendedType" in before
    form = form_of(page) | {"extension": "event", "action": "show"}
    page = ben.post(path, data=form).text
    fields = page.split('id="new_fixed"')[1].split("</select>")[0]
    assert "ccm:oeh_extendedType" not in fields  # the choice has settled it
    assert fields.count("<option") > before.count("<option")
    ben.post(path, data=form_of(page) | {"action": "save"})
    assert sources_of(app).get(new).extension == "event"


def test_a_value_for_all_pages(
    ben: TestClient, app: FastAPI, old: int, sets: dict[str, int]
) -> None:
    sources_of(app).change_metadata(old, SourceMetadata(sets["wlo_base"]), 1)
    path = f"/sources/{old}/metadata"
    page = ben.get(path).text
    assert 'id="tab-metadata"' in page
    assert "steps" not in page

    def add(page: str, key: str) -> str:
        form = form_of(page) | {"new_fixed": key, "action": "add_fixed"}
        return ben.post(path, data=form).text

    page = add(page, "schema:datePublished")
    page = add(page, "ccm:taxonid")
    assert '<details class="fold" id="fixed" open>' in page
    form = form_of(page)
    assert form["fixed_field"] == ["schema:datePublished", "ccm:taxonid"]

    wrong = form | {"fixed/schema:datePublished": "soon", "action": "save"}
    answer = ben.post(path, data=wrong)
    assert answer.status_code == 422
    assert "“soon” is no date" in error_at(answer.text, "fixed/schema:datePublished")

    right = form | {"fixed/schema:datePublished": "24.12.2026", "fixed/ccm:taxonid": [SUBJECT, ""]}
    answer = ben.post(path, data=right | {"action": "save"})
    assert answer.headers["location"] == f"{path}?saved=1"
    known = {"schema:datePublished": "2026-12-24", "ccm:taxonid": [SUBJECT]}
    assert sources_of(app).get(old).fixed_values == known
    page = ben.get(f"{path}?saved=1").text
    assert "Saved" in text_of(page)
    assert re.search(r'name="fixed/ccm:taxonid" type="text" value="Mathematics"', page)

    page = ben.post(path, data=form_of(page) | {"action": "drop_fixed:ccm:taxonid"}).text
    ben.post(path, data=form_of(page) | {"action": "save"})
    assert sources_of(app).get(old).fixed_values == {"schema:datePublished": "2026-12-24"}


def test_two_users_at_the_metadata_of_a_source(
    app: FastAPI, anna: TestClient, ben: TestClient, old: int, sets: dict[str, int]
) -> None:
    """The second one hears of the first, whatever buttons were used in between."""
    path = f"/sources/{old}/metadata"
    sources_of(app).change_metadata(old, SourceMetadata(sets["wlo_base"]), 1)
    page = ben.get(path).text
    adding = {"new_fixed": "hv:short_title", "action": "add_fixed"}
    form = form_of(anna.get(path).text) | {"fixed_field": "cm:author", "fixed/cm:author": "Ada"}
    for _ in range(2):  # clicks
        assert anna.post(path, data=form | {"action": "save"}).status_code == 303
    stored = sources_of(app).get(old)
    assert stored.fixed_values == {"cm:author": ["Ada"]}

    part = ben.post(path, data=form_of(page) | adding, headers=HTMX).text
    assert 'name="seen"' not in part  # that of the page counts
    page = ben.post(path, data=form_of(page) | adding).text  # without a script
    mine = form_of(page) | {"fixed/hv:short_title": "Mine", "action": "save"}
    answer = ben.post(path, data=mine)
    assert answer.status_code == 409
    assert "Somebody has changed the set or the metadata" in text_of(answer.text)
    assert 'value="Mine"' in answer.text
    assert sources_of(app).get(old) == stored
    # Whoever has read this and saves again means it.
    assert ben.post(path, data=form_of(answer.text) | {"action": "save"}).status_code == 303
    assert sources_of(app).get(old).fixed_values == {"hv:short_title": "Mine"}


def test_a_field_that_is_switched_off_meanwhile(
    app: FastAPI, ben: TestClient, old: int, sets: dict[str, int]
) -> None:
    service: MetadataService = app.state.metadata
    own = service.copy(sets["wlo_base"], "Own", 1)
    chosen = SourceMetadata(own, fixed_values={"cm:author": ["Ada"]})
    sources_of(app).change_metadata(old, chosen, 1)
    path = f"/sources/{old}/metadata"
    form = form_of(ben.get(path).text) | {"action": "save"}
    view = service.get_set(own)
    fields = tuple(
        one.model_copy(update={"active": one.key != "cm:author"}) for one in view.definition.fields
    )
    definition = view.definition.model_copy(update={"fields": fields})
    service.save(own, definition, "Own", "", expected_edits=view.edits)
    assert ben.post(path, data=form).status_code == 409
    assert sources_of(app).get(old).fixed_values == {"cm:author": ["Ada"]}


def test_a_place_goes_before_what_the_page_says(
    ben: TestClient, app: FastAPI, old: int, sets: dict[str, int]
) -> None:
    sources_of(app).change_metadata(old, SourceMetadata(sets["wlo_base"]), 1)
    path = f"/sources/{old}/metadata"
    hint = CATALOGUES["en"]["selector.beats_page"]
    page = ben.get(path).text
    assert hint not in text_of(page)
    for key, says in (("cclom:title", True), ("hv:short_title", False)):  # no page has this one
        data = form_of(page) | {"new_selector": key, "action": "add_selector"}
        assert (hint in text_of(ben.post(path, data=data).text)) is says


def test_more_places_than_a_worker_takes(ben: TestClient, app: FastAPI, old: int) -> None:
    keys = [f"f{number}" for number in range(51)]
    fields = [{"key": key, "label": {"de": key}, "type": "text"} for key in keys]
    many = app.state.metadata.create(parse_definition({"fields": fields}), "Many", "", 1)
    sources_of(app).change_metadata(old, SourceMetadata(many), 1)
    app.state.dispatcher = StubDispatcher()
    path = f"/sources/{old}/metadata"
    page = ben.get(path).text
    form = form_of(page) | {"selector_field": keys} | {f"css/{key}": "h1" for key in keys}
    page = ben.post(path, data=form | {"action": "test", "test_url": URLS[0]}).text
    assert CATALOGUES["en"]["metadata_input.too_many_selectors"] in text_of(page)


def test_the_first_page_for_the_test_was_read_as_html(
    ben: TestClient, app: FastAPI, database: Database, old: int, sets: dict[str, int]
) -> None:
    """In a document no selector finds anything."""
    sources_of(app).change_metadata(old, SourceMetadata(sets["wlo_base"]), 1)

    def first() -> str:
        return sources_of(app).page_to_try(old) or ""

    assert first() == SITE  # nobody knows yet what the others are
    with database.write() as session:
        session.execute(update(Record).values(content_type="text/html; charset=utf-8"))
    assert first() == URLS[0]
    with database.write() as session:
        records = session.scalars(select(Record).order_by(Record.page_id)).all()
        records[0].content_type = "application/pdf"
    assert first() == URLS[1]
    path = f"/sources/{old}/metadata"
    form = form_of(ben.get(path).text) | {"new_selector": "cm:author", "action": "add_selector"}
    assert f'value="{URLS[1]}"' in ben.post(path, data=form).text
    with database.write() as session:
        session.execute(update(Record).values(content_type="application/pdf"))
    assert first() == SITE


def test_a_place_on_the_page(ben: TestClient, app: FastAPI, old: int, sets: dict[str, int]) -> None:
    sources_of(app).change_metadata(old, SourceMetadata(sets["wlo_base"]), 1)
    stub = app.state.dispatcher = StubDispatcher(f1="Mathe LK", f2=["Ada", "Emmy"])
    path = f"/sources/{old}/metadata"
    page = ben.get(path).text
    seen = form_of(page)["seen"][0]
    for key in ("ccm:taxonid", "cm:author"):
        form = form_of(page) | {"new_selector": key, "action": "add_selector"}
        page = ben.post(path, data=form, headers=HTMX).text
        rest = f'<input name="set" value="{sets["wlo_base"]}"><input name="seen" value="{seen}">'
        page = f'id="metadata-form"{rest}{page}</form>'
    form = form_of(page)
    form |= {"css/ccm:taxonid": ".subject", "css/cm:author": ".by", "all/cm:author": "on"}

    assert "does not belong to the source" in text_of(
        ben.post(path, data=form | {"action": "test", "test_url": "https://other.example/"}).text
    )
    assert not stub.asked
    page = ben.post(path, data=form | {"action": "test", "test_url": URLS[0]}, headers=HTMX).text
    words = text_of(page)
    assert "Found: Mathe LK" in words
    assert "This does not fit into the field: Mathe LK" in words
    assert "Found: Ada Emmy" in words
    ((url, options),) = stub.asked
    assert url == URLS[0]
    assert stub.needs[-1].workers is None
    assert options.selectors == {
        "f1": Selector(css=".subject"),
        "f2": Selector(css=".by", all=True),
    }
    assert sources_of(app).get(old).selectors == {}

    stub.values = {}
    chosen = ready_worker(app.state.workers).id
    sources_of(app).set_workers(old, [chosen])
    test = form | {"action": "test", "test_url": URLS[0]}
    assert "Nothing was found here" in ben.post(path, data=test).text
    assert stub.needs[-1].workers == frozenset({chosen})
    for error, text in (
        (NoWorkerError("no_worker"), CATALOGUES["en"]["wait.no_worker"]),
        (TimeoutError(), "took too long"),
        (WorkerError("unreachable"), "did not answer"),
        (WorkerError("refused"), "does not understand"),
    ):
        stub.error = error
        answer = ben.post(path, data=test, headers=HTMX)
        assert answer.status_code == 200
        assert text in text_of(answer.text)

    # A selector that would break every reading is not saved; without a worker it is.
    answer = ben.post(path, data=form | {"action": "save"})
    assert answer.status_code == 422
    assert "does not understand" in text_of(answer.text)
    assert sources_of(app).get(old).selectors == {}
    stub.error = NoWorkerError("no_worker")
    assert ben.post(path, data=form | {"action": "save"}).status_code == 303
    assert sources_of(app).get(old).selectors == {
        "ccm:taxonid": {"css": ".subject", "attr": None, "all": False},
        "cm:author": {"css": ".by", "attr": None, "all": True},
    }
    stub.error, stub.status = None, "failed"
    assert CATALOGUES["en"]["error.not_found.what"] in text_of(ben.post(path, data=test).text)

    page = ben.get(path).text
    assert "3 pages have to be read again" in text_of(page)
    assert f'href="/sources/{old}/start?which=all"' in page
    too_long = form | {"css/cm:author": "a" * 501, "action": "save"}
    assert "at most 500" in error_at(ben.post(path, data=too_long).text, "css/cm:author")


def test_only_admins_change_a_source_with_an_agreement(
    app: FastAPI, anna: TestClient, ben: TestClient, database: Database, sets: dict[str, int]
) -> None:
    source_id = add_website(app, database, contract=True, contract_note="By mail")
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    path = f"/sources/{source_id}/metadata"
    page = ben.get(path).text
    assert "Only admins" in text_of(page)
    assert 'id="metadata-form"' not in page
    assert f'href="/sources/{source_id}/start"' in page
    form = {"set": str(sets["wlo_base"]), "action": "save"}
    form["seen"] = sources_of(app).metadata_mark(source_id)
    assert ben.post(path, data=form).status_code == 403
    assert anna.post(path, data=form).status_code == 303


def test_what_is_no_form_of_ours(ben: TestClient, app: FastAPI, new: int) -> None:
    path = f"/sources/{new}/metadata"
    forms: list[dict[str, str]] = [{}, {"set": "x"}, {"set": "999"}]
    for form in forms:
        assert ben.post(path, data=form).status_code == 422
    form = form_of(ben.get(path).text) | {"column_field": ["no:such", "", ""], "extension": "no"}
    assert ben.post(path, data=form | {"action": "save"}).status_code == 303
    assert sources_of(app).get(new).import_map == {}
    for action in ("add_fixed", "add_selector", "drop_fixed:x", "drop_selector:x", "test"):
        assert ben.post(path, data=form | {"action": action}).status_code == 200
    assert ben.get("/sources/99/metadata").status_code == 404


def test_in_german(app: FastAPI, ben: TestClient, new: int) -> None:
    token = ben.cookies.get("harvester_session")
    page = text_of(browse(app, language="de", token=token).get(f"/sources/{new}/metadata").text)
    assert "Was willst du über die Seiten wissen?" in page
    assert "Gleich für alle Seiten" in page


# Many sets


def shown(page: str) -> tuple[list[str], list[str]]:
    """The names of the sets that are in sight, and of those that are folded."""
    part = page[page.index('<fieldset class="field set-choices"') :]
    part = part[: part.index("</fieldset>")]
    first, _, rest = part.partition('<details class="more" id="more-sets">')
    first_names, rest_names = (
        re.findall(r'<label for="set-\d+">([^<]*)', one) for one in (first, rest)
    )
    return first_names, rest_names


def test_the_own_sets_come_first_and_many_are_folded(
    ben: TestClient, app: FastAPI, new: int, sets: dict[str, int]
) -> None:
    service: MetadataService = app.state.metadata
    path = f"/sources/{new}/metadata"
    templates = ["Page data only", "WLO Basic", "WLO Basic with extensions"]
    assert shown(ben.get(path).text) == (templates, [])
    ids = [service.create(SetDefinition(), f"Set {n}", "", 1) for n in range(1, 4)]
    assert shown(ben.get(path).text) == (["Set 1", "Set 2", "Set 3", *templates], [])
    page = ben.get(path).text
    assert re.search(r"WLO Basic</label> <span[^>]*>Default</span>", page)
    assert page.count(">Default</span>") == 1

    ids += [service.create(SetDefinition(), f"Set {n}", "", 1) for n in range(4, 7)]
    page = ben.get(path).text
    first = ["Set 1", "Set 2", "Set 3", "Set 4"]
    rest = ["Set 5", "Set 6", "Page data only", "WLO Basic with extensions"]
    assert shown(page) == ([*first, "WLO Basic"], rest)
    assert "4 more sets" in text_of(page)
    # What is chosen without a script is in sight, too.
    page = ben.post(path, data=form_of(page) | {"set": str(ids[5]), "action": "show"}).text
    assert shown(page)[0] == [*first, "Set 6", "WLO Basic"]


def test_a_source_keeps_a_hidden_template(
    ben: TestClient, app: FastAPI, old: int, new: int, sets: dict[str, int]
) -> None:
    full = sets["wlo_full"]
    sources_of(app).change_metadata(old, SourceMetadata(full), 1)
    app.state.metadata.hide(full, True)
    page = ben.get(f"/sources/{old}/metadata").text
    assert form_of(page)["set"] == [str(full)]
    # It can go back to it, as long as nothing else is saved.
    other = form_of(page) | {"set": str(sets["page_data"]), "action": "show"}
    page = ben.post(f"/sources/{old}/metadata", data=other).text
    assert "WLO Basic with extensions" in shown(page)[0]
    assert "WLO Basic with extensions" not in shown(ben.get(f"/sources/{new}/metadata").text)[0]

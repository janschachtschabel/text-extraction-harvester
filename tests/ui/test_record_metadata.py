"""What is known about a page: its values with their origins, corrections, and the same in the list
of results."""

import re
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.records.models import Record
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceMetadata
from harvester.ui.i18n import CATALOGUES
from harvester.workers.client import Selector
from ui.conftest import browse, error_at, text_of
from ui.source_data import HTMX, SITE, add_records, add_website, compute, sources_of

URLS = [f"{SITE}articles/{n}" for n in range(1, 4)]
MATHS = "http://w3id.org/openeduhub/vocabs/discipline/380"
PAGE = {
    "description": "What it is about",
    "keywords": ["maths", "school"],
    "license": {"id": "CC-BY-4.0", "source": "json-ld", "confidence": "high"},
    "lrmi": {"learningResourceType": "Arbeitsblatt", "educationalLevel": "Klasse 99"},
    "site_name": "<b>School</b>",
}


@pytest.fixture
def wlo(app: FastAPI) -> dict[str, int]:
    return {one.builtin_key or "": one.id for one in app.state.metadata.list_sets()}


@pytest.fixture
def school(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, wlo: dict[str, int]
) -> int:
    """Three pages, of which the first one has a column of a file."""
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    add_records(database, clock, source_id, URLS)
    with database.write() as session:
        session.execute(update(Record).values(page_data=PAGE))
        session.execute(update(Page).where(Page.url == URLS[0]).values(extra={"Fach": "Mathe LK"}))
        session.execute(
            update(Page).where(Page.url == URLS[1]).values(extra={"Fach": "Mathematik"})
        )
    chosen = SourceMetadata(
        wlo["wlo_base"],
        fixed_values={"hv:short_title": "Short"},
        import_map={"Fach": "ccm:taxonid"},
    )
    sources_of(app).change_metadata(source_id, chosen, 1)
    compute(app)
    return source_id


def field(page: str, key: str) -> str:
    """The words at a field."""
    found = re.search(rf'<div id="field-{re.escape(key)}">.*?</dd>', page, re.DOTALL)
    return text_of(found[0]) if found else ""


def test_every_value_says_where_it_comes_from(app: FastAPI, ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}/results/1").text
    assert "Set: WLO Basic, version 1" in text_of(page)
    assert "<b>School" not in page
    assert "every 2s" not in page
    assert field(page, "cclom:general_keyword").startswith("Keywords maths school from the page")
    subject = field(page, "ccm:taxonid")
    assert "Found: “Mathe LK”. The list does not know this." in subject
    assert "Enter a value" in subject
    assert "Short the same for all" in field(page, "hv:short_title")
    assert CATALOGUES["en"]["license_place.json_ld"] in field(page, "ccm:commonlicense_key")
    assert "in the data for learning resources" in field(page, "ccm:oeh_lrt")
    assert "“Klasse 99”" in field(page, "ccm:educationalcontext")
    empty = page[page.index('id="empty-fields"') :]
    assert 'id="field-hv:image_license"' in empty

    page = ben.get(f"/sources/{school}/results/2").text
    assert "Mathematics from your list Column: Fach" in field(page, "ccm:taxonid")

    german = browse(app, language="de", token=ben.cookies["harvester_session"])
    words = field(german.get(f"/sources/{school}/results/2").text, "ccm:taxonid")
    assert "Mathematik aus deiner Liste Spalte: Fach" in words


def test_a_correction(app: FastAPI, ben: TestClient, school: int) -> None:
    path = f"/sources/{school}/results/1"
    page = ben.get(path, params={"edit": "ccm:taxonid"}).text
    assert f'action="{path}/correct#field-ccm%3Ataxonid"' in page
    # A long list is typed into, with its words as suggestions, and needs no script for that.
    assert re.search(r'<input id="value" name="value" type="text"[^>]* list="value-list"', page)
    assert '<option value="Mathematics">' in page[page.index('<datalist id="value-list">') :]
    assert "data-poll" not in page

    wrong = {"key": "cm:author", "value": "x" * 20_000}
    assert ben.post(f"{path}/correct", data=wrong).status_code == 303
    answer = ben.post(f"{path}/correct", data={"key": "ccm:taxonid", "value": "Unsinn"})
    assert answer.status_code == 422
    assert "“Unsinn” is not in the list." in error_at(answer.text, "value")

    answer = ben.post(f"{path}/correct", data={"key": "ccm:taxonid", "value": "Mathematics"})
    assert answer.headers["location"] == f"{path}#field-ccm%3Ataxonid"
    subject = field(ben.get(path).text, "ccm:taxonid")
    assert "Mathematics by hand Ben," in subject
    assert "There was nothing here before." in subject

    ben.post(
        f"{path}/correct", data={"key": "cclom:general_keyword", "value": "maths\r\nfractions"}
    )
    words = field(ben.get(path).text, "cclom:general_keyword")
    assert "maths fractions by hand" in words
    assert "Before: maths, school (from the page)" in words
    ben.post(f"{path}/correct", data={"key": "cclom:general_keyword", "value": ""})
    assert "Stays empty by hand" in field(ben.get(path).text, "cclom:general_keyword")

    answer = ben.post(f"{path}/reset", data={"key": "cclom:general_keyword"})
    assert answer.headers["location"] == f"{path}#field-cclom%3Ageneral_keyword"
    assert "maths school from the page" in field(ben.get(path).text, "cclom:general_keyword")

    assert ben.post(f"{path}/correct", data={"key": "no:such"}).status_code == 422
    for action in ("correct", "reset"):
        assert ben.post(f"/sources/99/results/1/{action}", data={"key": "x"}).status_code == 404


def test_what_a_corrected_licence_leaves(ben: TestClient, school: int) -> None:
    """Nobody has emptied the version, so nobody can take that back."""
    path = f"/sources/{school}/results/1"
    before = field(ben.get(path).text, "ccm:commonlicense_cc_version")
    assert "from the page" in before
    ben.post(f"{path}/correct", data={"key": "ccm:commonlicense_key", "value": "CC_BY_NC"})
    page = ben.get(path).text
    words = field(page, "ccm:commonlicense_cc_version")
    assert "belongs to the earlier licence." in words
    assert "by hand" not in words
    assert "Enter a value" in words
    assert "Take the correction back" in field(page, "ccm:commonlicense_key")
    ben.post(f"{path}/reset", data={"key": "ccm:commonlicense_key"})
    assert field(ben.get(path).text, "ccm:commonlicense_cc_version") == before


def test_another_type_of_content(
    app: FastAPI, ben: TestClient, database: Database, school: int, wlo: dict[str, int]
) -> None:
    """The other fields follow, and a correction without a field stays."""
    sources_of(app).change_metadata(school, SourceMetadata(wlo["wlo_full"]), 1)
    app.state.metadata_runner.recompute(school)
    compute(app)
    path = f"/sources/{school}/results/1"
    page = ben.get(path, params={"edit": "ccm:oeh_extendedType"}).text
    assert "Other fields depend on this one." in text_of(page)
    before = set(re.findall(r'id="field-([^"]+)"', page))
    kind = re.search(r'<option value="([^"]*/event)"', page)
    assert kind
    ben.post(f"{path}/correct", data={"key": "ccm:oeh_extendedType", "value": kind[1]})
    page = ben.get(path).text
    assert "every 2s" in page
    assert "Being computed." in text_of(page)
    compute(app)
    part = ben.get(path, headers=HTMX).text
    assert "<html" not in part
    assert "every 2s" not in part
    assert len(set(re.findall(r'id="field-([^"]+)"', part)) - before) > 5

    # An object is a form of its own.
    definition = app.state.metadata.get_set(wlo["wlo_full"]).definition
    (event,) = [one for one in definition.extensions if one.key == "event"]
    parts = next(one for one in event.fields if one.type == "object" and one.active)
    page = ben.get(path, params={"edit": parts.key}).text
    text = next(one for one in parts.fields if one.type in ("text", "long_text"))
    data = {"key": parts.key, "value/n": "1", f"value/0/{text.key}": "Aula"}
    assert f'name="value/0/{text.key}"' in page
    assert ben.post(f"{path}/correct", data=data).status_code == 303
    assert "Aula by hand" in field(ben.get(path).text, parts.key)

    ben.post(f"{path}/reset", data={"key": "ccm:oeh_extendedType"})
    compute(app)
    words = text_of(ben.get(path).text)
    assert "Corrections without a field" in words
    assert "Aula" in words
    ben.post(f"{path}/reset", data={"key": parts.key})
    assert "Corrections without a field" not in text_of(ben.get(path).text)


def test_columns_and_filters(ben: TestClient, school: int) -> None:
    path = f"/sources/{school}/results"
    page = ben.get(path).text
    # Before somebody chooses, those that say most about a page: as many as there is room for.
    heads = re.findall(
        r'<th role="columnheader" scope="col" class="column-(\d)">([^<]+)</th>', page
    )
    assert heads[:2] == [("1", "Description"), ("2", "Subject")]
    assert '<th role="columnheader" scope="col" class="number column-plain">Words</th>' in page

    query: Any = [("column", "ccm:taxonid"), ("column", ""), ("column", "cclom:general_keyword")]
    page = ben.get(path, params=query).text
    table = page[page.index('<table class="users records') :].partition("</table>")[0]
    assert "Words" not in table
    assert "Mathematics from your list" in text_of(table)
    assert "maths, school from the page" in text_of(table)
    assert "missing" in text_of(table)
    # This browser remembers them.
    assert "Mathematics from your list" in text_of(ben.get(path).text)
    assert "Mathematics from your list" in text_of(ben.get(f"{path}/live", headers=HTMX).text)
    ben.get(path, params=[("column", "")] * 4)
    assert "Mathematics from your list" not in text_of(ben.get(path).text)

    def found(**query: str) -> set[str]:
        page = ben.get(path, params=query).text
        return set(re.findall(r'id="record-(\d+)"', page))

    assert found(missing="ccm:taxonid") == {"1", "3"}
    assert found(origin="import") == {"2"}
    assert found(origin="manual") == set()
    assert found(field="ccm:taxonid", value="mathematics") == {"2"}
    assert found(field="ccm:taxonid", value="Mathe LK") == set()
    assert found(field="no:such", value="x", missing="no:such", origin="x") == {"1", "2", "3"}
    page = ben.get(path, params={"field": "ccm:taxonid", "value": "Mathe LK"}).text
    assert "“Mathe LK” is not in the list of this field" in text_of(page)
    assert "Show all" in text_of(page)
    assert '<option value="Mathematics">' in page
    words = ben.get(f"{path}/words", params={"field": "ccm:taxonid"}, headers=HTMX).text
    assert '<option value="Mathematics">' in words
    assert ben.get(f"{path}/words", params={"field": "x"}, headers=HTMX).text.strip() == ""


def test_other_settings_compute_nothing_by_themselves(
    app: FastAPI, ben: TestClient, database: Database, school: int
) -> None:
    path = f"/sources/{school}/results"
    with database.write() as session:
        session.execute(update(Source).values(fixed_values={"hv:short_title": "Other"}))
    compute(app)
    page = ben.get(path).text
    assert "3 results were computed with older settings." in text_of(page)
    assert "older settings" in text_of(ben.get(f"{path}/1").text)
    assert "Short the same" in field(ben.get(f"{path}/1").text, "hv:short_title")
    answer = ben.post(f"/sources/{school}/recompute")
    assert answer.headers["location"] == f"{path}#records"
    compute(app)
    assert "older settings" not in text_of(ben.get(path).text)
    assert "Other the same" in field(ben.get(f"{path}/1").text, "hv:short_title")


def test_a_new_place_needs_another_reading(
    app: FastAPI, ben: TestClient, school: int, wlo: dict[str, int]
) -> None:
    place: Any = {"cm:author": Selector(css=".by")}
    sources_of(app).change_metadata(school, SourceMetadata(wlo["wlo_base"], selectors=place), 1)
    page = ben.get(f"/sources/{school}/results").text
    assert "3 pages have to be read again" in text_of(page)
    page = ben.get(f"/sources/{school}/start?which=all").text
    assert re.search(r'value="all" checked', page)

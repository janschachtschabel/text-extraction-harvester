"""The page with the check report: only for admins, and what it shows is what is in the file."""

import html
import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, error_at, text_of
from ui.source_data import SITE, add_records, add_website, compute

PATH = "/statistics/check"
FILE = f"{PATH}/report.json"


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock, anna: TestClient) -> int:
    source_id = add_website(app, database, name="Waldschule")
    add_records(database, clock, source_id, [f"{SITE}articles/{n}" for n in (1, 2, 3)])
    compute(app)
    return source_id


def shown(page: str) -> Any:
    found = re.search(r"<pre[^>]*>(.*?)</pre>", page, re.DOTALL)
    assert found
    return json.loads(html.unescape(found[1]))


def test_it_is_for_admins(app: FastAPI, anna: TestClient, ben: TestClient, school: int) -> None:
    for path in (PATH, f"{FILE}?source={school}&shown=1"):
        assert ben.get(path).status_code == 403
        assert browse(app).get(path).status_code == 303
    for path in ("/statistics", f"/sources/{school}/statistics"):
        assert PATH not in ben.get(path).text
        assert f'href="{PATH}' in anna.get(path).text
    assert f'href="{PATH}?source={school}"' in anna.get(f"/sources/{school}/statistics").text


@pytest.mark.parametrize("language", ["en", "de"])
def test_the_page_shows_all_that_is_in_the_file(
    app: FastAPI, anna: TestClient, school: int, language: Language
) -> None:
    client = browse(app, language=language, token=anna.cookies["harvester_session"])
    page = client.get(f"{PATH}?source={school}").text
    assert CATALOGUES[language]["check.title"] in text_of(page)
    assert "<pre" not in page
    assert re.search(rf'<option value="{school}" selected>Waldschule<', page)
    assert re.search(r'id="model"[^>]* checked', page)

    query = f"source={school}&shown=1&model=on&results=10&wrong_level=2&estimate=0%2C05"
    page = client.get(f"{PATH}?{query}").text
    report = shown(page)
    assert (report["pages"]["found"], report["models"]) == (67, [])
    seen = {key: one for key, one in report["seen_by_a_person"].items() if one is not None}
    assert seen == {"results": 10, "wrong_level": 2, "estimate_usd": 0.05}
    assert 'value="0,05"' in page  # what was entered stays
    link = re.search(rf'href="({re.escape(FILE)}[^"]*)"', page)
    assert link
    answer = client.get(html.unescape(link[1]))
    assert answer.headers["content-type"] == "application/json"
    assert answer.json() == report
    assert "Waldschule" not in answer.text
    assert "school.example" not in answer.text


def test_the_name_of_the_file_is_not_that_of_the_source(
    anna: TestClient, clock: Clock, school: int
) -> None:
    clock.time = datetime(2026, 12, 28, 23, 30, tzinfo=UTC)  # in Berlin it is the next day
    said = anna.get(f"{FILE}?source={school}&shown=1").headers["content-disposition"]
    assert said.startswith("attachment;")
    assert f"harvester-check-{school}-2026-12-29.json" in said


def test_without_the_tick_no_model_is_named(anna: TestClient, school: int) -> None:
    page = anna.get(f"{PATH}?source={school}&shown=1").text
    assert "models" not in shown(page)
    assert not re.search(r'id="model"[^>]* checked', page)


@pytest.mark.parametrize(
    ("field", "value"), [("results", "Anna"), ("estimate", "x"), ("results", "-1")]
)
def test_only_numbers_get_in(anna: TestClient, school: int, field: str, value: str) -> None:
    query = f"source={school}&shown=1&{field}={value}"
    answer = anna.get(f"{PATH}?{query}")
    assert answer.status_code == 422
    assert error_at(answer.text, field) == "Enter a number, or leave it empty."
    assert "<pre" not in answer.text
    answer = anna.get(f"{FILE}?{query}")
    assert (answer.status_code, answer.headers["location"]) == (303, f"{PATH}?{query}")


def test_a_source_has_to_be_there(anna: TestClient, app: FastAPI) -> None:
    assert "There is no source yet" in text_of(anna.get(PATH).text)
    for source in ("99", "x", ""):
        assert anna.get(f"{PATH}?source={source}&shown=1").status_code == 404
        assert anna.get(f"{FILE}?source={source}&shown=1").status_code == 404


def test_while_it_is_counted(app: FastAPI, anna: TestClient, school: int) -> None:
    class NotYet:
        def figures(self, source_id: int | None = None, patience: float = 0) -> None:
            return None

    app.state.statistics = NotYet()
    query = f"source={school}&shown=1"
    page = anna.get(f"{PATH}?{query}").text
    assert "<pre" not in page
    assert CATALOGUES["en"]["statistics.reload"] in text_of(page)
    assert anna.get(f"{FILE}?{query}").headers["location"] == f"{PATH}?{query}"

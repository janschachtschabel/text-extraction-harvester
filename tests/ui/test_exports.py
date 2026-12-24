"""Ordering files, waiting for them and downloading them."""

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.exports.models import Export
from harvester.exports.service import ExportService
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, text_of
from ui.source_data import HTMX, SITE, add_records, add_website, compute, until

URL = f"{SITE}articles/1"


@pytest.fixture
def exports(app: FastAPI) -> Iterator[ExportService]:
    service = app.state.exports
    assert isinstance(service, ExportService)
    yield service
    if service.running:
        service.stop()


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock) -> int:
    source_id = add_website(app, database, name="Süd-Schule")
    add_records(database, clock, source_id, [URL])
    return source_id


def test_a_file(app: FastAPI, ben: TestClient, exports: ExportService, school: int) -> None:
    base = f"/sources/{school}"
    page = ben.get(f"{base}/results").text
    assert "Create the file" in text_of(page)
    assert "every 2s" not in page
    order = {"format": "json", "only": "all", "separator": ";"}
    for _ in range(2):  # clicks
        answer = ben.post(f"{base}/files", data=order)
        assert answer.headers["location"] == f"{base}/results#files"
    assert len(exports.list_exports()) == 1
    page = ben.get(f"{base}/results").text
    assert "every 2s" in page
    assert ben.get("/exports/1/file").status_code == 404

    assert "Waits until all metadata are computed" in text_of(page)
    compute(app)
    assert "Waiting, it starts in a moment." in text_of(ben.get(f"{base}/results").text)

    exports.start()
    until(lambda: exports.list_exports()[0].state == "ready")
    part = ben.get(f"{base}/files", headers=HTMX).text
    assert "every 2s" not in part
    assert "without text" in text_of(part)
    link = re.search(r'href="(/exports/\d+/file)"', part)
    assert link
    answer = ben.get(link[1])
    assert answer.headers["content-type"] == "application/octet-stream"
    assert re.match(
        r'attachment; filename="sued-schule.*\.json"', answer.headers["content-disposition"]
    )
    (record,) = json.loads(answer.content)["records"]
    assert record["url"] == URL
    assert "content" not in record

    answer = ben.post("/exports/1/remove")
    assert answer.headers["location"] == f"{base}/results#files"
    assert ben.get("/exports/1/file").status_code == 404
    assert ben.post("/exports/1/remove").status_code == 404
    assert ben.get(f"{base}/files").status_code == 303


def test_the_choices(ben: TestClient, exports: ExportService, school: int) -> None:
    path = f"/sources/{school}/files"
    ben.post(path, data={"format": "csv", "content": "on", "separator": ",", "only": "selected"})
    ben.post(path, data={"format": "zip", "content": "on", "separator": "x", "only": "x"})
    second, first = sorted(exports.list_exports(), key=lambda one: -one.id)
    assert (first.options.content, first.options.separator) == (True, ",")
    assert (second.format, second.options.separator, second.options.only) == (
        "zip",
        ";",
        "selected",
    )
    assert (first.options.vocabulary, first.options.origins) == ("labels", False)
    assert (first.options.language, first.options.origin_word) == ("en", "origin")
    assert first.options.headings == "names"
    more = {"vocabulary": "values", "origins": "on", "headings": "keys"}
    ben.post(path, data={"format": "csv"} | more)
    third = max(exports.list_exports(), key=lambda one: one.id)
    assert (third.options.vocabulary, third.options.origins) == ("values", True)
    assert third.options.headings == "keys"
    answer = ben.post(path, data={"format": "exe"})
    assert answer.status_code == 422
    assert len(exports.list_exports()) == 3


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_file_that_was_made_too_early(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int, language: Language
) -> None:
    ben.post(f"/sources/{school}/files", data={"format": "csv"})
    with database.write() as session:
        values: dict[str, Any] = {
            "state": "ready",
            "rows": 3,
            "outdated": 2,
            "size": 10,
            "file_name": "a.csv",
        }
        values |= {"finished_at": clock(), "expires_at": clock()}
        session.execute(update(Export).values(**values))
    client = browse(app, language=language, token=ben.cookies["harvester_session"])
    page = text_of(client.get(f"/sources/{school}/results").text)
    assert CATALOGUES[language]["files.outdated.other"].format(count=2) in page


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_file_that_failed(
    app: FastAPI, ben: TestClient, database: Database, school: int, language: Language
) -> None:
    ben.post(f"/sources/{school}/files", data={"format": "csv"})
    with database.write() as session:
        session.execute(update(Export).values(state="failed", error_code="disk_full"))
    client = browse(app, language=language, token=ben.cookies["harvester_session"])
    page = text_of(client.get(f"/sources/{school}/results").text)
    assert CATALOGUES[language]["export_error.disk_full"] in page


def test_downloads_need_a_login(app: FastAPI, ben: TestClient, school: int) -> None:
    for path in ("/exports/1/file", f"/sources/{school}/files", f"/sources/{school}/results/1"):
        assert ben.get(path).status_code in (200, 303, 404)
        answer = browse(app).get(path)
        assert answer.status_code == 303
        assert answer.headers["location"].startswith("/login")


def test_only_what_has_changed(
    app: FastAPI, ben: TestClient, exports: ExportService, school: int, clock: Clock
) -> None:
    path, results = f"/sources/{school}/files", f"/sources/{school}/results"
    order = {"format": "json", "only": "all", "gone": "on"}
    assert 'value="last"' not in ben.get(results).text  # there is none yet
    for form, text in (
        ({"changes": "last"}, "files.no_last"),
        ({"changes": "day", "since": ""}, "files.no_day"),
        ({"changes": "day", "since": "soon"}, "files.no_day"),
    ):
        answer = ben.post(path, data=order | form)
        assert answer.status_code == 422
        assert CATALOGUES["en"][text] in text_of(answer.text)
    assert exports.list_exports() == []

    day = f"{clock():%Y-%m-%d}"
    ben.post(path, data=order | {"changes": "day", "since": day})
    compute(app)
    exports.start()
    until(lambda: exports.list_exports()[0].state == "ready")
    (file,) = exports.list_exports()
    assert file.options.since == f"{day}T00:00:00+00:00"
    assert file.options.gone
    page = ben.get(results).text
    assert "only changes since" in text_of(page)
    assert 'value="last"' in page  # the next file goes on where this one ended

    ben.post(path, data=order | {"changes": "last"})
    last = max(exports.list_exports(), key=lambda one: one.id)
    assert file.finished_at
    assert last.options.since
    assert day < last.options.since <= file.finished_at.isoformat()

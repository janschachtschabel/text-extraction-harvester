"""What was read: the list, its filters and a page with its text and data."""

from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.records.models import Record, RecordText
from harvester.sources.files import found_pages, read_table
from harvester.sources.models import Page
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, text_of
from ui.source_data import (
    HTMX,
    SITE,
    add_list,
    add_records,
    add_website,
    compute,
    page_ids,
    sources_of,
)

URLS = [f"{SITE}articles/{n}" for n in range(1, 61)]


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock) -> int:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    add_records(database, clock, source_id, URLS)
    return source_id


def test_nothing_read_yet(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database)
    page = ben.get(f"/sources/{source_id}/results").text
    assert "Nothing read yet" in text_of(page)
    assert "Choose pages" in text_of(page)
    assert 'id="files"' not in page
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    page = ben.get(f"/sources/{source_id}/results").text
    assert f'href="/sources/{source_id}/metadata"' in page
    sources_of(app).start_run(source_id, 2, only_unread=True)
    page = ben.get(f"/sources/{source_id}/results").text
    assert "The pages are being read." in text_of(page)


def test_the_list_of_results(
    app: FastAPI, ben: TestClient, database: Database, school: int
) -> None:
    ids = page_ids(database, school)
    changes: dict[str, dict[str, Any]] = {
        URLS[0]: {"status": "changed"},
        URLS[1]: {"status": "unchanged", "state": "partial"},
        URLS[2]: {"title": "<script>alert(1)</script>"},
        URLS[3]: {"title": None},
    }
    with database.write() as session:
        for url, values in changes.items():
            session.execute(update(Record).where(Record.page_id == ids[url]).values(**values))
        session.execute(update(Page).where(Page.url == URLS[4]).values(read_state="failed"))
    base = f"/sources/{school}/results"
    assert "The metadata of 60 pages are being computed." in text_of(ben.get(base).text)
    assert "every 5s" in ben.get(base).text
    compute(app)

    page = ben.get(base).text
    assert "60 pages · 1 read only in part · 1 not up to date" in text_of(page)
    assert "&lt;script&gt;" in page
    assert "<script>alert" not in page
    assert "1,234" in text_of(page)
    assert "Page 1 of 2" in text_of(page)
    assert "data-poll" not in page
    assert "Page 2 of 2" in text_of(ben.get(f"{base}?page=9").text)
    for query, count in (
        ("status=changed", 1),
        ("state=partial", 1),
        ("status=new", 58),
        ("status=x&state=x", 60),
        ("text=articles/60&status=new", 1),
    ):
        assert f"{count} page" in text_of(ben.get(f"{base}?{query}").text), query
        part = ben.get(f"{base}/live?{query}", headers=HTMX).text
        assert f"{count} page" in text_of(part)
        assert "<html" not in part
    assert ben.get(f"{base}/live?status=new").headers["location"] == f"{base}?status=new"
    assert "Show all" in text_of(ben.get(f"{base}?text=nothing").text)

    sources_of(app).start_run(school, 2, only_unread=False)
    assert "every 5s" in ben.get(base).text


def test_with_the_text_or_without(ben: TestClient, school: int) -> None:
    """The choice that matters for Excel is not folded away."""
    page = ben.get(f"/sources/{school}/results").text
    assert page.index('name="content"') < page.index('id="file-options"')


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_page_with_its_text(
    app: FastAPI, ben: TestClient, database: Database, school: int, language: Language
) -> None:
    texts = CATALOGUES[language]
    client = browse(app, language=language, token=ben.cookies["harvester_session"])
    path = f"/sources/{school}/results/1"
    page = client.get(path).text
    words = text_of(page)
    assert "&lt;script&gt;alert(1)&lt;/script&gt; and more" in page
    assert "<script>alert" not in page
    assert 'href="javascript:' not in page
    for text in ("What it is about", "maths, school", texts["record_warning.pages_truncated"]):
        assert text in words
    assert texts["page_field.canonical_url"] in words

    with database.write() as session:
        session.execute(update(Record).values(warnings=["new_warning"], language=None))
        session.execute(update(RecordText).values(content="a" * 200_001))
        failed = {"read_state": "failed", "error_code": "timeout"}
        session.execute(update(Page).values(**failed))
    words = text_of(client.get(path).text)
    assert texts["record.cut"] in words
    assert texts["record.outdated"] in words
    assert texts["error.timeout.do"] in words
    assert "a" * 200_001 not in words
    assert "new_warning" in words

    with database.write() as session:
        session.execute(update(Record).values(title=None, page_data={}))
        session.execute(update(RecordText).values(content=""))
    assert texts["record.no_text"] in text_of(client.get(path).text)
    assert client.get(f"/sources/{school}/results/999").status_code == 404
    other = add_list(app, ["https://a.example/1"])
    assert client.get(f"/sources/{other}/results/1").status_code == 404


def test_the_columns_of_the_own_list(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_list(app, [])
    table = read_table("a.csv", b"url;<b>Fach\na.example/1;=1+1\n")
    pages, _ = found_pages(table, 0, None, [1])
    sources_of(app).replace_list(source_id, pages, 1)
    add_records(database, clock, source_id, ["https://a.example/1"])
    page = ben.get(f"/sources/{source_id}/results/1").text
    assert "&lt;b&gt;Fach" in page
    assert "=1+1" in page

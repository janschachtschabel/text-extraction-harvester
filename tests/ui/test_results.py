"""What was read: the list, its filters and a page with its text and data."""

import html
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.records.models import Record, RecordText
from harvester.sources.files import found_pages, read_table
from harvester.sources.models import Page
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, sheet_of, text_of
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


def database_id(database: Database, page_id: int) -> int:
    """The id of the record of a page."""
    with database.read() as session:
        return session.scalars(select(Record.id).where(Record.page_id == page_id)).one()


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
    assert sheet_of(page) == (1, 3)
    assert "data-poll" not in page
    assert sheet_of(ben.get(f"{base}?page=9").text) == (3, 3)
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


def test_the_list_comes_before_the_download(ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}/results").text
    fold = page[page.index('id="records"') : page.index("<table")]
    assert '<summary class="button" id="to-files">' in fold
    assert 'id="files-order"' in fold  # in place, not at the end of the page
    assert '<details class="drop-menu files-menu" id="files">' in fold  # folded


def test_the_keyboard_can_scroll_a_text(app: FastAPI, ben: TestClient, school: int) -> None:
    compute(app)
    box = re.search(r'<div class="record-text"[^>]*>', ben.get(f"/sources/{school}/results/1").text)
    assert box
    for part in ('tabindex="0"', 'role="group"', 'aria-labelledby="text-title"'):
        assert part in box[0]


def test_from_one_result_to_the_next(
    app: FastAPI, ben: TestClient, database: Database, school: int
) -> None:
    """As in the list where the reader comes from, with its filter."""
    compute(app)
    base = f"/sources/{school}/results"
    page_of = page_ids(database, school)
    three = [database_id(database, page_of[url]) for url in URLS[30:33]]
    with database.write() as session:
        some = Record.id.in_(three)
        session.execute(update(Record).where(some).values(status="changed"))

    def ways(page: str) -> dict[str, str]:
        found = re.findall(r'<a [^>]*id="record-(back|previous|next)"[^>]*href="([^"]+)"', page)
        return {name: html.unescape(path) for name, path in found}

    listed = ben.get(f"{base}?status=changed").text
    links = [html.unescape(one) for one in re.findall(r'id="record-\d+" href="([^"]+)"', listed)]
    assert len(links) == 3
    first = ben.get(links[0]).text
    assert "1 of 3" in text_of(first)
    assert set(ways(first)) == {"back", "next"}
    second = ben.get(ways(first)["next"]).text
    assert "2 of 3" in text_of(second)
    assert set(ways(second)) == {"back", "previous", "next"}
    last = ben.get(ways(second)["next"]).text
    assert "3 of 3" in text_of(last)
    assert set(ways(last)) == {"back", "previous"}
    assert "status=changed" in ways(last)["back"]
    # What has left the list meanwhile still has a way to the others.
    with database.write() as session:
        session.execute(update(Record).where(Record.id == three[1]).values(status="new"))
    gone = ben.get(ways(first)["next"]).text
    assert "2 of 3" not in text_of(gone)
    assert set(ways(gone)) == {"back", "previous", "next"}
    # From nowhere: all of the source.
    assert "of 60" in text_of(ben.get(f"{base}/{three[0]}").text)
    # What somebody has typed into the address is no way out of it.
    for list in ("//evil.example", "status=nonsense&page=x", "%0d%0a"):
        answer = ben.get(f"{base}/{three[0]}", params={"list": list})
        assert answer.status_code == 200
        assert all(path.startswith(base) for path in ways(answer.text).values())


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


@pytest.mark.parametrize(
    ("by", "said"),
    [
        ("answer", "This page has been gone since 2026-12-23. Its data stay."),
        ("missing", "This page has not been found on the website since 2026-12-23."),
        ("list", "This page has not been in the list since 2026-12-23."),
    ],
)
def test_a_page_that_is_gone(
    app: FastAPI, ben: TestClient, database: Database, school: int, by: str, said: str
) -> None:
    ids = page_ids(database, school)
    failed = {"read_state": "failed", "error_code": "target_http_error"}
    gone = {"gone_at": datetime(2026, 12, 23, 12, tzinfo=UTC), "gone_by": by}
    with database.write() as session:
        session.execute(update(Page).where(Page.id == ids[URLS[0]]).values(**failed, **gone))
    record_id = database_id(database, ids[URLS[0]])
    page = text_of(ben.get(f"/sources/{school}/results/{record_id}").text)
    assert said in page
    assert "Its data stay." in page
    assert "The last reading did not work" not in page  # one reason is enough
    german = browse(app, language="de", token=ben.cookies["harvester_session"])
    page = text_of(german.get(f"/sources/{school}/results/{record_id}").text)
    assert "23.12.2026" in page
    assert "Die Daten bleiben." in page
    other = database_id(database, ids[URLS[1]])
    assert "Its data stay." not in ben.get(f"/sources/{school}/results/{other}").text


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


def test_the_first_result_appears_by_itself(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    path = f"/sources/{source_id}/results"
    sources_of(app).start_run(source_id, 2, only_unread=True)
    page = ben.get(path).text
    assert f'hx-get="{path}/first" hx-trigger="every 5s, refresh"' in page
    assert ben.get(f"{path}/first").headers["location"] == path
    assert ben.get(f"{path}/first", headers=HTMX).status_code == 204  # nothing changes yet

    add_records(database, clock, source_id, URLS[:1])
    part = ben.get(f"{path}/first", headers=HTMX)
    assert part.status_code == 286  # htmx: take it and stop asking
    assert "<html" not in part.text
    assert "Title" in text_of(part.text)
    assert f"{path}/first" not in part.text

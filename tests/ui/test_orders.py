"""Orders, which are read once: their list, a new one from a list in one step, their files, and the
way to a source and back. And sources of which only the texts are wanted."""

import io
import re
import threading
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.feeds.service import FeedService
from harvester.proposals.kinds import NewSource, ScheduleValues, SettingsChange
from harvester.proposals.service import ProposalService
from harvester.sources.files import read_table
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceDraft
from harvester.ui import change_cards, routes_results
from harvester.ui.change_cards import by_hand, variant_of
from harvester.ui.uploads import OrderWish
from speed import WAIT
from ui.conftest import text_of
from ui.queue_data import queue_of
from ui.source_data import (
    HTMX,
    SITE,
    add_list,
    add_records,
    add_update,
    add_website,
    compute,
    sources_of,
)
from ui.test_source_metadata import form_of as metadata_form

CSV = "Titel;Adresse;Fach\r\nBrüche;www.a.example/1;Mathe\r\nZellen;a.example/2;Bio\r\n"
FILE = {"file": ("Meine Liste.csv", CSV.encode())}
URLS = [f"{SITE}articles/{n}" for n in range(1, 4)]
EDGE = "rahmen;farbe\r\nrot;blau\r\n"


def order(app: FastAPI, **values: Any) -> int:
    source_id = sources_of(app).create(
        SourceDraft("list", **({"name": "My order", "purpose": "once"} | values)), 2
    )
    sources_of(app).replace_list(source_id, [FoundPage(url, "file") for url in URLS], 2)
    return source_id


@pytest.fixture
def read(app: FastAPI, database: Database, clock: Clock) -> int:
    """An order whose three pages have been read."""
    source_id = order(app)
    add_records(database, clock, source_id, URLS)
    compute(app)
    return source_id


@pytest.fixture
def exports(app: FastAPI) -> Iterator[None]:
    app.state.exports.start()
    yield
    app.state.exports.stop()


# A new one


def test_a_file_is_read_at_once(app: FastAPI, ben: TestClient) -> None:
    page = ben.get("/orders/new").text
    assert re.search(r'id="format-markdown"[^>]* checked', page)
    assert re.search(r'id="metadata-no"[^>]* checked', page)
    assert '<a href="/orders" aria-current="true"' in page
    answer = ben.post("/orders", data={"format": "markdown", "metadata": "no"}, files=FILE)
    assert answer.headers["location"] == "/sources/1/results"
    source = sources_of(app).get(1)
    assert (source.name, source.purpose, source.with_metadata) == ("Meine Liste", "once", False)
    assert (source.format, source.preview, source.llm_enabled) == ("markdown", "none", False)
    (run,) = queue_of(app).runs()
    assert (run.source_id, run.total) == (1, 2)
    page = text_of(ben.get("/sources/1/results").text)
    assert "The pages are being read" in page


def test_pasted_addresses_as_plain_text(app: FastAPI, ben: TestClient) -> None:
    text = "https://a.example/1\na.example/2\nhttps://a.example/1\n"
    data = {"text": text, "format": "text", "metadata": "no"}
    answer = ben.post("/orders", data=data, files={"file": ("", b"")})
    assert answer.headers["location"].startswith("/sources/1/results?list=new&added=2")
    assert sources_of(app).get(1).format == "text"
    assert "2 pages" in text_of(ben.get(answer.headers["location"]).text)


@pytest.mark.parametrize("is_file", [True, False])
def test_a_list_with_thousands_of_addresses(app: FastAPI, ben: TestClient, is_file: bool) -> None:
    text = "".join(f"https://a.example/a/long/way/to/{number}\n" for number in range(3000))
    assert len(text) > 100_000
    files = {"file": ("a.txt", text.encode())} if is_file else {"file": ("", b"")}
    answer = ben.post("/orders", data={"text": "" if is_file else text}, files=files)
    assert answer.status_code == 303
    (run,) = queue_of(app).runs()
    assert run.total == 3000


def test_with_metadata_the_known_page_follows(app: FastAPI, ben: TestClient) -> None:
    answer = ben.post("/orders", data={"metadata": "yes"}, files=FILE)
    assert answer.headers["location"] == "/sources/1/metadata"
    assert sources_of(app).get(1).with_metadata
    assert queue_of(app).runs() == []
    assert re.search(r'id="wanted-yes"[^>]* checked', ben.get("/sources/1/metadata").text)


def test_only_an_unclear_table_asks_for_its_column(app: FastAPI, ben: TestClient) -> None:
    answer = ben.post("/orders", files={"file": ("a.csv", EDGE.encode())}, data={"format": "text"})
    way = answer.headers["location"]
    assert way.startswith("/sources/upload/")
    page = ben.get(way).text
    assert "Name of the order" in text_of(page)
    assert ">Read</button>" in page
    wrong = ben.post(way, data={"name": "A", "url_column": "0"})
    assert wrong.status_code == 422
    assert ben.get("/sources").status_code == 200


def test_the_column_that_was_chosen_is_read_at_once(app: FastAPI, ben: TestClient) -> None:
    table = "a,b\r\nhttps://a.example/1,https://b.example/1\r\n"
    table += "https://a.example/2,https://b.example/2\r\n"
    token = app.state.uploads.keep(
        2, "A", None, read_table("a.csv", table.encode()), OrderWish("text", with_metadata=False)
    )
    form = {"name": "Zwei", "url_column": "1", "title_column": "", "others": "on"}
    answer = ben.post(f"/sources/upload/{token}", data=form)
    assert answer.headers["location"] == "/sources/1/results"
    source = sources_of(app).get(1)
    assert (source.name, source.is_order, source.format) == ("Zwei", True, "text")
    assert len(queue_of(app).runs()) == 1
    assert ben.post(f"/sources/upload/{token}", data=form).headers["location"] == "/sources/1"


def test_two_clicks_make_one_order(app: FastAPI, ben: TestClient) -> None:
    mark = {"mark": "m"}
    for _ in range(2):
        assert (
            ben.post("/orders", data=mark, files=FILE).headers["location"].startswith("/sources/1/")
        )
    other = {"file": ("Meine Liste.csv", (CSV + "c;a.example/3;d\r\n").encode())}
    assert ben.post("/orders", data=mark, files=other).headers["location"] == "/sources/2/results"


@pytest.mark.parametrize(
    ("data", "files", "text"),
    [
        ({}, {"file": ("", b"")}, "Paste addresses or choose a file"),
        ({"text": "a.example"}, FILE, "either"),
        ({"text": "nur ein Satz"}, {"file": ("", b"")}, "no address of a website"),
        ({}, {"file": ("a.pdf", b"%PDF-1.7")}, "file"),
    ],
)
def test_what_cannot_be_read(
    app: FastAPI, ben: TestClient, data: dict[str, str], files: Any, text: str
) -> None:
    answer = ben.post("/orders", data=data | {"format": "text"}, files=files)
    assert answer.status_code == 422
    assert 'aria-invalid="true"' in answer.text
    assert text in text_of(answer.text)
    assert re.search(r'id="format-text"[^>]* checked', answer.text)
    assert sources_of(app).list_sources() == []


def test_a_website_that_is_read_once(app: FastAPI, ben: TestClient) -> None:
    assert 'href="/sources/new?purpose=once"' in ben.get("/orders/new").text
    page = ben.get("/sources/new?purpose=once").text
    assert "<h1>New order</h1>" in page
    assert page.count('name="purpose" value="once"') >= 1
    assert 'id="goal-list"' not in page
    form = {"goal": "whole", "start_url": "school.example", "purpose": "once"}
    assert ben.post("/sources", data=form).headers["location"] == "/sources/1"
    assert sources_of(app).get(1).is_order
    assert "<h1>New source</h1>" in ben.get("/sources/new").text


# The two lists


def test_each_list_has_only_its_own(app: FastAPI, ben: TestClient, database: Database) -> None:
    add_website(app, database, name="School")
    order(app)
    sources, orders = (text_of(ben.get(path).text) for path in ("/sources", "/orders"))
    assert "School" in sources
    assert "My order" not in sources
    assert "My order" in orders
    assert "School" not in orders
    assert "1 order" in orders
    assert "My order" in ben.get("/orders/live", headers=HTMX).text
    assert ben.get("/orders/live?text=x").headers["location"] == "/orders?text=x"
    start = ben.get("/").text
    assert 'href="/orders">Show 1 order<' in start
    assert 'href="/sources">Show 1 source<' in start


def test_the_start_page_has_two_doors(app: FastAPI, ben: TestClient) -> None:
    """Also before there is anything, and without a language model."""
    page = ben.get("/").text
    assert 'id="door-order" href="/orders/new"' in page
    assert 'id="door-source" href="/sources/new"' in page
    assert "There is no order yet" in text_of(ben.get("/orders").text)


def test_an_order_that_waits_leads_to_the_orders(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    for number in range(7):
        order(app, name=f"Order {number}")
    page = ben.get("/").text
    assert 'href="/orders?state=needs"' in page
    assert "No source is updated by itself" not in text_of(page)


# The files


def test_an_order_has_no_update_but_its_files(ben: TestClient, read: int) -> None:
    page = ben.get(f"/sources/{read}/results").text
    assert '<a href="/orders" aria-current="true"' in page
    for one in ("source-update", "update-all", "dataset", "to-feeds", "more-filters", "live-ai"):
        assert f'id="{one}' not in page, one
    for one in ("get-zip", "get-text", "get-csv", "get-json", "as-markdown", "file-options"):
        assert f'id="{one}"' in page, one
    assert 'id="origins"' not in page  # nothing about metadata
    assert "Read again regularly" not in text_of(page)
    assert f'href="/sources/{read}/keep"' in page


@pytest.mark.usefixtures("exports")
@pytest.mark.parametrize(
    ("form", "ending"),
    [
        ({"format": "zip"}, "zip"),
        ({"format": "text"}, "md"),
        ({"format": "text", "plain": "on"}, "txt"),
        ({"format": "csv"}, "csv"),
        ({"format": "json"}, "json"),
    ],
)
def test_a_file_with_one_click(
    ben: TestClient, read: int, form: dict[str, str], ending: str
) -> None:
    answer = ben.post(f"/sources/{read}/download", data=form)
    file = ben.get(answer.headers["location"])
    assert file.headers["content-disposition"].endswith(f'.{ending}"')
    if ending == "zip":
        with zipfile.ZipFile(io.BytesIO(file.content)) as archive:
            assert sum(name.endswith(".md") for name in archive.namelist()) == 3
    else:
        assert URLS[0].encode() in file.content


def test_a_file_that_takes_longer(
    ben: TestClient, read: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody builds it here."""
    monkeypatch.setattr("harvester.ui.routes_results._AT_ONCE", 0)
    answer = ben.post(f"/sources/{read}/download", data={"format": "zip"})
    assert answer.headers["location"] == f"/sources/{read}/results#files"
    page = ben.get(f"/sources/{read}/results").text
    assert re.search(r'<details[^>]* id="files" open', page)
    assert f'hx-get="/sources/{read}/files"' in page
    assert ben.post(f"/sources/{read}/download", data={"format": "x"}).status_code == 422


def test_only_a_few_clicks_wait_at_once(
    ben: TestClient, read: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each one that waits holds a thread, which every other page needs, too."""
    monkeypatch.setattr("harvester.ui.routes_results._waiting", threading.Semaphore(1))
    monkeypatch.setattr("harvester.ui.routes_results._AT_ONCE", 5)
    path = f"/sources/{read}/download"
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(ben.post, path, data={"format": "zip"})
        until = time.monotonic() + WAIT
        while routes_results._waiting._value:
            assert time.monotonic() < until
        assert ben.post(path, data={"format": "csv"}).headers["location"].endswith("#files")
        assert not first.done()
    assert first.result().headers["location"].endswith("#files")
    assert routes_results._waiting.acquire(blocking=False)  # it was given back


@pytest.mark.usefixtures("exports")
def test_a_file_of_texts_always_has_them(app: FastAPI, ben: TestClient, read: int) -> None:
    ben.post(f"/sources/{read}/files", data={"format": "text"})  # the tick was taken away
    (made,) = app.state.exports.list_exports(read)
    assert app.state.exports.wait_for(made.id, WAIT)
    assert URLS[0].encode() in ben.get(f"/exports/{made.id}/file").content


def test_how_much_a_file_has_now(app: FastAPI, ben: TestClient, read: int) -> None:
    path = f"/sources/{read}/download"
    assert ben.get(path, headers=HTMX).status_code == 286
    sources_of(app).start_run(read, 2, only_unread=False)
    part = ben.get(path, headers=HTMX)
    assert part.status_code == 200
    assert "0 of 3 pages are finished" in text_of(part.text)
    assert ben.get(path).headers["location"] == f"/sources/{read}/results"


def test_the_removal_speaks_of_an_order(ben: TestClient, read: int) -> None:
    settings = text_of(ben.get(f"/sources/{read}/settings").text)
    assert "Delete the order" in settings
    assert "Delete the source" not in settings
    answer = ben.post(f"/sources/{read}/remove", data={"sure": ""})
    assert "finished files of this order" in text_of(answer.text)
    answer = ben.post(f"/sources/{read}/remove", data={"sure": "yes"})
    assert answer.headers["location"].startswith("/orders?note=")
    assert "The order" in text_of(ben.get(answer.headers["location"]).text)


# Keeping it up to date


def test_an_order_is_kept_up_to_date(app: FastAPI, ben: TestClient, read: int) -> None:
    path = f"/sources/{read}"
    assert ben.post(f"{path}/update").headers["location"] == f"{path}/keep"
    form = {"every": "daily", "at": "06:00"}
    assert ben.post(f"{path}/schedule", data=form).headers["location"] == f"{path}/keep"
    assert 'id="every-yearly"' in ben.get(f"{path}/keep").text
    bad = ben.post(f"{path}/keep", data={"every": "yearly", "at": "06:00", "monthday": "1"})
    assert bad.status_code == 422
    assert "Choose a month" in text_of(bad.text)
    assert sources_of(app).get(read).is_order

    form = {"every": "yearly", "at": "06:00", "monthday": "29", "month": "2"}
    answer = ben.post(f"{path}/keep", data=form)
    source = sources_of(app).get(read)
    assert (source.purpose, source.schedule, source.schedule_month) == ("keep", "yearly", 2)
    page = ben.get(answer.headers["location"]).text
    assert "kept up to date from now on" in text_of(page)
    assert '<a href="/sources" aria-current="true"' in page
    assert ben.get(f"{path}/keep").headers["location"] == f"{path}/settings#schedule"

    settings = ben.get(f"{path}/settings").text
    assert re.search(r'id="every-yearly"[^>]* checked', settings)
    assert re.search(r'value="2" selected>February', settings)
    assert 'id="make-order"' in settings
    asked = ben.post(f"{path}/once", data={"sure": ""})
    assert "The schedule ends" in text_of(asked.text)
    assert not sources_of(app).get(read).is_order
    ben.post(f"{path}/once", data={"sure": "yes"})
    source = sources_of(app).get(read)
    assert (source.is_order, source.next_update_at) == (True, None)


def test_an_agreement_keeps_the_purpose_for_admins(
    anna: TestClient, ben: TestClient, database: Database, read: int
) -> None:
    with database.write() as session:
        session.execute(update(Source).values(contract=True, contract_note="x"))
    assert f"/sources/{read}/keep" not in ben.get(f"/sources/{read}/results").text
    assert ben.get(f"/sources/{read}/keep").status_code == 403
    assert ben.post(f"/sources/{read}/keep", data={"every": "never"}).status_code == 403
    assert ben.post(f"/sources/{read}/once", data={"sure": "yes"}).status_code == 403
    assert anna.post(f"/sources/{read}/keep", data={"every": "never"}).status_code == 303


def test_a_new_source_asks_how_often(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_list(app, URLS)
    path = f"/sources/{source_id}/start"
    page = ben.get(path).text
    assert "How often to update?" in text_of(page)
    assert re.search(r'id="every-never"[^>]* checked', page)
    form = {"format": "markdown", "mode": "auto", "languages": "", "which": "unread"}
    form |= {"pages_per_minute": "60", "pages_at_once": "4", "preview": "none"}
    wrong = ben.post(path, data=form | {"every": "weekly", "at": "x", "weekday": "0"})
    assert wrong.status_code == 422
    assert queue_of(app).runs() == []
    ben.post(path, data=form | {"every": "weekly", "at": "06:00", "weekday": "0"})
    assert sources_of(app).get(source_id).schedule == "weekly"
    assert len(queue_of(app).runs()) == 1
    assert "How often to update?" not in text_of(ben.get(f"/sources/{order(app)}/start").text)


def test_the_head_of_a_source_has_its_data(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_list(app, URLS)
    add_records(database, clock, source_id, URLS)
    add_update(database, clock, source_id)
    page = ben.get(f"/sources/{source_id}").text
    assert "Last updated: today" in text_of(page)
    assert 'id="dataset-zip"' in page
    form = page[page.index(f'action="/sources/{source_id}/feeds"') :].partition("</form>")[0]
    data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
    answer = ben.post(f"/sources/{source_id}/feeds", data=data)
    assert 'id="feed-address"' in answer.text
    feeds: FeedService = app.state.feeds
    assert len(feeds.list(source_id)) == 1
    assert 'id="dataset-links"' in ben.get(f"/sources/{source_id}").text
    assert 'id="dataset-link"' not in ben.get(f"/sources/{source_id}").text


# Only the texts, of a source, too


def test_a_source_without_metadata(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_list(app, URLS)
    path = f"/sources/{source_id}/metadata"
    page = ben.get(path).text
    assert re.search(r'id="wanted-yes"[^>]* checked', page)
    seen = re.search(r'name="seen" value="([^"]*)"', page)
    assert seen
    answer = ben.post(path, data={"wanted": "no", "action": "save", "seen": seen[1]})
    assert answer.headers["location"] == f"/sources/{source_id}/start"
    source = sources_of(app).get(source_id)
    assert not source.with_metadata
    # Nobody looks at pictures who wants only the texts, so none are suggested.
    page = ben.get(f"/sources/{source_id}/start").text
    assert re.search(r'id="preview-none"[^>]* checked', page)
    form = {"format": "markdown", "mode": "auto", "pages_per_minute": "30", "pages_at_once": "2"}
    ben.post(f"/sources/{source_id}/start", data=form)  # without the choice
    assert len(queue_of(app).runs()) == 1
    assert sources_of(app).get(source_id).preview == "none"

    add_records(database, clock, source_id, URLS)
    compute(app)
    results = ben.get(f"/sources/{source_id}/results").text
    for one in ("more-filters", "more-columns", "origins", "vocabulary", "live-ai-line"):
        assert f'id="{one}"' not in results, one
    charts = ben.get(f"/sources/{source_id}/statistics").text
    assert 'id="chart-pages"' in charts
    assert 'id="chart-fields"' not in charts
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(Source)) == 1
    record = re.search(rf"/sources/{source_id}/results/\d+", results)
    assert record
    assert 'id="live-metadata"' not in ben.get(record[0]).text


@pytest.mark.parametrize("preview", ["none", "screenshot"])
def test_the_choice_of_pictures_outlives_a_change_of_mind(
    app: FastAPI, ben: TestClient, preview: Any
) -> None:
    service, source_id = sources_of(app), add_list(app, URLS)
    service.update(source_id, SourceDraft("list", "A", preview=preview), 2)
    path = f"/sources/{source_id}/metadata"
    for wanted in ("no", "yes"):
        form = metadata_form(ben.get(path).text) | {"wanted": wanted, "action": "save"}
        assert ben.post(path, data=form).headers["location"] == f"/sources/{source_id}/start"
        assert service.get(source_id).with_metadata is (wanted == "yes")
    assert service.get(source_id).preview == preview
    assert f'id="preview-{preview}" name="preview" value="{preview}" checked' in (
        ben.get(f"/sources/{source_id}/start").text
    )


def test_the_card_of_an_order(app: FastAPI, ben: TestClient, database: Database) -> None:
    order = NewSource.about("whole", SITE).model_copy(
        update={"purpose": "once", "with_metadata": False}
    )
    proposals: ProposalService = app.state.proposals
    with database.write() as session:
        card = proposals.add(session, "source", order, source_id=None, by=2)
    view = proposals.get(card, 2)
    assert variant_of(view.payload) == "order"
    assert by_hand(view).startswith("/sources/new?purpose=once&")
    source_id = proposals.confirm(card, 2).source_id
    assert ben.get(f"/sources/{source_id}").status_code == 200


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({"every": "yearly", "at": "03:00", "day": 29, "month": 2}, "Jährlich, 29. Februar"),
        ({"every": "monthly", "at": "03:00", "day": 1}, "Monatlich, 1."),
    ],
)
def test_the_schedule_on_a_card(values: dict[str, Any], words: str) -> None:
    change = SettingsChange(purpose="keep", schedule=ScheduleValues(**values))
    (kind, schedule) = change_cards._settings("de", change)
    assert (kind.label, kind.value) == ("Art", "Quelle, wird aktuell gehalten")
    assert schedule.value.startswith(words)

"""The list of sources, the way to a new one, its start, its settings and its end."""

import os
import re
import tempfile
import threading
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import Any

import pytest
from fastapi import FastAPI
from starlette import formparsers
from starlette.testclient import TestClient

from conftest import Clock, in_parallel
from full_disk import no_space, set_free
from harvester.db import Database
from harvester.queue.dispatcher import Dispatcher
from harvester.sources.errors import SourceBusyError
from harvester.sources.files import Table, read_table
from harvester.sources.models import Source
from harvester.sources.service import PageFilter, SourceDraft, SourceService
from harvester.ui import uploads as uploads_module
from harvester.ui.i18n import CATALOGUES
from harvester.ui.uploads import Uploads, receive_on_disk
from queue_tools import ready_worker
from speed import WAIT
from ui.conftest import ORIGIN, browse, error_at, text_of
from ui.queue_data import queue_of, workers_of
from ui.source_data import HTMX, SITE, add_discovery, add_list, add_website, sources_of, until
from ui.test_security import ask

CSV = "Titel;Adresse;Fach\r\nBrüche;www.a.example/1;Mathe\r\nZellen;a.example/2;Bio\r\n;;\r\n"
FILE = {"file": ("Meine Liste.csv", (CSV + "Kaputt;keine Adresse;x\r\n").encode("cp1252"))}


def german(app: FastAPI, client: TestClient) -> TestClient:
    return browse(app, language="de", token=client.cookies["harvester_session"])


def go(client: TestClient, answer: Any) -> str:
    """The page to which a form leads."""
    assert answer.status_code == 303, text_of(answer.text)
    page = client.get(answer.headers["location"])
    assert page.status_code == 200
    return page.text


# The list


def test_without_a_source(app: FastAPI, ben: TestClient) -> None:
    page = ben.get("/sources").text
    assert "There is no source yet" in text_of(page)
    assert 'href="/sources/new"' in page
    assert re.search(r'href="/sources" aria-current="page"', page)
    assert "Es gibt noch keine Quelle" in text_of(german(app, ben).get("/sources").text)
    assert 'href="/sources/new"' in ben.get("/").text


def test_the_list(app: FastAPI, ben: TestClient, database: Database) -> None:
    add_website(app, database, name="<b>School</b>")
    add_list(app, ["https://a.example/1", "https://b.example/2"])

    page = ben.get("/sources").text

    assert "&lt;b&gt;School&lt;/b&gt;" in page
    words = text_of(page)
    assert "My list List of addresses Ready to read 2 found · 2 chosen · 0 read" in words
    assert "https://school.example/ No selection 67 found · 0 chosen" in words
    assert "2 found" in text_of(ben.get("/sources/live", headers=HTMX).text)
    assert ben.get("/sources/live").headers["location"] == "/sources"
    assert "Show 2 sources" in text_of(ben.get("/").text)


def test_numbered_sources_are_in_their_order(app: FastAPI, ben: TestClient) -> None:
    for name in ("Source 10", "source 2", "10 ideas", "Source 1b", "9 ideas", "Source 1", "Source"):
        add_list(app, [], name)
    names = [one.source.name for one in sources_of(app).list_sources()]
    assert names[:3] == ["9 ideas", "10 ideas", "Source"]
    assert names[3:] == ["Source 1", "Source 1b", "source 2", "Source 10"]


# A website


def mark_in(page: str) -> str:
    """The mark of the forms for a new source."""
    (mark,) = set(re.findall(r'name="mark" value="([^"]+)"', page))
    return str(mark)


def test_two_clicks_make_one_source(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    mark = mark_in(ben.get("/sources/new").text)
    assert mark != mark_in(ben.get("/sources/new").text)
    sent = {"start_url": "school.example", "mark": mark}
    answers: list[Any] = in_parallel([lambda: ben.post("/sources", data=sent)] * 2)
    assert [one.headers["location"] for one in answers] == ["/sources/1"] * 2
    assert len(sources_of(app).list_sources()) == 1

    # Another address, another form and another user are not the second click.
    other = ben.post("/sources", data=sent | {"start_url": "b.example"})
    assert other.headers["location"] == "/sources/2"
    again = sent | {"mark": mark_in(ben.get("/sources/new").text), "again": "school.example"}
    assert ben.post("/sources", data=again).headers["location"] == "/sources/3"
    assert anna.post("/sources", data=again).headers["location"] == "/sources/4"
    # Nor is the same form once the source is gone.
    app.state.discoveries.cancel(1)
    app.state.discoveries.cancel(3)
    sources_of(app).remove(3, 1)
    assert ben.post("/sources", data=again).headers["location"] == "/sources/5"


def test_a_website_that_is_there_already(app: FastAPI, ben: TestClient) -> None:
    sources = sources_of(app)

    def send(address: str, **more: str) -> Any:
        return ben.post("/sources", data={"start_url": address} | more)

    first = send("school.example").headers["location"]
    for same in ("school.example", "http://www.school.example/", " https://School.example "):
        page = send(same)
        assert page.status_code == 200
        assert "This website is here already" in text_of(page.text)
        assert f'<a href="{first}">school.example</a>' in page.text
    assert len(sources.list_sources()) == 1
    # Another part of the website, or another address than the one that was asked about.
    assert send("school.example/blog").status_code == 303
    assert send("school.example", again="b.example").status_code == 200

    asked = re.search(r'name="again" value="([^"]+)"', send("school.example").text)
    assert asked
    assert send("school.example", again=asked[1]).status_code == 303
    names = {one.source.name for one in sources.list_sources()}
    assert names == {"school.example", "school.example/blog", "school.example (2)"}


def test_a_refused_form_is_not_remembered(app: FastAPI, ben: TestClient) -> None:
    sent = {"start_url": "http://", "mark": mark_in(ben.get("/sources/new").text)}
    for _ in range(2):
        answer = ben.post("/sources", data=sent)
        assert answer.status_code == 422
        assert mark_in(answer.text)
    assert sources_of(app).list_sources() == []


def test_a_website_is_searched_at_once(app: FastAPI, ben: TestClient) -> None:
    form = ben.get("/sources/new").text
    assert 'aria-current="step"' in form

    page = go(ben, ben.post("/sources", data={"start_url": " School.example "}))

    (card,) = sources_of(app).list_sources()
    assert (card.source.name, card.source.start_url) == ("school.example", SITE)
    assert card.source.created_by == 2
    assert "Looking for pages" in text_of(page)
    assert "Find pages Waiting" in text_of(page)
    assert "data-poll" in page
    # A second click on "Find pages" is no error.
    again = ben.post("/sources/1/discover")
    assert again.headers["location"] == "/sources/1"

    stopped = go(ben, ben.post("/jobs/search/1/stop", data={"next": "/sources/1"}))
    assert "(stopped)" in text_of(ben.get("/sources/1/runs").text)
    assert "data-poll" not in stopped
    assert 'id="source-search"' in stopped


@pytest.mark.parametrize("address", ["", "not an address", "ftp://a.example"])
def test_an_address_that_is_none(app: FastAPI, ben: TestClient, address: str) -> None:
    answer = german(app, ben).post("/sources", data={"start_url": address})
    assert answer.status_code == 422
    assert "Adresse" in error_at(answer.text, "start_url")
    assert sources_of(app).list_sources() == []


def test_a_search_while_the_source_is_changed(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    source_id = add_website(app, database)
    queue_of(app).changing_sources.add(source_id)
    answer = ben.post(f"/sources/{source_id}/discover")
    assert answer.status_code == 409
    assert "not possible right now" in text_of(answer.text)


# A list


def test_a_file(app: FastAPI, ben: TestClient, tmp_path: Path) -> None:
    answer = ben.post("/sources/upload", files=FILE)
    choice = go(ben, answer)
    assert "3 rows in your list" in text_of(choice)
    assert "Brüche www.a.example/1 Mathe" in text_of(choice)
    assert 'value="Meine Liste"' in choice
    chosen = re.findall(r'<option value="(\d)" selected>(\w+)<', choice)
    assert chosen == [("1", "Adresse"), ("0", "Titel")]
    assert len(list((tmp_path / "uploads").iterdir())) == 1

    form = {"name": "Links", "url_column": "1", "title_column": "0", "others": "on"}
    page = go(ben, ben.post(answer.headers["location"], data=form))

    assert "2 new pages were added. 1 row has no valid address" in text_of(page)
    assert "Continue with 2 pages" in text_of(page)
    assert list((tmp_path / "uploads").iterdir()) == []
    pages = sources_of(app).pages(1, PageFilter()).items
    assert [(one.url, one.title) for one in pages] == [
        ("https://www.a.example/1", "Brüche"),
        ("https://a.example/2", "Zellen"),
    ]
    # The second one of two clicks goes where the first one went, and so does the way back.
    for again in (
        ben.post(answer.headers["location"], data=form),
        ben.get(answer.headers["location"]),
    ):
        assert again.headers["location"] == "/sources/1"
    assert "It may have been created already" in text_of(ben.get("/sources?note=upload_gone").text)
    assert len(sources_of(app).list_sources()) == 1


def test_pasted_addresses(app: FastAPI, ben: TestClient, clock: Clock) -> None:
    text = {"text": "a.example/1\n\nhttps://b.example/2\na.example/1\n"}
    client = german(app, ben)
    # A form without a file, as a browser sends it.
    answer = client.post("/sources/upload", data=text, files={"file": ("", b"")})
    choice = go(client, answer)
    assert "3 Zeilen" in text_of(choice)
    assert 'value="Liste vom 24.12.2026"' in choice
    assert "<select" not in choice  # nothing to choose
    form = {"name": "Links", "url_column": "0"}
    page = go(client, client.post(answer.headers["location"], data=form))
    assert "2 neue Seiten sind dabei. 1 Adresse stand doppelt darin." in text_of(page)


@pytest.mark.parametrize(
    ("data", "file", "field", "text"),
    [
        ({}, ("", b""), "text", "Paste addresses or choose"),
        ({"text": "a.example"}, ("a.txt", b"b.example"), "text", "either the text or the file"),
        ({}, ("a.pdf", b"%PDF"), "file", "This kind of file"),
        ({}, ("a.xlsx", b"no zip"), "file", "cannot be read"),
        ({}, ("a.csv", b""), "file", "no addresses in here"),
        ({"text": "a.example"}, ("a.xlsx", b""), "text", "either the text or the file"),
        ({"text": "x" * 2001}, ("", b""), "text", "more than 2,000 characters"),
    ],
)
def test_a_list_that_cannot_be_taken(
    ben: TestClient, data: dict[str, str], file: tuple[str, bytes], field: str, text: str
) -> None:
    answer = ben.post("/sources/upload", data=data, files={"file": file})
    assert answer.status_code == 422
    assert text in error_at(answer.text, field)
    assert re.search(r'id="goal-list"[^>]* checked', answer.text)


def test_a_wrong_choice_keeps_the_list(ben: TestClient) -> None:
    path = ben.post("/sources/upload", files=FILE).headers["location"]
    for column, text in (("0", "no address of a website"), ("7", "Choose"), ("", "Choose")):
        answer = ben.post(path, data={"name": "Links", "url_column": column})
        assert answer.status_code == 422
        assert text in error_at(answer.text, "url_column")
    answer = ben.post(path, data={"name": " ", "url_column": "1", "title_column": "0"})
    assert error_at(answer.text, "name") == "Enter a name."
    again = re.search(r'action="(/sources/upload/\w+)"', answer.text)
    assert again
    assert ben.post(again[1], data={"name": "Links", "url_column": "1"}).status_code == 303


def test_a_waiting_list_is_only_for_its_user(anna: TestClient, ben: TestClient) -> None:
    path = ben.post("/sources/upload", files=FILE).headers["location"]
    for answer in (anna.get(path), anna.post(path, data={"name": "x", "url_column": "1"})):
        assert answer.headers["location"] == "/sources?note=upload_gone"
    assert ben.get(path).status_code == 200


def test_only_three_lists_wait_for_a_user(ben: TestClient, tmp_path: Path) -> None:
    paths = [ben.post("/sources/upload", files=FILE).headers["location"] for _ in range(4)]
    assert [ben.get(path).status_code for path in paths] == [303, 200, 200, 200]
    assert len(list((tmp_path / "uploads").iterdir())) == 3


def test_a_new_list_replaces_the_old_one(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_list(app, ["https://a.example/1", "https://a.example/2"])
    assert "New list for My list" in text_of(ben.get(f"/sources/{source_id}/list").text)
    text = {"text": "a.example/2\na.example/3"}
    path = ben.post(f"/sources/{source_id}/upload", files={"file": ("", b"")}, data=text)
    page = go(ben, ben.post(path.headers["location"], data={"url_column": "0"}))
    assert "1 new page was added. 1 page was there before." in text_of(page)
    assert sources_of(app).card(source_id).found == 2

    website = add_website(app, database)
    assert ben.get(f"/sources/{website}/list").status_code == 303
    assert ben.post(f"/sources/{website}/upload", files=FILE).status_code == 303
    assert sources_of(app).card(website).found == 67


def test_rows_from_excel_can_be_pasted(app: FastAPI, ben: TestClient) -> None:
    text = {"text": "Seite 1\thttps://a.example/1\r\nSeite 2\thttps://a.example/2\r\n"}
    answer = ben.post("/sources/upload", data=text, files={"file": ("", b"")})
    assert '<option value="1" selected>' in go(ben, answer)
    form = {"name": "Links", "url_column": "1", "title_column": "0"}
    assert "2 new pages were added." in text_of(
        go(ben, ben.post(answer.headers["location"], data=form))
    )
    assert [one.title for one in sources_of(app).pages(1, PageFilter()).items] == [
        "Seite 1",
        "Seite 2",
    ]


def test_a_text_without_any_address(ben: TestClient) -> None:
    """Nobody is told to choose another column when there is only one."""
    text = {"text": "Mathe\nDeutsch"}
    path = ben.post("/sources/upload", data=text, files={"file": ("", b"")}).headers["location"]
    answer = ben.post(path, data={"name": "Links", "url_column": "0"})
    assert answer.status_code == 422
    assert "There is no address of a website here. Go back" in text_of(answer.text)
    assert "Choose another" not in text_of(answer.text)


def test_only_admins_give_a_contract_source_another_list(
    app: FastAPI, anna: TestClient, ben: TestClient
) -> None:
    source_id = add_list(app, ["https://a.example/1"])
    base = f"/sources/{source_id}"
    waiting = ben.post(f"{base}/upload", files=FILE).headers["location"]
    buttons = ('id="source-list"', f'action="{base}/remove"')
    assert buttons[0] in ben.get(base).text
    assert buttons[1] in ben.get(f"{base}/settings").text

    draft = SourceDraft("list", "My list", contract=True, contract_note="Ms Sample")
    sources_of(app).update(source_id, draft, 1)
    answers = [
        ben.get(f"{base}/list"),
        ben.post(f"{base}/upload", files=FILE),
        ben.post(waiting, data={"url_column": "1"}),  # it came before the agreement
        ben.post(f"{base}/remove"),
        ben.post(f"{base}/remove", data={"sure": "yes"}),
    ]
    for answer in answers:
        assert answer.status_code == 403
        assert "Only admins can change or delete something here" in text_of(answer.text)
    assert [one.url for one in sources_of(app).pages(source_id, PageFilter()).items] == [
        "https://a.example/1"
    ]
    assert buttons[0] not in ben.get(base).text
    assert buttons[1] not in ben.get(f"{base}/settings").text
    assert 'id="source-start"' in ben.get(base).text

    assert buttons[0] in anna.get(base).text
    path = anna.post(f"{base}/upload", files=FILE).headers["location"]
    assert anna.post(path, data={"url_column": "1"}).status_code == 303
    assert anna.post(f"{base}/remove", data={"sure": "yes"}).status_code == 303


def test_a_full_disk(ben: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(path: Path, _: object) -> None:
        path.write_bytes(b"[")
        raise no_space()

    with monkeypatch.context() as patch:
        patch.setattr(uploads_module, "_write", full)
        answers = [ben.post("/sources/upload", files=FILE)]
    set_free(monkeypatch, 10**8 - 1)
    answers.append(ben.post("/sources/upload", files=FILE))
    for answer in answers:
        assert answer.status_code == 507
        assert "no space left on the server" in error_at(answer.text, "file")
    assert list((tmp_path / "uploads").iterdir()) == []


def test_a_text_that_all_rows_share_is_in_memory_only_once(tmp_path: Path) -> None:
    """A small file can say it for 25,000 rows. As one text these took 300 MB."""
    note = "ä" * 1900
    table = Table(["url", "note"], [[f"https://a.example/{n}", note] for n in range(25_000)], 0, 1)
    uploads = Uploads(tmp_path)
    tracemalloc.start()
    try:
        waiting = uploads.find(1, uploads.keep(1, "a", None, table))
        assert waiting
        read = uploads.table(waiting)
        assert tracemalloc.get_traced_memory()[1] < 30_000_000
    finally:
        tracemalloc.stop()
        uploads.drop(waiting.token if waiting else "")
    assert read == table


def test_a_list_leaves_no_thread(tmp_path: Path) -> None:
    uploads = Uploads(tmp_path)
    before = threading.active_count()
    for _ in range(20):
        token = uploads.keep(1, "a", None, read_table("a.txt", b"https://a.example/1"))
    until(lambda: threading.active_count() <= before + 3)  # one for each list that waits
    waiting = uploads.find(1, token)
    assert waiting
    uploads.took(waiting, 7)
    assert (uploads.source_of(1, token), uploads.source_of(2, token)) == (7, None)


def multipart(size: int) -> bytes:
    head = '--x\r\ncontent-disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'
    return head.encode() + b"a" * size + b"\r\n--x--\r\n"


KIND = {"content-type": "multipart/form-data; boundary=x"}


def test_the_limits_of_an_upload(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database)
    # The form around a file of 20 MB has room; the reader then says what is wrong with it.
    answer = ben.post("/sources/upload", content=multipart(20_000_000), headers=KIND)
    assert answer.status_code == 422
    for path in ("/sources/upload", f"/sources/{source_id}/upload"):
        for content in (multipart(20_100_000), iter([multipart(20_100_000)])):
            answer = ben.post(path, content=content, headers=KIND)
            assert answer.status_code == 413
            assert "at most 20 MB" in text_of(answer.text)
    for path in ("/sources", "/sources/uploads", f"/sources/{source_id}/start"):
        assert ben.post(path, content=multipart(70_000), headers=KIND).status_code == 413


def test_a_file_is_only_in_memory_while_it_is_read(
    app: FastAPI, ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """30 uploads of 19 MB at once took 526 MB, although they were read one after the other."""
    order: list[str] = []
    uploads = app.state.uploads

    class Turn:
        def __enter__(self) -> None:
            order.append("turn")

        def __exit__(self, *_: object) -> None:
            order.append("over")

    monkeypatch.setattr(uploads, "reading", Turn())
    read = SpooledTemporaryFile.read

    def reading(self: Any, *given: int) -> Any:
        order.append("read")
        return read(self, *given)

    monkeypatch.setattr(SpooledTemporaryFile, "read", reading)

    assert ben.post("/sources/upload", files=FILE).status_code == 303
    assert order == ["turn", "read", "over"]


def test_what_comes_in_waits_on_the_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``/tmp`` of the container is memory."""
    monkeypatch.setattr(tempfile, "tempdir", None)
    receive_on_disk(tmp_path / "data")
    with tempfile.SpooledTemporaryFile(max_size=1) as file:
        file.write(b"more")
        where = os.readlink(f"/proc/self/fd/{file.fileno()}")
    assert where.startswith(str(tmp_path / "data" / "uploads"))


def test_a_disk_that_is_full_while_a_file_comes_in(
    ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object, **__: object) -> None:
        raise no_space()

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", full)

    answer = ben.post("/sources/upload", files=FILE)

    assert answer.status_code == 507
    assert "The storage is full" in text_of(answer.text)


def test_too_much_text_to_paste(ben: TestClient) -> None:
    """It is in memory at once, unlike a file."""
    nothing = {"file": ("", b"")}
    text = "https://a.example/1\n" * 240_000
    assert ben.post("/sources/upload", data={"text": text}, files=nothing).status_code != 413

    answer = ben.post("/sources/upload", data={"text": text * 2}, files=nothing)

    assert answer.status_code == 413
    assert "Save it as a file" in text_of(answer.text)


def test_an_upload_without_a_login_is_not_read(app: FastAPI, anna: TestClient) -> None:
    body = {"type": "http.request", "body": b"x", "more_body": True}
    headers = {"host": "testserver", "origin": ORIGIN, **KIND}
    for path in ("/sources/upload", "/sources/1/upload"):
        sent, asked = ask(app, path, body, **headers)
        assert (sent[0]["status"], asked) == (303, 0)


# The start


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []
    monkeypatch.setattr(Dispatcher, "wake", lambda _: calls.append(True))
    return calls


READ = {
    **{"which": "unread", "format": "text", "mode": "browser", "languages": "de, en"},
    **{"pages_per_minute": "30", "pages_at_once": "4"},
}


def test_the_start(app: FastAPI, ben: TestClient, wakes: list[bool]) -> None:
    source_id = add_list(app, [f"https://a.example/{n}" for n in range(150)])
    page = ben.get(f"/sources/{source_id}/start").text
    assert "150 pages" in text_of(page)
    assert "There is no worker" in text_of(page)
    assert "Tell an admin" in text_of(page)
    assert "contract" not in page

    ready_worker(workers_of(app), "One")
    ready_worker(workers_of(app), "Two", browser=False)
    page = text_of(ben.get(f"/sources/{source_id}/start").text)
    assert "150 pages · takes at least 2 minutes" in page  # 60 a minute from two addresses
    for change, text in (
        ({"mode": "browser"}, "at least 5 minutes"),
        ({"pages_per_minute": "1"}, "at least 75 minutes"),
        ({"pages_per_minute": "1", "mode": "browser"}, "at least 2 hours"),
        ({"pages_per_minute": "x"}, "at least 2 minutes"),
    ):
        values = {**READ, "mode": "auto", "pages_per_minute": "60"} | change
        if change == {"mode": "browser"}:
            values["pages_per_minute"] = "30"
        part = ben.get(f"/sources/{source_id}/start", params=values, headers=HTMX)
        assert text in text_of(part.text)
        assert "<form" not in part.text

    answer = ben.post(f"/sources/{source_id}/start", data=READ)
    assert answer.headers["location"] == f"/sources/{source_id}/runs"
    assert wakes == [True]
    assert "0 of 150 pages finished" in text_of(ben.get(answer.headers["location"]).text)
    source = sources_of(app).get(source_id)
    assert (source.format, source.mode, source.languages) == ("text", "browser", ["de", "en"])
    (run,) = queue_of(app).runs(source_id=source_id)
    assert (run.pages_per_minute, run.pages_at_once, run.created_by) == (30, 4, 2)

    # Two clicks are one run.
    again = ben.post(f"/sources/{source_id}/start", data=READ)
    assert "are being read already" in text_of(go(ben, again))
    assert len(queue_of(app).runs(source_id=source_id)) == 1


def test_the_requests_of_a_worker_are_in_the_estimate(app: FastAPI, ben: TestClient) -> None:
    source_id = add_list(app, [f"https://a.example/{n}" for n in range(600)])
    ready_worker(workers_of(app), "One", rate_limit=60)

    def estimate(per_minute: str, at_once: str) -> str:
        values = READ | {"mode": "auto", "pages_per_minute": per_minute, "pages_at_once": at_once}
        return text_of(ben.get(f"/sources/{source_id}/start", params=values, headers=HTMX).text)

    assert "at least 10 minutes" in estimate("60", "8")
    # 42 of the 60 requests are for the harvester, and a batch takes three of them.
    assert "at least 3 minutes" in estimate("6000", "50")
    assert "at least 43 minutes" in estimate("60", "1")


def test_two_clicks_at_the_same_moment(app: FastAPI, ben: TestClient, wakes: list[bool]) -> None:
    source_id = add_list(app, ["https://a.example/1"])
    calls: list[Callable[[], object]] = [
        lambda: ben.post(f"/sources/{source_id}/start", data=READ).status_code
    ]
    assert in_parallel(calls * 2) == [303, 303]
    assert len(queue_of(app).runs(source_id=source_id)) == 1


def test_a_start_that_does_not_work(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database)
    assert ben.get(f"/sources/{source_id}/start").headers["location"] == f"/sources/{source_id}"
    answer = ben.post(f"/sources/{source_id}/start", data=READ)
    assert answer.status_code == 409
    assert "Tick some pages first" in text_of(answer.text)

    sources_of(app).decide_node(source_id, "school.example/", "", True)
    for name, value, text in (
        ("pages_per_minute", "0", "1 to 6000"),
        ("languages", "klingon", "at most 5"),
        ("pages_at_once", "", "1 to 200"),
    ):
        answer = ben.post(f"/sources/{source_id}/start", data=READ | {name: value})
        assert answer.status_code == 422
        assert text in error_at(answer.text, name)
        assert '<details class="more" id="more" open>' in answer.text
    assert ben.post(f"/sources/{source_id}/start", data=READ | {"mode": "x"}).status_code == 422
    queue_of(app).changing_sources.add(source_id)
    assert ben.post(f"/sources/{source_id}/start", data=READ).status_code == 409
    assert queue_of(app).runs() == []


# Settings and contract mode


def settings(source: Any, **changes: str) -> dict[str, str]:
    return {
        **{"name": source.name, "start_url": source.start_url, "overview_urls": ""},
        **{"scope": source.scope, "max_pages": "500", "depth": "3"},
        **(READ | changes),
    }


def test_the_settings(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database)
    page = ben.get(f"/sources/{source_id}/settings").text
    assert 'value="10000"' in page
    changes = {"name": "New name", "overview_urls": "a.example/x\r\n b.example/y"}
    form = settings(sources_of(app).get(source_id), **changes)
    page = go(ben, ben.post(f"/sources/{source_id}/settings", data=form))
    assert "Saved." in text_of(page)
    source = sources_of(app).get(source_id)
    assert (source.name, source.max_pages, source.depth) == ("New name", 500, 3)
    assert source.overview_urls == ["https://a.example/x", "https://b.example/y"]
    answer = ben.post(f"/sources/{source_id}/settings", data=form | {"max_pages": "0"})
    assert "1 to 200000" in error_at(answer.text, "max_pages")
    assert 'value="New name"' in answer.text


def test_only_admins_set_contract_mode(
    app: FastAPI, anna: TestClient, ben: TestClient, database: Database, wakes: list[bool]
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    form = settings(
        sources_of(app).get(source_id), contract="on", contract_note="Ms Sample, 2026-12-03"
    )
    paths = [f"/sources/{source_id}/{one}" for one in ("settings", "start")]

    for path in paths:
        assert "contract" not in ben.get(path).text
        answer = ben.post(path, data=form)  # made by hand
        assert answer.status_code == 403
        assert "Only admins" in text_of(answer.text)
        assert "contract_note" in anna.get(path).text
    assert not sources_of(app).get(source_id).contract
    answer = anna.post(paths[0], data=form | {"contract_note": ""})
    assert "who has agreed" in error_at(answer.text, "contract_note")
    assert anna.post(paths[0], data=form).status_code == 303
    assert sources_of(app).get(source_id).contract

    # From now on a user cannot change the source, but start it as it is.
    page = ben.get(paths[0]).text
    assert "Only admins can change something here" in text_of(page)
    assert 'name="mode"' not in page
    assert ben.post(paths[0], data=settings(sources_of(app).get(source_id))).status_code == 403
    assert "You can start" in text_of(ben.get(paths[1]).text)
    assert ben.post(paths[1], data={"which": "unread"}).status_code == 303
    (run,) = queue_of(app).runs()
    assert run.contract


# The end


def test_removing_a_source(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database, name="<i>School")
    path = f"/sources/{source_id}/remove"
    page = ben.post(path).text  # without a script the question is a page of its own
    assert "Delete &lt;i&gt;School?" in page
    assert sources_of(app).list_sources()
    page = go(ben, ben.post(path, data={"sure": "yes"}))
    assert "The source has been deleted." in text_of(page)
    assert sources_of(app).list_sources() == []
    assert ben.get(f"/sources/{source_id}").status_code == 404
    assert ben.post(path, data={"sure": "yes"}).status_code == 404


def test_a_source_in_use_is_not_removed(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    add_discovery(database, clock, source_id, state="running", finished_at=None)
    answer = ben.post(f"/sources/{source_id}/remove", data={"sure": "yes"})
    assert answer.status_code == 409
    assert "Stop that first" in text_of(answer.text)


def test_a_long_removal(
    app: FastAPI,
    ben: TestClient,
    database: Database,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It goes on in the background; one that was broken off can be started again."""
    source_id = add_website(app, database)
    go_on, begun = threading.Event(), threading.Event()
    real = SourceService._delete_pages

    def slow(self: SourceService, some: Any) -> int:
        begun.set()
        assert go_on.wait(WAIT)
        return real(self, some)

    monkeypatch.setattr(SourceService, "_delete_pages", slow)
    monkeypatch.setattr("harvester.ui.removals._WAIT", 0.05)
    path = f"/sources/{source_id}/remove"
    page = go(ben, ben.post(path, data={"sure": "yes"}))
    assert begun.wait(WAIT)
    assert "Being deleted" in text_of(page)
    assert f'href="/sources/{source_id}"' not in page
    for one in ("", "/results", "/runs", "/settings", "/start"):
        assert ben.get(f"/sources/{source_id}{one}").headers["location"] == "/sources"
    assert ben.post(f"/sources/{source_id}/view", headers=HTMX).headers["hx-redirect"] == "/sources"
    # Once more while it is at work: no second one, and no error.
    assert ben.post(path, data={"sure": "yes"}).status_code == 303
    go_on.set()
    until(lambda: not sources_of(app).list_sources())

    broken = add_website(app, database)
    with database.write() as session:
        source = session.get(Source, broken)
        assert source
        source.removing_at = clock()
    assert "Not fully deleted" in text_of(ben.get("/sources").text)
    page = go(ben, ben.post(f"/sources/{broken}/remove", data={"sure": "yes"}))
    until(lambda: not sources_of(app).list_sources())


# Runs


def test_the_runs_of_a_source(app: FastAPI, ben: TestClient, wakes: list[bool]) -> None:
    first, second = (add_list(app, [f"https://a.example/{n}"], f"List {n}") for n in (1, 2))
    runs = [sources_of(app).start_run(one, 2, only_unread=True) for one in (first, second)]
    path = f"/sources/{first}/runs"
    page = ben.get(path).text
    assert f'id="job-reading-{runs[0]}"' in page
    assert f'id="job-reading-{runs[1]}"' not in page
    assert f'id="job-reading-{runs[0]}"' in ben.get(f"{path}/live", headers=HTMX).text
    # The buttons lead back here.
    answer = ben.post(f"/jobs/reading/{runs[0]}/pause", data={"next": path})
    assert answer.headers["location"] == path
    assert "Paused" in text_of(ben.get(f"/sources/{first}").text)
    head = ben.get(f"/sources/{first}/head?tab=results", headers=HTMX).text
    assert "Read pages Paused" in text_of(head)


def test_an_unknown_source(ben: TestClient) -> None:
    for path in ("", "/results", "/runs", "/settings", "/start", "/list", "/results/1"):
        assert ben.get(f"/sources/99{path}").status_code == 404
        assert ben.get(f"/sources/x{path}").status_code == 404
    for path in ("view", "decide", "discover", "start", "settings", "files"):
        data = {"format": "csv", "take": "a.example/", "which": "all"} | READ
        assert ben.post(f"/sources/99/{path}", data=data).status_code in (303, 404), path


def test_busy_is_an_answer(app: FastAPI, ben: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id = add_list(app, ["https://a.example/1"])
    path = ben.post(
        f"/sources/{source_id}/upload", files={"file": ("a.txt", b"a.example/2")}
    ).headers["location"]

    def busy(*_: object, **__: object) -> None:
        raise SourceBusyError

    monkeypatch.setattr(SourceService, "replace_list", busy)
    answer = ben.post(path, data={"url_column": "0"})
    assert answer.status_code == 409
    assert ben.get(path).status_code == 200

    monkeypatch.setattr(SourceService, "update", busy)
    for page in ("settings", "start"):
        answer = ben.post(f"/sources/{source_id}/{page}", data=READ | {"name": "N", "which": "all"})
        assert answer.status_code == 409, page
        assert CATALOGUES["en"]["problem.source_in_use"] in answer.text


def test_a_page_of_a_source_that_is_gone(ben: TestClient) -> None:
    """The page is still open somewhere: it goes to the list and does not say that the Harvester
    does not answer."""
    for path in ("head?tab=results", "results/live", "tree?node=a.example/"):
        answer = ben.get(f"/sources/99/{path}", headers=HTMX)
        assert (answer.status_code, answer.headers["hx-redirect"]) == (204, "/sources"), path
    for path in ("view", "decide", "files"):
        data = {"take": "a.example/", "format": "csv"}
        answer = ben.post(f"/sources/99/{path}", data=data, headers=HTMX)
        assert (answer.status_code, answer.headers["hx-redirect"]) == (204, "/sources"), path


def test_a_website_that_only_answers_without_encryption(
    app: FastAPI, anna: TestClient, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database, [])
    path = f"/sources/{source_id}"

    def search_failed(code: str) -> str:
        add_discovery(database, clock, source_id, state="failed", error_code=code)
        return ben.get(path).text

    assert 'id="search-http"' not in search_failed("bot_protection")
    page = search_failed("connection_error")
    assert "The website may only answer at http://" in text_of(page)
    assert f'action="{path}/discover/http"' in page

    service = sources_of(app)
    draft = SourceDraft(
        "website", "School", start_url=SITE, contract=True, contract_note="Ms Sample"
    )
    service.update(source_id, draft, 1)
    assert 'id="search-http"' not in ben.get(path).text
    assert ben.post(f"{path}/discover/http").status_code == 403
    assert service.get(source_id).start_url == SITE

    assert 'id="search-http"' in anna.get(path).text
    assert anna.post(f"{path}/discover/http").headers["location"] == path
    source = service.get(source_id)
    assert source.start_url == SITE.replace("https", "http")
    assert (source.contract, source.contract_note) == (True, "Ms Sample")
    add_discovery(database, clock, source_id, state="failed", error_code="connection_error")
    assert 'id="search-http"' not in anna.get(path).text


def list_with(rows: int) -> dict[str, tuple[str, bytes]]:
    lines = ["Titel;URL", "a;https://a.example/1", *["b;keine"] * rows]
    return {"file": ("a.csv", "\n".join(lines).encode())}


@pytest.mark.parametrize(
    ("rows", "words"),
    [
        (1, "1 row has no valid address, so it was left out. It is row 3."),
        (2, "2 rows have no valid address, so they were left out. They are the rows 3, 4."),
        (12, "The first ones are the rows 3, 4, 5, 6, 7, 8, 9, 10, 11, 12."),
    ],
)
def test_the_rows_that_were_left_out_are_named(ben: TestClient, rows: int, words: str) -> None:
    path = ben.post("/sources/upload", files=list_with(rows)).headers["location"]
    data = {"name": "L", "url_column": "1", "title_column": "0", "others": "on"}
    page = ben.get(ben.post(path, data=data).headers["location"]).text
    assert words in text_of(page)


def test_half_a_character_in_an_upload(ben: TestClient) -> None:
    content = b'[{"url": "https://a.example/1", "note \\ud83d": "cut \\ud83d"}]'
    path = ben.post("/sources/upload", files={"file": ("a.json", content)}).headers["location"]
    assert "cut ?" in text_of(ben.get(path).text)
    data = {"name": "L", "url_column": "0", "title_column": "", "others": "on"}
    source = ben.post(path, data=data).headers["location"].partition("?")[0]
    assert "note ?" in text_of(ben.get(f"{source}/metadata").text)


def test_a_list_too_deep_in_a_file(ben: TestClient) -> None:
    content = b'{"data": {"items": [{"url": "https://a.example/1"}]}}'
    answer = ben.post("/sources/upload", files={"file": ("a.json", content)})
    assert answer.status_code == 422
    assert "at the top of this file or one level below" in text_of(answer.text)

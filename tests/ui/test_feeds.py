"""The stable links: their page, and what other programs get at the address."""

import asyncio
import json
import re
import tracemalloc
from collections.abc import Callable, Iterator, MutableMapping
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.feeds.service import MAX_FEEDS, FeedService
from harvester.logging import configure_logging
from harvester.sources.models import Page, Source
from ui.conftest import MakeApp, browse, error_at, text_of
from ui.source_data import SITE, add_records, add_website, compute, until

URLS: Final = [f"{SITE}articles/{n}" for n in (1, 2, 3)]
type Ask = Callable[..., Any]


@pytest.fixture
def feeds(app: FastAPI) -> Iterator[FeedService]:
    service = app.state.feeds
    assert isinstance(service, FeedService)
    yield service
    service.stop()


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock) -> int:
    source_id = add_website(app, database, name="Süd-Schule")
    add_records(database, clock, source_id, URLS)
    with database.write() as session:
        session.execute(update(Page).values(decision="selected"))
    compute(app)
    return source_id


def new_link(client: TestClient, source_id: int, **form: str) -> str:
    """Make a link; returns its address."""
    answer = client.post(
        f"/sources/{source_id}/feeds", data={"name": "Suche", "format": "json"} | form
    )
    assert answer.status_code == 200, text_of(answer.text)
    match = re.search(r'<code id="feed-address"[^>]*>(.*?)</code>', answer.text)
    assert match
    return match[1]


@pytest.fixture
def link(ben: TestClient, feeds: FeedService, school: int) -> str:
    """The path of one whose file is there."""
    path = new_link(ben, school).removeprefix("http://testserver")
    feeds.start()
    until(lambda: feeds.list(school)[0].as_of)
    return path


# The page


def test_a_link_is_shown_once(ben: TestClient, feeds: FeedService, school: int) -> None:
    base = f"/sources/{school}"
    assert f'href="{base}/feeds"' in ben.get(f"{base}/results").text
    page = text_of(ben.get(f"{base}/feeds").text)
    assert "without logging in" in page

    address = new_link(ben, school, content="on")

    assert re.fullmatch(r"http://testserver/feeds/[A-Za-z0-9_-]{43}", address)
    (view,) = feeds.list(school)
    assert (view.options.content, view.options.base_url) == (True, "http://testserver")
    page = ben.get(f"{base}/feeds").text
    assert "Suche" in text_of(page)
    assert "not used yet" in text_of(page)
    assert address.rpartition("/")[2] not in page + ben.get(f"{base}/results").text


@pytest.mark.parametrize(
    ("domain", "headers", "start"),
    [
        ("harvester.example", {}, "https://harvester.example/"),
        (
            "",
            {"host": "192.0.2.7:8090", "origin": "http://192.0.2.7:8090"},
            "http://192.0.2.7:8090/",
        ),
        ("", {"x-forwarded-proto": "https"}, "https://testserver/"),
    ],
)
def test_the_address_as_others_reach_it(
    make_app: MakeApp, database: Database, domain: str, headers: dict[str, str], start: str
) -> None:
    app = make_app(domain=domain)
    token = app.state.accounts.complete_setup("Anna", "correct horse", None)
    anna = browse(app, token=token)
    source_id = add_website(app, database)
    data = {"name": "A", "format": "csv"}
    page = anna.post(f"/sources/{source_id}/feeds", data=data, headers=headers).text
    assert f">{start}feeds/" in page
    assert ("is not encrypted" in text_of(page)) == start.startswith("http://")


def test_a_link_needs_a_name_and_a_format(ben: TestClient, feeds: FeedService, school: int) -> None:
    path = f"/sources/{school}/feeds"
    answer = ben.post(path, data={"name": " ", "format": "csv", "content": "on"})
    assert (answer.status_code, error_at(answer.text, "name")) == (422, "Enter a name.")
    assert ben.post(path, data={"name": "x" * 101, "format": "csv"}).status_code == 422
    assert ben.post(path, data={"name": "A", "format": "zip"}).status_code == 422
    assert feeds.list(school) == []


def test_there_is_a_limit(ben: TestClient, feeds: FeedService, school: int) -> None:
    for _ in range(MAX_FEEDS):
        new_link(ben, school)
    page = ben.get(f"/sources/{school}/feeds").text
    assert 'name="format"' not in page
    answer = ben.post(f"/sources/{school}/feeds", data={"name": "A", "format": "csv"})
    assert answer.status_code == 409
    assert "Switch one off" in text_of(answer.text)


def test_switching_off_asks_first(
    app: FastAPI, ben: TestClient, feeds: FeedService, link: str, school: int
) -> None:
    (view,) = feeds.list(school)
    path = f"/sources/{school}/feeds/{view.id}/revoke"
    answer = ben.post(path, data={"sure": ""})
    assert "Switch off the link" in text_of(answer.text)
    assert browse(app).get(link).status_code == 200
    answer = ben.post(path, data={"sure": "yes"})
    assert answer.headers["location"] == f"/sources/{school}/feeds"
    assert browse(app).get(link).status_code == 404
    assert ben.post(path, data={"sure": "yes"}).status_code == 404


def test_a_contract_source(
    anna: TestClient, ben: TestClient, database: Database, feeds: FeedService, school: int
) -> None:
    new_link(anna, school)
    with database.write() as session:
        session.execute(update(Source).values(contract=True, contract_note="x"))
    path = f"/sources/{school}/feeds"
    page = ben.get(path).text
    assert 'name="format"' not in page
    assert "Switch off" not in text_of(page)
    assert "Only admins" in text_of(page)
    assert ben.post(path, data={"name": "A", "format": "csv"}).status_code == 403
    (view,) = feeds.list(school)
    assert ben.post(f"{path}/{view.id}/revoke", data={"sure": "yes"}).status_code == 403
    new_link(anna, school)
    assert len(feeds.list(school)) == 2


def test_a_contract_stops_the_links(
    app: FastAPI,
    anna: TestClient,
    ben: TestClient,
    feeds: FeedService,
    link: str,
    school: int,
) -> None:
    settings, path = f"/sources/{school}/settings", f"/sources/{school}/feeds"
    warning = "1 stable link of this source stops"
    assert warning in text_of(anna.get(settings).text)
    assert warning not in text_of(ben.get(settings).text)  # who cannot switch it on
    form = {"name": "School", "start_url": SITE, "scope": "host", "max_pages": "9", "depth": "1"}
    form |= {"format": "text", "mode": "auto", "pages_per_minute": "60", "pages_at_once": "8"}
    form |= {"contract": "on", "contract_note": "Mail"}
    assert anna.post(settings, data=form).status_code == 303
    assert browse(app).get(link).status_code == 404
    assert warning not in text_of(anna.get(settings).text)

    page = ben.get(path).text
    assert "Stopped" in text_of(page)
    (view,) = feeds.list(school)
    assert f"{view.id}/resume" not in page
    assert ben.post(f"{path}/{view.id}/resume").status_code == 403
    assert f"{path}/{view.id}/resume" in anna.get(path).text
    answer = anna.post(f"{path}/{view.id}/resume")
    assert (answer.status_code, answer.headers["location"]) == (303, path)
    until(lambda: feeds.list(school)[0].as_of)
    assert browse(app).get(link).status_code == 200
    assert "Stopped" not in text_of(anna.get(path).text)
    assert anna.post(f"{path}/{view.id}/resume").status_code == 303  # two clicks


# The address


def test_what_a_program_gets(
    app: FastAPI, link: str, school: int, clock: Clock, feeds: FeedService, ben: TestClient
) -> None:
    answer = browse(app).get(link, headers={"origin": ""})
    assert answer.status_code == 200
    assert len(answer.json()["records"]) == 3
    headers = answer.headers
    assert headers["content-type"] == "application/json"
    assert headers["x-robots-tag"] == "noindex"
    assert headers["cache-control"] == "private, no-cache"
    assert headers["content-disposition"] == 'attachment; filename="sued-schule.json"'
    assert headers["last-modified"] == "Thu, 24 Dec 2026 10:28:00 GMT"
    assert "set-cookie" not in headers
    assert headers["x-content-type-options"] == "nosniff"
    part = browse(app).get(link, headers={"range": "bytes=0-9"})
    assert (part.status_code, len(part.content)) == (206, 10)
    assert part.headers["cache-control"] == "private, no-cache"
    page = text_of(ben.get(f"/sources/{school}/feeds").text)
    assert "used 2 times" in page


def test_a_file_of_500_mb_is_not_held_in_memory(
    app: FastAPI, feeds: FeedService, link: str, tmp_path: Path
) -> None:
    feeds.stop()
    size = 500 * 1024 * 1024
    (path,) = tmp_path.rglob("feeds/*.json")
    with path.open("r+b") as file:
        file.truncate(size)  # holes, which take no space on the disk
    sent = [0, 0]  # bytes, and the longest part

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(60)
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        part = len(message.get("body", b""))
        sent[:] = sent[0] + part, max(sent[1], part)

    scope = {
        **{"type": "http", "method": "GET", "path": link, "raw_path": link.encode()},
        **{"query_string": b"", "headers": [(b"host", b"testserver")], "scheme": "http"},
        **{"client": ("127.0.0.1", 1), "server": ("testserver", 80), "http_version": "1.1"},
        **{"root_path": "", "asgi": {"version": "3.0"}},
    }
    tracemalloc.start()
    asyncio.run(app(scope, receive, send))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert sent[0] == size
    assert sent[1] <= 1024 * 1024
    assert peak < 20 * 1024 * 1024


def test_nothing_new(app: FastAPI, link: str, clock: Clock) -> None:
    client = browse(app)
    for path in (link, f"{link}?since=2026-12-01"):
        etag = client.get(path).headers["etag"]
        for sent in (etag, f'"x", W/{etag}', "*"):
            answer = client.get(path, headers={"if-none-match": sent})
            assert (answer.status_code, answer.content) == (304, b"")
            assert answer.headers["etag"] == etag
            assert answer.headers["cache-control"] == "private, no-cache"
        as_of = clock() - timedelta(minutes=2)
        # Only our own date counts: the clock of a program says nothing about our file.
        second = timedelta(seconds=1)
        for moment, status in ((as_of, 304), (as_of - second, 200), (as_of + second, 200)):
            known = {"if-modified-since": format_datetime(moment, usegmt=True)}
            assert client.get(path, headers=known).status_code == status
            assert client.get(path, headers=known | {"if-none-match": '"x"'}).status_code == 200
        assert client.get(path, headers={"if-modified-since": "x"}).status_code == 200
    assert client.get(link).headers["etag"] != etag


def test_since(app: FastAPI, link: str) -> None:
    client = browse(app)
    for since, count in (("2026-12-24", 3), ("2026-12-24T10:31:00Z", 0), ("2026-12-25", 0)):
        answer = client.get(link, params={"since": since})
        assert answer.status_code == 200
        assert len(answer.json()["records"]) == count, since
        assert answer.headers["last-modified"] == "Thu, 24 Dec 2026 10:28:00 GMT"
        assert answer.headers["x-robots-tag"] == "noindex"
        assert answer.headers["content-type"] == "application/json"
        assert "sued-schule" in answer.headers["content-disposition"]
    for bad in ("", "yesterday"):
        answer = client.get(link, params={"since": bad})
        assert answer.status_code == 400
        assert "2026-12-01" in answer.text


def test_only_the_head_and_a_part_that_is_not_there(app: FastAPI, link: str) -> None:
    client = browse(app)
    for path in (link, f"{link}?since=2026-12-01"):
        whole, head = client.get(path), client.head(path)
        assert (head.status_code, head.content) == (200, b"")
        names = ("etag", "last-modified", "content-type", "content-disposition", "x-robots-tag")
        assert [head.headers[one] for one in names] == [whole.headers[one] for one in names]
    assert client.head(link).headers["content-length"] == str(len(client.get(link).content))
    assert "content-length" not in client.head(f"{link}?since=2026-12-01").headers
    known = {"if-none-match": client.get(link).headers["etag"]}
    assert client.head(link, headers=known).status_code == 304
    answer = client.get(link, headers={"range": "bytes=99999999-"})
    assert (answer.status_code, answer.headers["x-robots-tag"]) == (416, "noindex")


@pytest.mark.parametrize("more", ["", "?since=2026-12-01"])
def test_a_link_that_is_switched_off_while_it_is_answered(
    app: FastAPI, link: str, school: int, monkeypatch: pytest.MonkeyPatch, more: str
) -> None:
    open_ = FeedService.open

    def late(self: FeedService, token: str) -> Any:
        found = open_(self, token)
        self.revoke(school, self.list(school)[0].id, 1)
        return found

    monkeypatch.setattr(FeedService, "open", late)
    answer = browse(app).get(link + more)
    assert (answer.status_code, answer.headers["x-robots-tag"]) == (404, "noindex")


def test_unknown_and_revoked_links_look_alike(
    app: FastAPI, ben: TestClient, feeds: FeedService, link: str, school: int
) -> None:
    feeds.revoke(school, feeds.list(school)[0].id, 1)
    client = browse(app)
    answers = [client.get(one) for one in (link, "/feeds/" + "x" * 43, "/feeds/x")]
    answers += [client.get(f"{link}?since=x"), ben.get(link)]
    for answer in answers:
        assert (answer.status_code, answer.text) == (404, answers[0].text)
        assert dict(answer.headers) == dict(answers[0].headers)
        assert answer.headers["cache-control"] == "no-store"
        assert link not in answer.text


def test_too_early_and_too_often(
    app: FastAPI, ben: TestClient, feeds: FeedService, school: int
) -> None:
    path = new_link(ben, school).removeprefix("http://testserver")
    client = browse(app)
    answer = client.get(path)
    assert (answer.status_code, answer.headers["retry-after"]) == (503, "10")
    for _ in range(59):
        client.get(path)
    answer = client.get(path)
    assert (answer.status_code, answer.headers["retry-after"]) == (429, "60")
    assert "set-cookie" not in answer.headers


# The address is a secret


@pytest.mark.parametrize("before", ["/feeds/", "//feeds/", "/Feeds/", "/feed/", "/x/feeds/"])
def test_no_log_line_has_the_address(
    app: FastAPI,
    feeds: FeedService,
    link: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    before: str,
) -> None:
    feeds.stop()
    capsys.readouterr()  # until now it may have said, not as JSON, that the file is there
    configure_logging("DEBUG", "json")
    token, client = link.rpartition("/")[2], browse(app)
    path = f"http://testserver{before}{token}"
    for more in ("", "/", "/more", "?since=2026-12-24", f"?token={token}", "%20"):
        page = client.get(f"{path}{more}").text
        assert token not in page  # nor an error page, whose forms bring the path along
    client.post(path)
    client.head(path)

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(FeedService, "open", broken)
    assert token not in client.get(path).text

    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    assert len([line for line in lines if line["event"] == "request"]) == 9
    assert token not in out
    if before == "/feeds/":
        assert "request_failed" in out
        assert {line["path"] for line in lines if line["event"] == "request"} == {"/feeds/…"}


def test_what_a_user_does_is_logged_without_the_address(
    ben: TestClient,
    feeds: FeedService,
    school: int,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    configure_logging("DEBUG", "json")
    token = new_link(ben, school).rpartition("/")[2]
    feeds.start()
    until(lambda: feeds.list(school)[0].as_of)
    feeds.revoke(school, feeds.list(school)[0].id, 1)
    out = capsys.readouterr().out
    assert "feed_created" in out
    assert "feed_built" in out
    assert "feed_revoked" in out
    assert token not in out
    stored = b"".join(path.read_bytes() for path in tmp_path.glob("harvester.db*"))
    assert token.encode() not in stored

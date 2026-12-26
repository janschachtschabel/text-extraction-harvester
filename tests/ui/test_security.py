"""What holds for every answer and every form, whatever the page."""

import asyncio
import json
import re
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from typing import Any, Final

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy.exc import OperationalError
from starlette.responses import Response
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.errors import BusyError
from harvester.accounts.service import AccountService
from harvester.app import create_public_app
from harvester.db import Database
from harvester.logging import configure_logging
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.ui import forms, security
from harvester.ui.security import is_local_path
from harvester.ui.session import admin_user, current_user
from speed import WAIT
from ui.conftest import NEW, PASSWORD, MakeApp, browse, text_of
from ui.source_data import SITE, add_records, add_website, sources_of

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def break_database(monkeypatch: pytest.MonkeyPatch, method: str, code: int) -> None:
    """Let ``AccountService.<method>`` fail as SQLite does with this error code."""

    def broken(*_: object, **__: object) -> None:
        error = sqlite3.OperationalError("secret detail of the driver")
        error.sqlite_errorcode = code
        raise OperationalError("SELECT secret", {}, error)

    monkeypatch.setattr(AccountService, method, broken)


def test_every_answer_carries_the_headers(
    app: FastAPI, anna: TestClient, ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {
        200: anna.get("/"),
        303: browse(app).get("/"),
        401: browse(app).post("/login", data={"name": "Anna", "password": "x"}),
        403: ben.get("/users"),
        404: anna.get("/nowhere"),
        405: anna.get("/logout"),
        413: anna.post("/account/password", content=b"x" * 70_000),
        422: anna.post("/users"),
    }
    with monkeypatch.context() as patch:
        patch.setattr(AccountService, "list_users", lambda _: 1 / 0)
        answers[500] = anna.get("/users")

    for status, answer in answers.items():
        assert answer.status_code == status
        assert answer.headers["content-security-policy"] == CSP
        assert answer.headers["referrer-policy"] == "same-origin"
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["cache-control"] == "no-store"
    assert "allow" in answers[405].headers
    assert "Traceback" not in answers[500].text
    assert "ZeroDivisionError" not in answers[500].text


def test_no_page_has_inline_code(
    app: FastAPI, anna: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    source = f"/sources/{source_id}"
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    add_records(database, clock, source_id, [SITE])
    paths = [
        "/",
        "/users",
        "/workers",
        "/workers/new",
        "/llm",
        "/llm/new",
        "/jobs",
        "/account",
        "/nowhere",
    ]
    paths += ["/sources", "/sources/new", source]
    paths += [f"{source}/{one}" for one in ("start", "runs", "settings", "results", "results/1")]
    for path in paths:
        page = anna.get(path).text
        assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", page), path


def test_static_files(visitor: TestClient) -> None:
    for name in ("ui.css", "ui.js", "htmx-2.0.11.min.js", "icon.svg"):
        answer = visitor.get(f"/static/{name}")
        assert answer.status_code == 200
        assert answer.headers["content-security-policy"] == CSP
        assert answer.headers["cache-control"] == "no-cache"  # asks each time whether it is new
        etag = answer.headers["etag"]
        assert visitor.get(f"/static/{name}", headers={"if-none-match": etag}).status_code == 304
    for path in ("/static/", "/static/none.css", "/static/..%2fapp.py"):
        assert visitor.get(path).status_code == 404


# Where a form may come from


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({"sec-fetch-site": "same-origin"}, True),
        ({"sec-fetch-site": "same-origin", "origin": "null"}, True),
        ({"sec-fetch-site": "same-site", "origin": "http://testserver"}, False),
        ({"sec-fetch-site": "cross-site", "origin": "http://testserver"}, False),
        ({"sec-fetch-site": "none"}, False),
        ({"origin": "http://testserver"}, True),
        ({"origin": "https://testserver"}, True),  # TLS ends at the proxy
        ({"origin": "http://testserver:80"}, True),
        ({"origin": "http://testserver:8090"}, False),
        ({"origin": "http://evil.example"}, False),
        ({"origin": "http://testserver@evil.example"}, False),
        ({"origin": "null"}, False),
        ({"origin": "http://[::1"}, False),
        ({}, False),
    ],
)
def test_a_form_must_come_from_this_page(
    app: FastAPI, anna: TestClient, headers: dict[str, str], allowed: bool
) -> None:
    client = TestClient(app, follow_redirects=False)

    answer = client.post("/language", data={"language": "de"}, headers=headers)

    assert answer.status_code == (303 if allowed else 403)


def test_an_ip_address_with_a_port(app: FastAPI, anna: TestClient) -> None:
    client = TestClient(app, base_url="http://203.0.113.7:8090", follow_redirects=False)

    for origin, status in (("http://203.0.113.7:8090", 303), ("http://203.0.113.7", 403)):
        answer = client.post("/language", data={"language": "de"}, headers={"origin": origin})
        assert answer.status_code == status


OUR_FORM = {
    "host": "testserver",
    "origin": "http://testserver",
    "content-type": "application/x-www-form-urlencoded",
}
LEFT = {"type": "http.disconnect"}


def ask(
    app: FastAPI, path: str, body: dict[str, Any], *, method: str = "POST", **headers: str
) -> tuple[list[dict[str, Any]], int]:
    """A request below the level of a client: the messages of the answer, and how often the app
    asked for a part of the body; it gets ``body`` each time."""
    sent: list[dict[str, Any]] = []
    asked = 0

    async def counted_receive() -> Any:
        nonlocal asked
        asked += 1
        return body

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
        "client": ("192.0.2.1", 1),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, counted_receive, send))
    return sent, asked


def test_a_foreign_form_is_refused_before_its_body_is_read(app: FastAPI, anna: TestClient) -> None:
    sent, asked = ask(app, "/login", LEFT, **{**OUR_FORM, "origin": "http://evil.example"})

    assert sent[0]["status"] == 403
    assert asked == 0


def test_a_browser_that_leaves_is_no_error(
    app: FastAPI, anna: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO", "json")

    sent, asked = ask(app, "/login", LEFT, **OUR_FORM)

    assert (sent, asked) == ([], 1)
    assert "request_failed" not in capsys.readouterr().out


def test_the_host_header_does_not_change_the_path(app: FastAPI, accounts: AccountService) -> None:
    """A user with a start password may only open the own account."""
    accounts.complete_setup("Anna", PASSWORD, None)
    _, start = accounts.create_user("Ben", "user")
    client = browse(app, token=accounts.log_in("Ben", start, "a"))

    for host in ("testserver/account?", "testserver/account#", "[::1", "a b"):
        answer = client.get("/", headers={"host": host})
        assert (answer.status_code, answer.headers["location"]) == (303, "/account")


# The size and the shape of a body


@pytest.mark.parametrize("path", ["/login", "/account/password", "/users", "/users/1/role"])
def test_a_large_body_is_refused(anna: TestClient, path: str) -> None:
    chunks = [b"password=" + b"x" * 40_000, b"x" * 40_000]

    for content in (b"".join(chunks), iter(chunks)):  # the second one without Content-Length
        answer = anna.post(
            path,
            content=content,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert answer.status_code == 413
        assert "too large" in text_of(answer.text)


def test_every_route_with_files_takes_large_ones(app: FastAPI) -> None:
    """A new one that is missing in `_limits_of` fails here."""
    paths = {
        one.path
        for one in iter_route_contexts(app.routes)
        if isinstance(one.original_route, APIRoute)
        and one.path
        and {forms._sent_upload, forms._sent_uploads} & set(_calls(one.dependant))
    }
    assert {"/orders", "/sources/upload", "/sources/{source_id}/rules/upload"} <= paths
    for path in paths:
        assert security._limits_of(re.sub(r"\{\w+\}", "1", path))[0] > 1_000_000, path


@pytest.mark.parametrize("part", ["words", "places"])
def test_the_forms_of_the_rules_may_be_long(part: str) -> None:
    """A hundred words of 200 letters, each with the address of its entry."""
    assert security._limits_of(f"/sources/1/rules/{part}")[0] == security.MAX_TYPED_BYTES


def test_reading_stops_at_the_limit(app: FastAPI, anna: TestClient) -> None:
    endless = {"type": "http.request", "body": b"x" * 10_000, "more_body": True}

    sent, asked = ask(app, "/login", endless, **OUR_FORM)

    assert sent[0]["status"] == 413
    assert asked == 7


def test_a_form_that_takes_too_long(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each open connection costs one of the files that the process may have open."""
    monkeypatch.setattr(security, "BODY_SECONDS", 0.5)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + WAIT
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        address = server.servers[0].sockets[0].getsockname()
        with socket.create_connection(address, timeout=WAIT) as connection:
            connection.sendall(
                b"POST /login HTTP/1.1\r\nHost: h\r\nOrigin: http://h\r\nContent-Length: 90\r\n"
                b"Content-Type: application/x-www-form-urlencoded\r\n\r\nname=Anna"
            )
            with connection.makefile("rb") as answer:
                text = answer.read().decode()  # until the server closes the connection
    finally:
        server.should_exit = True
        thread.join(WAIT)
    assert text.startswith("HTTP/1.1 408 ")
    assert "content-security-policy: " in text
    assert "Das hat zu lange gedauert" in text


def test_a_long_answer_is_not_cut(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time is for the body alone."""
    monkeypatch.setattr(security, "BODY_SECONDS", 0.01)
    seen: list[str] = []

    async def slow(scope: Any, receive: Any, send: Any) -> None:
        seen.append((await receive())["type"])
        await asyncio.sleep(0.1)
        seen.append((await receive())["type"])

    messages = iter([{"type": "http.request", "body": b"x"}, {"type": "http.disconnect"}])

    async def receive() -> Any:
        return next(messages)

    async def send(message: Any) -> None:
        raise AssertionError(message)

    protected = security.SecurityMiddleware(slow, lambda *_: Response())
    headers = [(b"host", b"h"), (b"origin", b"http://h")]
    scope = {"type": "http", "method": "POST", "path": "/login", "headers": headers}
    asyncio.run(protected(scope, receive, send))
    assert seen == ["http.request", "http.disconnect"]


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (b"", "application/x-www-form-urlencoded"),
        (b"%ff%fe=%00&&&==&name", "application/x-www-form-urlencoded"),
        (b"a=1&" * 1000, "application/x-www-form-urlencoded"),
        (b"name=Ben&role=user", "text/plain"),
        (b'{"name": "Ben", "role": "user"}', "application/json"),
        (b"--x\r\nbroken", "multipart/form-data; boundary=x"),
    ],
)
@pytest.mark.parametrize(
    "path", ["/login", "/account/password", "/users", "/users/1/role", "/users/1/active"]
)
def test_a_strange_body_is_a_form_error(
    anna: TestClient, accounts: AccountService, path: str, content: bytes, kind: str
) -> None:
    answer = anna.post(path, content=content, headers={"content-type": kind})

    assert answer.status_code == 422
    assert answer.headers["content-type"].startswith("text/html")
    assert [user.name for user in accounts.list_users()] == ["Anna"]


# Pages for errors


@pytest.mark.parametrize("method", ["OPTIONS", "GET", "POST"])
@pytest.mark.parametrize("path", ["*", "", "users"])
def test_a_path_without_a_slash(app: FastAPI, anna: TestClient, method: str, path: str) -> None:
    """A server passes ``OPTIONS *`` on as it is."""
    sent, _ = ask(app, path, {"type": "http.request"}, method=method, **OUR_FORM)

    assert sent[0]["status"] in (404, 405)
    headers = {name.decode(): value.decode() for name, value in sent[0]["headers"]}
    assert headers["content-security-policy"] == CSP
    assert b'name="next" value="/"' in sent[1]["body"]  # the language switch


# Who may open what

# A preview asks for itself, see `test_previews.py`.
PUBLIC: Final = {
    *("/setup", "/login", "/logout", "/language", "/static"),
    "/previews/{name}.webp",
    "/feeds/{token}",  # knowing the address is enough, see `test_feeds.py`
}


def _calls(dependant: Dependant) -> Iterator[object]:
    for part in dependant.dependencies:
        yield part.call
        yield from _calls(part)


def test_every_other_route_asks_who_you_are(app: FastAPI) -> None:
    """A new route without ``CurrentUser`` or ``AdminUser`` fails here."""
    seen = set()
    for route in iter_route_contexts(app.routes):
        seen.add(route.path)
        if route.path not in PUBLIC:
            assert isinstance(route.original_route, APIRoute), route.path
            assert {current_user, admin_user} & set(_calls(route.dependant)), route.path
    assert seen > PUBLIC


# HEAD, as uptime monitors use it


def test_head_is_get_without_a_body(app: FastAPI, anna: TestClient) -> None:
    stranger = browse(app)
    pages = {
        str(route.path)
        for route in iter_route_contexts(app.routes)
        if "GET" in (route.methods or ())
    }
    assert len(pages) >= 5
    for client in (anna, stranger):
        for path in sorted(pages | {"/static/ui.css", "/nowhere", "/logout"}):
            get, head = client.get(path), client.head(path)
            assert (head.status_code, head.content) == (get.status_code, b""), path
            assert dict(head.headers) == dict(get.headers), path


def test_head_sends_no_body_itself(app: FastAPI, anna: TestClient) -> None:
    sent, _ = ask(app, "/login", {"type": "http.request"}, method="HEAD", **OUR_FORM)

    assert sent[0]["status"] == 200
    assert [message["body"] for message in sent[1:]] == [b""]


def test_unknown_paths_in_the_language_of_the_visitor(app: FastAPI, anna: TestClient) -> None:
    assert "Diese Seite gibt es nicht" in text_of(browse(app, language="de").get("/x").text)
    assert "This page does not exist" in text_of(browse(app).get("/x").text)
    page = anna.get("/x").text
    assert 'href="/users"' in page  # inside the frame, so there is a way on
    for method in ("PUT", "DELETE", "PATCH"):
        answer = anna.request(method, "/users")
        assert answer.status_code == 405
        assert "does not work this way" in text_of(answer.text)


@pytest.mark.parametrize("path", ["/users/", "/openapi.json", "/docs", "/health", "/metrics"])
def test_paths_that_do_not_exist(anna: TestClient, path: str) -> None:
    assert anna.get(path).status_code == 404


@pytest.mark.parametrize(("code", "status"), [(5, 503), (261, 503), (6, 503), (10, 500), (1, 500)])
def test_a_database_error(
    app: FastAPI, anna: TestClient, monkeypatch: pytest.MonkeyPatch, code: int, status: int
) -> None:
    german = browse(app, language="de", token=anna.cookies["harvester_session"])
    with monkeypatch.context() as patch:
        break_database(patch, "list_users", code)
        answer = german.get("/users")
    assert answer.status_code == status
    assert ("retry-after" in answer.headers) == (status == 503)
    assert {500: "Da ist etwas schiefgegangen", 503: "Gerade ist viel los"}[status] in answer.text
    assert "secret" not in answer.text

    break_database(monkeypatch, "user_for", code)  # not even the user can be read
    answer = german.get("/")
    assert answer.status_code == status
    assert '<html lang="de"' in answer.text


def test_a_real_lock(database: Database, anna: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another writer that does not finish in time, which is short here."""
    monkeypatch.setattr("harvester.db.WRITE_WAIT_SECONDS", 0.1)

    with database.write():
        answer = anna.post("/account/language", data={"language": "de"})

    assert answer.status_code == 503
    assert "a lot going on" in text_of(answer.text)


def test_a_failure_is_logged_with_its_trace(
    anna: TestClient, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO", "json")
    monkeypatch.setattr(AccountService, "list_users", lambda _: 1 / 0)

    anna.get("/users", headers={"x-client-trace-id": "abc"})

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    (error,) = [line for line in lines if line["level"] == "error"]
    assert (error["event"], error["trace_id"]) == ("request_failed", "abc")
    assert "ZeroDivisionError" in json.dumps(error["exception"])


@pytest.mark.parametrize(
    ("path", "method", "data"),
    [
        ("/login", "log_in", {"name": "Anna", "password": PASSWORD}),
        (
            "/account/password",
            "change_password",
            {"current_password": PASSWORD, "new_password": NEW, "password_repeat": NEW},
        ),
        ("/users", "create_user", {"name": "Ben", "role": "user"}),
        ("/users/1/reset-password", "reset_password", {}),
    ],
)
def test_no_free_slot_for_hashing_gives_503(
    anna: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    method: str,
    data: dict[str, str],
) -> None:
    def busy(*_: object) -> None:
        raise BusyError

    monkeypatch.setattr(AccountService, method, busy)

    answer = anna.post(path, data=data)

    assert answer.status_code == 503
    assert int(answer.headers["retry-after"]) > 0
    assert "a lot going on" in text_of(answer.text)


# Paths that come from outside


@pytest.mark.parametrize("path", ["/", "/users", "/users?page=2&q=a%20b", "/ü"])
def test_local_paths(path: str) -> None:
    assert is_local_path(path)


@pytest.mark.parametrize(
    "path",
    [
        *("", "users", "//evil.example", "/\\evil.example", "\\/evil", "https://evil.example"),
        *("/a//b", "/\t/evil.example", "/\n", "/a\r\nset-cookie: x", "/\x7f", " /", "/\x85"),
    ],
)
def test_foreign_paths(path: str) -> None:
    assert not is_local_path(path)


# Logs


def test_no_secret_is_logged(
    database: Database,
    secrets: SecretBox,
    fast_hashing: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A whole setup, login and password change, at the most talkative level."""
    configure_logging("DEBUG", "json")
    settings = Settings.model_validate({"setup_code": "open sesame"})
    app = create_public_app(settings, database, secrets)
    client = browse(app)
    tokens: set[str] = set()
    new = {"name": "Anna", "password": PASSWORD, "password_repeat": PASSWORD}

    def post(path: str, status: int, **data: str) -> None:
        assert client.post(path, data=data).status_code == status
        tokens.add(client.cookies.get("harvester_session") or "none")

    post("/setup", 422, name="Anna", password=PASSWORD, password_repeat="my typo")  # noqa: S106
    post("/setup", 422, **new, code="wrong guess")
    post("/setup", 303, **new, code="open sesame")
    created = client.post("/users", data={"name": "Ben", "role": "user"}).text
    start = re.search(r"\b\w{4}-\w{4}-\w{4}-\w{4}\b", created)
    post(
        "/account/password",
        303,
        current_password=PASSWORD,
        new_password=NEW,
        password_repeat=NEW,
    )
    post("/logout", 303)
    post("/login", 401, name="Anna", password="my mistake")  # noqa: S106
    post("/login", 303, name="Anna", password=NEW)

    out = capsys.readouterr().out
    assert start
    assert len(tokens) >= 4
    assert out.count('"request"') >= 7
    for secret in (
        PASSWORD,
        NEW,
        "open sesame",
        "wrong guess",
        "my mistake",
        "my typo",
        start[0],
        "$argon2",
    ):
        assert secret not in out
        assert secret.replace(" ", "+") not in out
    assert not any(token in out for token in tokens - {"none"})


def test_the_setup_code_is_never_shown(make_app: MakeApp) -> None:
    client = browse(make_app(setup_code="open sesame"))
    data = {"name": "Anna", "password": PASSWORD, "password_repeat": PASSWORD, "code": "my guess"}

    answer = client.post("/setup", data=data)

    for secret in ("open sesame", "my guess", PASSWORD):
        assert secret not in answer.text

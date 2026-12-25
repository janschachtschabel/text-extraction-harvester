"""Logins, sessions and who may see what."""

from importlib.metadata import version
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from starlette.requests import Request
from starlette.testclient import TestClient

from harvester.accounts.service import AccountService
from harvester.ui.session import client_of
from ui.conftest import NEW, PASSWORD, MakeApp, browse, error_at, text_of

RIGHT = {"name": "Anna", "password": PASSWORD}


def test_a_page_leads_to_the_login_and_back(app: FastAPI, anna: TestClient) -> None:
    client = browse(app)
    answer = client.get("/users")
    assert (answer.status_code, answer.headers["location"]) == (303, "/login?next=%2Fusers")

    page = client.get(answer.headers["location"]).text
    assert 'name="next" value="/users"' in page
    answer = client.post("/login", data={**RIGHT, "next": "/users"})

    assert (answer.status_code, answer.headers["location"]) == (303, "/users")
    assert client.get("/users").status_code == 200


def test_a_form_of_an_ended_session_leads_back_to_its_page(app: FastAPI, anna: TestClient) -> None:
    answer = browse(app, token="old").post("/users/1/role", data={"role": "user"})  # noqa: S106

    assert answer.headers["location"] == "/login?next=%2Fusers"


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil", "", "x"])
def test_next_never_leaves_the_service(app: FastAPI, anna: TestClient, target: str) -> None:
    client = browse(app)

    page = client.get(f"/login?next={quote(target)}").text
    answer = client.post("/login", data={**RIGHT, "next": target})

    assert "evil" not in page
    assert answer.headers["location"] == "/"


def test_the_cookie_over_http_and_https(app: FastAPI, anna: TestClient) -> None:
    def cookie(client: TestClient, **headers: str) -> set[str]:
        answer = client.post("/login", data=RIGHT, headers=headers)
        assert answer.status_code == 303
        name, *attributes = answer.headers["set-cookie"].split("; ")
        assert name.startswith("harvester_session=")
        return set(attributes)

    plain = {"HttpOnly", "SameSite=lax", "Path=/", f"Max-Age={14 * 86400}"}
    assert cookie(browse(app)) == plain
    assert cookie(browse(app), **{"x-forwarded-proto": "https"}) == plain | {"Secure"}
    assert cookie(browse(app), **{"x-forwarded-proto": "http, https"}) == plain | {"Secure"}
    assert cookie(browse(app), **{"x-forwarded-proto": "https, http"}) == plain
    secure = TestClient(
        app,
        base_url="https://testserver",
        headers={"origin": "https://testserver"},
        follow_redirects=False,
    )
    assert cookie(secure) == plain | {"Secure"}


def test_the_cookie_lasts_as_long_as_the_session(make_app: MakeApp, anna: TestClient) -> None:
    answer = browse(make_app(session_days=3)).post("/login", data=RIGHT)

    assert f"Max-Age={3 * 86400}" in answer.headers["set-cookie"]


def test_a_login_ends_the_session_this_browser_had(
    app: FastAPI, anna: TestClient, accounts: AccountService
) -> None:
    client = browse(app, token=accounts.log_in("Anna", PASSWORD, "here"))
    old = client.cookies["harvester_session"]

    assert client.post("/login", data={**RIGHT, "password": "wrong"}).status_code == 401
    assert accounts.user_for(old)
    assert client.post("/login", data=RIGHT).status_code == 303

    assert accounts.user_for(old) is None
    assert client.get("/").status_code == 200
    assert anna.get("/").status_code == 200  # another browser stays logged in


def test_a_failed_login_names_no_reason(app: FastAPI, anna: TestClient) -> None:
    client = browse(app)
    texts = set()
    for name in ("Anna", "nobody", "<script>x</script>"):
        answer = client.post("/login", data={"name": name, "password": "wrong-horse"})
        assert answer.status_code == 401
        assert "set-cookie" not in answer.headers
        assert "wrong-horse" not in answer.text
        assert "<script>x" not in answer.text
        texts.add(text_of(answer.text))
    assert len(texts) == 1
    assert "name or the password is wrong" in texts.pop()
    assert 'value="Anna"' in client.post("/login", data={**RIGHT, "password": "no"}).text


def test_missing_fields_are_no_attempt(app: FastAPI, anna: TestClient) -> None:
    client = browse(app)
    for _ in range(11):
        answer = client.post("/login", data={"name": "Anna"})
        assert answer.status_code == 422
        assert "Enter a password" in error_at(answer.text, "password")
    assert "Enter a name" in error_at(client.post("/login").text, "name")

    assert client.post("/login", data=RIGHT).status_code == 303


PROXY = "172.18.0.2"


def test_too_many_logins(app: FastAPI, anna: TestClient) -> None:
    """The client is the last address that the proxy added; what the visitor sent comes before."""

    def log_in(password: str, address: str) -> int:
        answer = browse(app, peer=PROXY).post(
            "/login",
            data={"name": "Anna", "password": password},
            headers={"x-forwarded-for": address},
        )
        if answer.status_code == 429:
            assert answer.headers["retry-after"] == "900"
            assert "15 minutes" in text_of(answer.text)
            assert 'value="Anna"' in answer.text
        return answer.status_code

    for number in range(10):
        assert log_in("wrong", f"10.0.0.{number}, 192.0.2.1") == 401
    assert log_in(PASSWORD, "192.0.2.1") == 429
    assert log_in(PASSWORD, "192.0.2.1, 192.0.2.2") == 303


def test_an_address_that_is_none_does_not_count_as_a_client(app: FastAPI, anna: TestClient) -> None:
    client = browse(app, peer=PROXY)
    for number in range(10):
        client.post(
            "/login",
            data={"name": "Anna", "password": "wrong"},
            headers={"x-forwarded-for": f"nonsense-{number}"},
        )

    assert client.post("/login", data=RIGHT).status_code == 429  # the peer


@pytest.mark.parametrize(
    ("peer", "forwarded", "client"),
    [
        ("203.0.113.200", None, "203.0.113.200"),
        ("8.8.4.4", "10.0.0.7", "8.8.4.4"),  # a stranger says what it likes
        (PROXY, "8.8.4.4", "8.8.4.4"),
        ("::ffff:172.18.0.2", "8.8.4.4", "8.8.4.4"),
        ("::ffff:8.8.4.4", "10.0.0.7", "8.8.4.4"),
        ("fd00::2", "2001:4860:1:2:3:4:5:6", "2001:4860:1:2::/64"),
        ("2001:4860:1:2:aaaa::1", "10.0.0.7", "2001:4860:1:2::/64"),
        (PROXY, "nonsense", PROXY),
        ("testclient", "10.0.0.7", "testclient"),
    ],
)
def test_who_the_client_is(peer: str, forwarded: str | None, client: str) -> None:
    headers = [] if forwarded is None else [(b"x-forwarded-for", forwarded.encode())]
    assert client_of(Request({"type": "http", "client": (peer, 1), "headers": headers})) == client


def test_a_stranger_cannot_lock_anybody_out(app: FastAPI, anna: TestClient) -> None:
    """100 failures for a name, each with another address in the header, took 8 s."""
    assert browse(app, peer="8.8.4.4").post("/login", data=RIGHT).status_code == 303
    statuses = [
        browse(app, peer="9.9.9.9")
        .post("/login", data=RIGHT | {"password": "x"}, headers={"x-forwarded-for": f"8.8.4.{n}"})
        .status_code
        for n in range(20)
    ]
    assert statuses == [401] * 10 + [429] * 10
    assert browse(app, peer="8.8.4.4").post("/login", data=RIGHT).status_code == 303
    assert browse(app, peer="8.8.4.5").post("/login", data=RIGHT).status_code == 303


def test_a_visitor_who_is_logged_in_goes_to_the_start_page(anna: TestClient) -> None:
    assert anna.get("/login?next=/users").headers["location"] == "/"


def test_logout(anna: TestClient, accounts: AccountService) -> None:
    token = anna.cookies["harvester_session"]
    assert anna.get("/logout").status_code == 405
    assert accounts.user_for(token)

    answer = anna.post("/logout")

    assert answer.headers["location"] == "/login"
    assert 'harvester_session=""' in answer.headers["set-cookie"]
    assert "Max-Age=0" in answer.headers["set-cookie"]
    assert accounts.user_for(token) is None
    assert anna.post("/logout").status_code == 303  # once more does no harm


def test_the_session_cookie_is_left_alone(app: FastAPI, anna: TestClient) -> None:
    answers = [anna.get(path) for path in ("/", "/users", "/account", "/x", "/login", "/setup")]
    answers.append(anna.post("/users", data={"name": "Ben", "role": "user"}))
    answers.append(anna.post("/users/2/active", data={"active": "false"}))
    answers.append(anna.post("/account/password", data={}))
    answers.append(anna.post("/account/language", data={"language": "de"}))
    answers.append(browse(app, token="old").get("/"))  # noqa: S106

    for answer in answers:
        assert "harvester_session" not in answer.headers.get("set-cookie", "")


def test_the_start_page(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    admin = anna.get("/").text
    assert "<h1>Start</h1>" in admin
    assert "2 users" in text_of(admin)
    assert admin.count('href="/users"') == 2  # in the navigation and on the page

    user = ben.get("/").text
    assert "<h1>Start</h1>" in user
    assert "/users" not in user


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/users"),
        ("POST", "/users"),
        ("POST", "/users/1/reset-password"),
        ("POST", "/users/1/role"),
        ("POST", "/users/1/active"),
        ("POST", "/users/99/active"),
    ],
)
def test_users_are_for_admins_only(
    ben: TestClient, accounts: AccountService, method: str, path: str
) -> None:
    before = accounts.list_users()

    answer = ben.request(
        method,
        path,
        data={"name": "Eve", "role": "user", "active": "false"} if method == "POST" else None,
    )

    assert answer.status_code == 403
    assert "only for admins" in text_of(answer.text)
    assert "/users" not in answer.text.replace('value="/users"', "")  # no entry for admins
    assert accounts.list_users() == before


def test_a_new_user_must_choose_a_password_first(app: FastAPI, accounts: AccountService) -> None:
    accounts.complete_setup("Anna", PASSWORD, None)
    _, start = accounts.create_user("Ben", "admin")
    client = browse(app)

    answer = client.post("/login", data={"name": "ben", "password": start, "next": "/users"})
    assert answer.headers["location"] == "/users"
    for method, path in (("GET", "/"), ("GET", "/users"), ("POST", "/users")):
        answer = client.request(method, path)
        assert (answer.status_code, answer.headers["location"]) == (303, "/account")
    page = client.get("/account")
    assert page.status_code == 200
    assert "Choose your own password" in text_of(page.text)
    assert 'href="/users"' not in page.text  # it would only lead back here
    assert client.get("/static/ui.css").status_code == 200
    assert client.post("/account/language", data={"language": "de"}).status_code == 303

    own = {"current_password": start, "new_password": NEW, "password_repeat": NEW}
    answer = client.post("/account/password", data=own)
    assert answer.headers["location"] == "/"
    assert client.get("/users").status_code == 200


def test_the_version_is_for_those_who_are_logged_in(ben: TestClient, app: FastAPI) -> None:
    said = f"Harvester {version('text-extraction-harvester')}"
    for path in ("/", "/sources", "/nowhere"):
        assert said in text_of(ben.get(path).text), path
    assert version("text-extraction-harvester") not in browse(app).get("/login").text


def test_the_commit_tells_two_builds_of_a_version_apart(
    ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in the tag ``sha-0cc4a20`` of the image."""
    said = f"Harvester {version('text-extraction-harvester')}"
    monkeypatch.setenv("HARVESTER_COMMIT", "0cc4a20" + "e" * 33)
    assert f"{said} (0cc4a20)" in text_of(ben.get("/").text)
    for unknown in ("", "main", "<b>0cc4a20"):
        monkeypatch.setenv("HARVESTER_COMMIT", unknown)
        page = text_of(ben.get("/").text)
        assert said in page
        assert f"{said} (" not in page

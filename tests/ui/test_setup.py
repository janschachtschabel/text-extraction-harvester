"""The first visitor creates the main admin."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import AccountService
from ui.conftest import PASSWORD, MakeApp, browse, error_at, text_of

RIGHT = {"name": "Anna", "password": PASSWORD, "password_repeat": PASSWORD}


def test_every_page_leads_to_the_open_setup(visitor: TestClient) -> None:
    for path in ("/", "/login", "/account", "/users"):
        answer = visitor.get(path)
        assert (answer.status_code, answer.headers["location"]) == (303, "/setup")
    page = visitor.get("/setup")
    assert page.status_code == 200
    assert 'name="code"' not in page.text


def test_the_first_visitor_becomes_admin(visitor: TestClient, accounts: AccountService) -> None:
    answer = visitor.post("/setup", data={**RIGHT, "name": " Anna "})

    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert "Hello Anna" in text_of(visitor.get("/").text)
    assert [(user.name, user.role) for user in accounts.list_users()] == [("Anna", "admin")]


def test_the_second_visitor_learns_that_the_setup_is_closed(
    app: FastAPI, accounts: AccountService, anna: TestClient
) -> None:
    late = browse(app)

    answer = late.post("/setup", data={**RIGHT, "name": "Eve"})

    assert answer.status_code == 409
    assert "setup is closed" in text_of(answer.text)
    assert 'action="/login"' in answer.text
    assert len(accounts.list_users()) == 1
    assert late.get("/setup").headers["location"] == "/login"


def test_an_expired_setup_is_explained(
    make_app: MakeApp, clock: Clock, accounts: AccountService
) -> None:
    client = browse(make_app(setup_window_minutes=45))
    clock.advance(minutes=45)

    assert client.get("/setup").headers["location"] == "/login"
    assert client.get("/").headers["location"] == "/login?next=%2F"
    page = text_of(client.get("/login").text)
    assert "Restart the container" in page
    assert "45 minutes" in page
    answer = client.post("/setup", data=RIGHT)
    assert answer.status_code == 409
    assert "Restart the container" in text_of(answer.text)
    assert accounts.list_users() == []


@pytest.mark.parametrize(
    ("data", "field", "message"),
    [
        ({**RIGHT, "name": "An na"}, "name", "letters"),
        ({**RIGHT, "name": "<script>alert(1)</script>"}, "name", "letters"),
        ({"password": PASSWORD}, "name", "Enter a name"),
        (
            {"name": "Anna", "password": "short", "password_repeat": "short"},
            "password",
            "10 to 256",
        ),
        ({"name": "Anna", "password": PASSWORD}, "password_repeat", "not the same"),
        (
            {"name": "Anna", "password": PASSWORD, "password_repeat": PASSWORD + " "},
            "password_repeat",
            "not the same",
        ),
        ({"name": "Anna"}, "password", "Enter a password"),
        (
            {"name": "Anna", "password": "x" * 257, "password_repeat": "x" * 257},
            "password",
            "10 to 256",
        ),
    ],
)
def test_a_mistake_is_shown_at_its_field(
    visitor: TestClient,
    accounts: AccountService,
    data: dict[str, str],
    field: str,
    message: str,
) -> None:
    answer = visitor.post("/setup", data=data)

    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    assert error_at(answer.text, "password" if field == "name" else "name") == ""
    assert "<script>alert" not in answer.text
    if data.get("name") == "Anna":
        assert 'value="Anna"' in answer.text
    if password := data.get("password"):
        assert password not in answer.text
    assert accounts.setup_state() == "open"


def test_the_setup_code(make_app: MakeApp) -> None:
    app = make_app(setup_code=" open sesame ")
    client = browse(app)
    assert 'name="code"' in client.get("/setup").text

    for code in ({}, {"code": "guess"}):
        answer = client.post("/setup", data={**RIGHT, **code})
        assert answer.status_code == 422
        assert "setup code" in error_at(answer.text, "code")
    for _ in range(9):
        client.post("/setup", data={**RIGHT, "code": "guess"})
    right = {**RIGHT, "code": "open sesame"}
    answer = client.post("/setup", data=right)
    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "900"

    app.state.now.advance(minutes=15)
    assert client.post("/setup", data=right).status_code == 303

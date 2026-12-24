"""The own account."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.accounts.service import AccountService
from ui.conftest import NEW, PASSWORD, browse, error_at, text_of

RIGHT = {"current_password": PASSWORD, "new_password": NEW, "password_repeat": NEW}


def test_a_new_password_ends_the_other_sessions(
    app: FastAPI, anna: TestClient, accounts: AccountService
) -> None:
    old = anna.cookies["harvester_session"]
    elsewhere = browse(app, token=accounts.log_in("Anna", PASSWORD, "there"))

    answer = anna.post("/account/password", data=RIGHT)

    assert (answer.status_code, answer.headers["location"]) == (303, "/account?saved=1")
    assert "HttpOnly" in answer.headers["set-cookie"]
    assert "Saved" in text_of(anna.get("/account?saved=1").text)
    assert "Saved" not in text_of(anna.get("/account").text)
    assert accounts.user_for(old) is None
    assert elsewhere.get("/account").status_code == 303
    assert accounts.log_in("Anna", NEW, "there")


@pytest.mark.parametrize(
    ("data", "field", "message"),
    [
        ({**RIGHT, "current_password": "wrong horse"}, "current_password", "not your current"),
        ({"new_password": NEW}, "current_password", "Enter"),
        (
            {**RIGHT, "new_password": "short", "password_repeat": "short"},
            "new_password",
            "10 to 256",
        ),
        ({"current_password": PASSWORD}, "new_password", "Enter"),
        (
            {**RIGHT, "new_password": PASSWORD, "password_repeat": PASSWORD},
            "new_password",
            "different",
        ),
        ({**RIGHT, "password_repeat": PASSWORD}, "password_repeat", "not the same"),
        ({"current_password": PASSWORD, "new_password": NEW}, "password_repeat", "not the same"),
    ],
)
def test_a_mistake_is_shown_at_its_field(
    anna: TestClient, data: dict[str, str], field: str, message: str
) -> None:
    answer = anna.post("/account/password", data=data)

    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    for value in data.values():
        assert value not in answer.text
    assert anna.get("/").status_code == 200  # still logged in


def test_too_many_wrong_passwords(anna: TestClient) -> None:
    for _ in range(10):
        anna.post("/account/password", data={**RIGHT, "current_password": "wrong"})

    answer = anna.post("/account/password", data=RIGHT)

    assert answer.status_code == 429
    assert answer.headers["retry-after"] == "900"
    assert "15 minutes" in text_of(answer.text)


def test_the_page_shows_who_you_are(ben: TestClient, anna: TestClient) -> None:
    assert "Ben" in text_of(ben.get("/account").text)
    for page in (ben.get("/account").text, anna.get("/account").text):
        assert 'action="/account/password"' in page
        assert 'action="/account/language"' in page

"""Admins manage users."""

import re

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import AccountService
from ui.conftest import PASSWORD, browse, error_at, sheet_of, text_of

START = re.compile(r"\b(?:[a-z0-9]{4}-){3}[a-z0-9]{4}\b")


def start_password(page: str) -> str:
    found: set[str] = set(START.findall(page))
    assert len(found) == 1
    return found.pop()


def test_create_a_user(app: FastAPI, anna: TestClient, accounts: AccountService) -> None:
    answer = anna.post("/users", data={"name": " Ben ", "role": "user"})

    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    start = start_password(answer.text)
    assert "only now" in text_of(answer.text)
    assert 'action="/account/language"' not in answer.text  # a switch would lose the password
    ben = browse(app)
    assert ben.post("/login", data={"name": "Ben", "password": start}).status_code == 303
    page = text_of(anna.get("/users").text)
    assert start not in page
    assert "Ben" in page
    assert [user.role for user in accounts.list_users()] == ["admin", "user"]


@pytest.mark.parametrize(
    ("data", "status", "field", "message"),
    [
        ({"name": "ANNA", "role": "user"}, 409, "name", "already"),
        ({"name": "Be n", "role": "admin"}, 422, "name", "letters"),
        ({"role": "user"}, 422, "name", "Enter a name"),
        ({"name": "Ben"}, 422, "role", "Choose a role"),
        ({"name": "Ben", "role": "root"}, 422, "role", "Choose a role"),
    ],
)
def test_a_user_that_cannot_be_created(
    anna: TestClient,
    accounts: AccountService,
    data: dict[str, str],
    status: int,
    field: str,
    message: str,
) -> None:
    answer = anna.post("/users", data=data)

    assert answer.status_code == status
    assert message in error_at(answer.text, field)
    if name := data.get("name"):
        assert f'value="{name}"' in answer.text
    if data.get("role") == "admin":
        assert re.search(r'value="admin"\s+selected', answer.text)
    assert len(accounts.list_users()) == 1


def test_markup_in_a_name_is_escaped(anna: TestClient) -> None:
    answer = anna.post("/users", data={"name": '"><script>alert(1)</script>', "role": "user"})

    assert answer.status_code == 422
    assert "<script>alert" not in answer.text
    assert "&lt;script&gt;alert" in answer.text


def test_a_new_start_password(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    answer = anna.post("/users/2/reset-password")

    assert answer.status_code == 200
    start = start_password(answer.text)
    assert ben.get("/").headers["location"].startswith("/login")  # its sessions ended at once
    again = browse(app)
    assert again.post("/login", data={"name": "Ben", "password": start}).status_code == 303
    assert again.get("/").headers["location"] == "/account"


def test_deactivate_and_activate(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    answer = anna.post("/users/2/active", data={"active": "false"})

    assert (answer.status_code, answer.headers["location"]) == (303, "/users?saved=1")
    assert ben.get("/").headers["location"].startswith("/login")
    page = text_of(anna.get("/users?saved=1").text)
    assert "Deactivated" in page  # the state in words
    assert "Saved" in page

    anna.post("/users/2/active", data={"active": "true"})
    assert "Deactivated" not in text_of(anna.get("/users").text)


def test_a_role_change_works_at_once(anna: TestClient, ben: TestClient) -> None:
    assert ben.get("/users").status_code == 403

    anna.post("/users/2/role", data={"role": "admin"})
    assert ben.get("/users").status_code == 200

    ben.post("/users/1/role", data={"role": "user"})
    assert anna.get("/users").status_code == 403


def test_the_last_admin_stays(anna: TestClient, ben: TestClient, accounts: AccountService) -> None:
    for path, data in (("role", {"role": "user"}), ("active", {"active": "false"})):
        answer = anna.post(f"/users/1/{path}", data=data)
        assert answer.status_code == 409
        assert "last active admin" in text_of(answer.text)
        assert "Ben" in answer.text  # the page is complete
    user = accounts.list_users()[0]
    assert (user.role, user.active) == ("admin", True)


def test_changes_of_the_own_account(
    anna: TestClient, ben: TestClient, accounts: AccountService
) -> None:
    accounts.set_role(2, "admin")

    answer = anna.post("/users/1/role", data={"role": "user"})
    assert answer.headers["location"] == "/"
    assert "/users" not in anna.get("/").text

    answer = ben.post("/users/1/role", data={"role": "admin"})
    answer = anna.post("/users/1/active", data={"active": "false"})
    assert answer.headers["location"] == "/login"
    assert anna.get("/login").status_code == 200


@pytest.mark.parametrize("user_id", ["99", "0", "-1", "x", "1.0", "²", "9" * 30, "9" * 5000])
@pytest.mark.parametrize("action", ["reset-password", "role", "active", "remove"])
def test_a_user_that_does_not_exist(anna: TestClient, user_id: str, action: str) -> None:
    answer = anna.post(f"/users/{user_id}/{action}", data={"role": "admin", "active": "true"})

    assert answer.status_code == 404
    assert answer.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("action", ["role", "active"])
def test_a_change_without_a_value(anna: TestClient, ben: TestClient, action: str) -> None:
    for data in ({}, {action: "maybe"}):
        answer = anna.post(f"/users/2/{action}", data=data)
        assert answer.status_code == 422
        assert "incomplete" in text_of(answer.text)


def test_the_last_login_in_words(
    app: FastAPI, anna: TestClient, accounts: AccountService, clock: Clock
) -> None:
    accounts.create_user("Ben", "user")

    def seen(**span: float) -> str:
        clock.advance(**span)
        return text_of(anna.get("/users").text)

    page = seen()
    assert "never" in page
    assert "just now" in page
    assert "1 minute ago" in seen(seconds=61)
    assert "59 minutes ago" in seen(minutes=58)
    assert "1 hour ago" in seen(minutes=1)
    assert "5 hours ago" in seen(hours=4)
    assert "1 day ago" in seen(hours=19)
    assert "10 days ago" in seen(days=9)
    anna = browse(app, token=accounts.log_in("Anna", PASSWORD, "a"))
    assert "just now" in seen()


def test_remove_a_user(anna: TestClient, ben: TestClient, accounts: AccountService) -> None:
    path = "/users/2/remove"
    assert path not in anna.get("/users").text  # first the account is switched off
    answer = anna.post(path, data={"sure": "yes"})
    assert answer.status_code == 409
    assert "Deactivate it first" in text_of(answer.text)

    anna.post("/users/2/active", data={"active": "false"})
    page = anna.get("/users").text
    assert f'action="{path}" data-confirm-title="Delete Ben?"' in page
    assert "/users/1/remove" not in page

    question = anna.post(path, data={"sure": ""})  # without a script
    assert question.status_code == 200
    shown = text_of(question.text)
    for part in ("Delete Ben?", "chats", "schedules", "Stable links stay", "cannot be undone"):
        assert part in shown
    assert len(accounts.list_users()) == 2

    answer = anna.post(path, data={"sure": "yes"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/users?removed=1")
    page = text_of(anna.get("/users?removed=1").text)
    assert "The account is deleted" in page
    assert "Ben" not in page
    assert anna.post(path, data={"sure": "yes"}).status_code == 404


def test_only_admins_remove_and_nobody_the_own_account(
    anna: TestClient, ben: TestClient, accounts: AccountService
) -> None:
    accounts.create_user("Cleo", "user")
    accounts.set_active(3, False)
    assert ben.post("/users/3/remove", data={"sure": "yes"}).status_code == 403
    assert anna.post("/users/1/remove", data={"sure": "yes"}).status_code == 409
    assert len(accounts.list_users()) == 3


def test_many_users(anna: TestClient, accounts: AccountService) -> None:
    page = anna.get("/users").text
    assert '<details id="new-user" open>' in page  # there is nothing else to do yet
    for number in range(40):
        accounts.create_user(f"user{number:02}", "user")
    page = anna.get("/users").text
    assert page.index('id="new-user"') < page.index('id="list"')
    assert '<details id="new-user">' in page
    assert page.count('class="user-actions"') == 25
    assert sheet_of(page) == (1, 2)
    assert anna.get("/users?page=2").text.count('class="user-actions"') == 16

    page = anna.get("/users?text=USER3").text
    assert page.count('class="user-actions"') == 10
    assert "user07" not in page
    assert "Nobody has this name" in text_of(anna.get("/users?text=%3Cb%3E").text)
    # A mistake in the form is not folded away.
    page = anna.post("/users", data={"name": "ANNA", "role": "user"}).text
    assert '<details id="new-user" open>' in page

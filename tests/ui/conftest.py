"""A client for the public app, and the admin "Anna" who has set it up."""

import html
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import AccountService
from harvester.app import create_public_app
from harvester.db import Database
from harvester.secrets import SecretBox
from harvester.settings import Settings

PASSWORD = "correct horse"  # noqa: S105
NEW = "another horse"
ORIGIN = "http://testserver"

type MakeApp = Callable[..., FastAPI]
type Browser = Callable[..., TestClient]


@pytest.fixture
def make_app(
    database: Database, secrets: SecretBox, clock: Clock, fast_hashing: None, tmp_path: Path
) -> MakeApp:
    def make(**settings: Any) -> FastAPI:
        values = {"data_dir": tmp_path} | settings
        return create_public_app(Settings.model_validate(values), database, secrets, now=clock)

    return make


@pytest.fixture
def app(make_app: MakeApp) -> FastAPI:
    return make_app()


@pytest.fixture
def accounts(app: FastAPI) -> AccountService:
    service = app.state.accounts
    assert isinstance(service, AccountService)
    return service


def browse(
    app: FastAPI, *, language: str = "en", token: str | None = None, peer: str = "testclient"
) -> TestClient:
    """A browser of its own: it sends an ``Origin``, follows no redirect and keeps cookies.
    ``peer``: the address that the connection comes from."""
    client = TestClient(
        app,
        base_url=ORIGIN,
        follow_redirects=False,
        raise_server_exceptions=False,
        headers={"origin": ORIGIN, "accept-language": language},
        client=(peer, 50000),
    )
    if token is not None:
        set_cookie(client, "harvester_session", token)
    return client


def set_cookie(client: TestClient, name: str, value: str) -> None:
    """Replace a cookie as if this service had set it (the cookie jar's name for the host)."""
    client.cookies.set(name, value, domain="testserver.local")


@pytest.fixture
def visitor(app: FastAPI) -> TestClient:
    """Somebody who is not logged in; no user exists yet."""
    return browse(app)


@pytest.fixture
def anna(app: FastAPI, accounts: AccountService) -> TestClient:
    """The first admin, user 1, logged in."""
    return browse(app, token=accounts.complete_setup("Anna", PASSWORD, None))


@pytest.fixture
def ben(app: FastAPI, accounts: AccountService, anna: TestClient) -> TestClient:
    """User 2 with the role "user", logged in with an own password."""
    user, start = accounts.create_user("Ben", "user")
    return browse(app, token=accounts.change_password(user.id, start, NEW))


def text_of(page: str) -> str:
    """The visible words of a page."""
    body = re.sub(r"<(script|title)\b.*?</\1>", "", page, flags=re.DOTALL)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def sheet_of(page: str) -> tuple[int, int]:
    """Which page of a list this is, and of how many."""
    match = re.search(r'id="pager-page"[^>]*value="(\d+)".*?<span>of (\d+)</span>', page, re.DOTALL)
    assert match
    return int(match[1]), int(match[2])


def error_at(page: str, field: str) -> str:
    """The message that the input ``field`` points to; empty without one."""
    tag = re.search(rf'<(?:input|select|textarea)\b[^>]*\bid="{field}"[^>]*>', page)
    assert tag, f"no field {field}"
    if 'aria-invalid="true"' not in tag[0]:
        return ""
    described = re.search(r'aria-describedby="([^"]*)"', tag[0])
    assert described
    found = [re.search(rf'id="{one}"[^>]*>(.*?)<', page, re.DOTALL) for one in described[1].split()]
    assert all(found)
    return html.unescape(" ".join(match[1] for match in found if match))

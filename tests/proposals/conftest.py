"""A website, its proposals, and Anna (1, admin) and Ben (2) who decide about them."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from conftest import Clock
from harvester.app import create_public_app
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.proposals.service import ProposalService
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from sourcing import add_users

SITE = "https://e.example"
ANNA, BEN = 1, 2

type Add = Callable[..., int]


@pytest.fixture
def app(database: Database, secrets: SecretBox, clock: Clock, tmp_path: Path) -> FastAPI:
    """Nothing runs in it, so what is begun waits."""
    add_users(database)
    return create_public_app(Settings(data_dir=tmp_path), database, secrets, now=clock)


@pytest.fixture
def proposals(app: FastAPI) -> ProposalService:
    service = app.state.proposals
    assert isinstance(service, ProposalService)
    return service


@pytest.fixture
def sources(app: FastAPI) -> SourceService:
    service = app.state.sources
    assert isinstance(service, SourceService)
    return service


@pytest.fixture
def site(sources: SourceService) -> int:
    source_id = sources.create(SourceDraft("website", name="Site", start_url=SITE), BEN)
    find(sources, source_id, "/a", "/shop/1", "/shop/2", "/blog/1", "/blog/2020/1", "/blog/old/1")
    return source_id


@pytest.fixture
def add(proposals: ProposalService, database: Database) -> Add:
    """Store a proposal of Ben."""

    def store(kind: Any, payload: Any, source_id: int | None, **more: Any) -> int:
        with database.write() as session:
            return proposals.add(session, kind, payload, source_id=source_id, **{"by": BEN, **more})

    return store


@pytest.fixture
def chat(database: Database, clock: Clock, app: FastAPI) -> int:
    """A chat of Ben."""
    with database.write() as session:
        row = Chat(user_id=BEN, title="", state="idle", created_at=clock(), active_at=clock())
        session.add(row)
    return row.id


def find(sources: SourceService, source_id: int, *paths: str) -> None:
    with sources._database.write() as session:
        sources.add_found(session, source_id, [FoundPage(SITE + path, "link") for path in paths])


def line(number: int, path: str, choice: str, **more: Any) -> dict[str, Any]:
    """A folder of the site. The verdict fits the choice, unless it is said."""
    verdict = "unsure" if choice == "ask" else choice
    values = {"number": number, "node": f"e.example{path}", "verdict": verdict, "choice": choice}
    return values | more


def decisions(database: Database, source_id: int) -> dict[str, str]:
    with database.read() as session:
        query = select(Page.url, Page.decision).where(Page.source_id == source_id)
        return {url.removeprefix(SITE): decision for url, decision in session.execute(query)}


def page_id(database: Database, path: str) -> int:
    with database.read() as session:
        return session.scalars(select(Page.id).where(Page.url == SITE + path)).one()

"""Sources for the tests of their pages: a website with a tree, and what was read of it."""

import re
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, Final

from fastapi import FastAPI
from sqlalchemy import insert, select, update

from harvester.db import Database
from harvester.records.models import Record
from harvester.sources.models import Discovery, Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from ui.conftest import text_of

SITE: Final = "https://school.example/"
HTMX: Final = {"hx-request": "true"}


def sources_of(app: FastAPI) -> SourceService:
    service = app.state.sources
    assert isinstance(service, SourceService)
    return service


def article(number: int) -> FoundPage:
    return FoundPage(f"{SITE}articles/{number}", "sitemap:posts.xml", f"Article {number}")


PAGES: Final = [
    FoundPage(SITE, "link", "Home"),
    *(article(n) for n in range(1, 61)),
    *(FoundPage(f"{SITE}articles/old/{n}", "link", f"Old {n}") for n in range(1, 6)),
    FoundPage(f"{SITE}about/team", "link", "<script>alert(1)</script>"),
]


def add_website(
    app: FastAPI,
    database: Database,
    pages: Iterable[FoundPage] = PAGES,
    **changes: Any,
) -> int:
    """A website with its pages, of which none is decided about."""
    draft = SourceDraft("website", start_url=SITE, **({"name": "School"} | changes))
    source_id = sources_of(app).create(draft, 1)
    with database.write() as session:
        sources_of(app).add_found(session, source_id, pages)
    return source_id


def add_list(app: FastAPI, urls: Iterable[str], name: str = "My list") -> int:
    source_id = sources_of(app).create(SourceDraft("list", name=name), 1)
    sources_of(app).replace_list(source_id, [FoundPage(url, "file") for url in urls])
    return source_id


def page_ids(database: Database, source_id: int) -> dict[str, int]:
    """The ids of the pages by their address."""
    with database.read() as session:
        query = select(Page.url, Page.id).where(Page.source_id == source_id)
        return {url: page_id for url, page_id in session.execute(query)}


def decisions(database: Database, source_id: int) -> dict[str, str]:
    with database.read() as session:
        query = select(Page.url, Page.decision).where(Page.source_id == source_id)
        return {url: decision for url, decision in session.execute(query)}


def add_records(
    database: Database, clock: Callable[[], datetime], source_id: int, urls: Iterable[str]
) -> None:
    now, ids = clock(), page_ids(database, source_id)
    wanted = [ids[url] for url in urls]
    with database.write() as session:
        session.execute(
            insert(Record),
            [
                {
                    **{"page_id": page_id, "source_id": source_id, "status": "new"},
                    **{"state": "success", "title": f"Title {page_id}", "word_count": 1234},
                    **{"format": "markdown", "content_hash": "-", "language": "en"},
                    **{"content": f"# Text {page_id}\n\n<script>alert(1)</script> and more"},
                    **{"warnings": ["pages_truncated"], "mode_used": "fast"},
                    "page_data": {
                        "description": "What it is about",
                        "keywords": ["maths", "school"],
                        "license": {"id": "CC-BY-4.0", "url": "javascript:alert(1)"},
                        "canonical_url": f"{SITE}main",
                    },
                    **{"first_read_at": now, "last_changed_at": now, "last_checked_at": now},
                }
                for page_id in wanted
            ],
        )
        session.execute(
            update(Page).where(Page.id.in_(wanted)).values(read_state="success", read_at=now)
        )


def add_discovery(
    database: Database, clock: Callable[[], datetime], source_id: int, **values: Any
) -> None:
    """One that is over, unless ``values`` say something else."""
    known = {"state": "finished", "created_at": clock(), "finished_at": clock()}
    with database.write() as session:
        session.add(Discovery(source_id=source_id, **(known | values)))


def ticks(page: str) -> dict[str, str]:
    """The state of every box, by the name that a screen reader says."""
    found = re.findall(r'<button[^>]*role="checkbox"[^>]*>.*?</button>', page, re.DOTALL)
    states = {}
    for box in found:
        state = re.search(r'aria-checked="(\w+)"', box)
        assert state
        states[text_of(box)] = state[1]
    return states


def names(page: str) -> list[str]:
    """The rows of the tree, from top to bottom."""
    return [text_of(one) for one in re.findall(r"<span class=\"node-name\">.*?</span>", page)]


def titles(page: str) -> list[str]:
    """The pages in the list."""
    return [text_of(one) for one in re.findall(r"<span class=\"page-title\">.*?</span>", page)]


def until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)

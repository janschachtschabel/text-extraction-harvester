"""Sources for the tests of their pages: a website with a tree, and what was read of it."""

import re
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Final

from fastapi import FastAPI
from sqlalchemy import select, update

from harvester.db import Database
from harvester.metadata.runner import MetadataRunner
from harvester.queue.dispatcher import Needs, NoWorkerError
from harvester.queue.models import Run
from harvester.sources.models import Discovery, Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.updates.models import Update
from harvester.workers.client import ExtractOptions, PageResult
from sourcing import insert_records
from speed import WAIT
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
    sources_of(app).replace_list(source_id, [FoundPage(url, "file") for url in urls], 1)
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
        insert_records(
            session,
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


def compute(app: FastAPI) -> None:
    """What the thread for the metadata does with all that is due."""
    runner: MetadataRunner = app.state.metadata_runner
    while runner._compute_some():
        pass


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
    found = re.findall(r"<span class=\"node-name\">.*?</span>", page.replace("<wbr>", ""))
    return [text_of(one) for one in found]


def titles(page: str) -> list[str]:
    """The pages in the list."""
    return [text_of(one) for one in re.findall(r"<span class=\"page-title\">.*?</span>", page)]


def until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


class StubDispatcher:
    """Answers for a worker. ``asked`` has the addresses and the options."""

    def __init__(self, **values: Any) -> None:
        self.values = values
        self.error: Exception | None = None
        self.status = "success"
        self.asked: list[tuple[str, ExtractOptions]] = []
        self.needs: list[Needs] = []

    def pick(self, needs: Needs) -> Any:
        self.needs.append(needs)
        if isinstance(self.error, NoWorkerError):
            raise self.error
        return SimpleNamespace(id=1, features=SimpleNamespace(compliance_choice=True))

    async def call(
        self,
        function: Callable[[Any], Awaitable[Any]],
        *,
        worker_id: int,
        agreement: int | None,
    ) -> Any:
        return await function(self)

    async def extract(self, url: str, options: ExtractOptions, *, enforce: bool) -> PageResult:
        self.asked.append((url, options))
        if self.error is not None:
            raise self.error
        error = {"code": "not_found", "message": "-", "retryable": False}
        data = {
            **{"url": url, "final_url": url, "content": "x", "title": "x", "word_count": 1},
            **{"mode_used": "fast", "language": "de", "warnings": [], "content_type": "text/html"},
            **{"upstream_status": 200, "metadata": None, "links": None},
            "structured": {"strategy": "selectors", "values": self.values},
        }
        return PageResult.model_validate(
            {
                "status": self.status,
                "data": data,
                "error": error if self.status != "success" else None,
            }
        )


def add_update(
    database: Database, clock: Callable[[], datetime], source_id: int, **values: Any
) -> int:
    """One that is over and was begun now, unless ``values`` say something else. ``counts`` are
    the figures of its report."""
    known = {"trigger": "schedule", "read_all": False, "state": "done", "counts": {}}
    known |= {"created_at": clock(), "started_at": clock(), "finished_at": clock()}
    with database.write() as session:
        row = Update(source_id=source_id, **(known | values))
        session.add(row)
        session.flush()
        return row.id


def add_run(
    database: Database, clock: Callable[[], datetime], source_id: int, **values: Any
) -> int:
    """A run without pages that is over."""
    known = {"title": "Run", "kind": "harvest", "state": "finished", "contract": False}
    known |= {"options": {"format": "markdown"}, "pages_per_minute": 60, "pages_at_once": 1}
    known |= {"created_at": clock(), "finished_at": clock()}
    with database.write() as session:
        row = Run(source_id=source_id, **(known | values))
        session.add(row)
        session.flush()
        return row.id

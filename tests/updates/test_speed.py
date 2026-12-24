"""A large source and many schedules. The service has one thread, and while it writes, nobody else
can."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, insert, select, update

from harvester.db import Database
from harvester.queue.models import Run
from harvester.secrets import SecretBox
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceDraft
from harvester.updates.models import Update
from updates.setting import HOME, Updates

PAGES = 200_000
CHANGED = 2_000
SOURCES = 5_000

pytestmark = pytest.mark.xdist_group("measured")


@pytest.fixture
def tools(database: Database, secrets: SecretBox) -> Updates:
    return Updates(database, secrets)


@contextmanager
def within(seconds: float, what: str) -> Iterator[None]:
    began = time.process_time()
    yield
    took = time.process_time() - began
    print(f"{what}: {took:.2f} s")
    assert took < seconds, what


def test_a_source_with_200000_pages(tools: Updates, database: Database) -> None:
    source_id = tools.sources.create(SourceDraft("website", start_url=HOME), 1)
    before, now = tools.time() - timedelta(days=1), tools.time()
    with database.write() as session:
        for start in range(0, PAGES, 10_000):
            rows: list[dict[str, Any]] = [
                {
                    **{"source_id": source_id, "url": f"{HOME}{n}", "url_key": f"example.org/{n}"},
                    **{"node": "example.org/", "origin": "sitemap", "decision": "selected"},
                    **{"first_seen_at": before, "read_state": "success", "read_at": before},
                    # The last ones are missing in this discovery.
                    "last_seen_at": before if n >= PAGES - CHANGED else now,
                    "lastmod": "2026-12-24" if n < CHANGED else "2026-01-01",
                    "read_lastmod": "2026-01-01",
                }
                for n in range(start, start + 10_000)
            ]
            session.connection().execute(insert(Page), rows)
    for _ in range(2):
        with within(5, "missing pages"), database.write() as session:
            tools.sources.note_missing(session, source_id, now)

    begun: list[tuple[int, int]] = []
    with within(10, "beginning to read"):
        tools.sources.start_update(
            *(source_id, 1),
            since=now,
            is_complete=True,
            read_all=False,
            on_created=lambda _, run_id, left_out: begun.append((run_id, left_out)),
        )
    [(run_id, left_out)] = begun
    assert left_out == PAGES - 2 * CHANGED
    with database.write() as session:
        session.add(
            Update(
                **{"source_id": source_id, "trigger": "user", "read_all": False},
                **{"state": "reading", "run_id": run_id, "counts": {"unchanged": left_out}},
                **{"created_at": now, "started_at": now},
            )
        )
    with within(3, "figures"):
        found = tools.view(1).figures
        found_now = tools.updates._figures(1)
    assert found.unchanged == left_out
    assert (found_now["unchanged"], found_now["gone"]) == (left_out, CHANGED)


def test_5000_sources_are_due_at_once(tools: Updates, database: Database) -> None:
    with database.write() as session:
        now = tools.time()
        rows = [
            {
                **{"name": f"S{n}", "kind": "website", "start_url": f"https://s{n}.example/"},
                **{"overview_urls": [], "max_pages": 10, "depth": 2, "scope": "host"},
                **{"mode": "auto", "format": "markdown", "languages": [], "contract": False},
                **{"pages_per_minute": 60, "pages_at_once": 2},
                **{"schedule": "daily", "schedule_at": "03:00", "next_update_at": now},
                **{"created_at": now, "updated_at": now, "schedule_by": 1},
            }
            for n in range(SOURCES)
        ]
        session.execute(insert(Source), rows)
        # Runs of long ago, which the look for a free source must not go through.
        run = {"title": "R", "kind": "harvest", "state": "finished", "contract": False}
        run |= {"options": {}, "pages_per_minute": 1, "pages_at_once": 1, "created_at": now}
        session.execute(insert(Run), [run | {"source_id": 1 + n % SOURCES} for n in range(20_000)])
    with within(5, "looking back"):
        tools.updates._look_back()
    assert len(tools.updates._made_up) == SOURCES
    tools.jump(minutes=11)
    rounds = 0
    with within(20, "writing them all down"):
        while True:
            began = time.process_time()
            goes_on = tools.updates._begin_due()
            assert time.process_time() - began < 3
            rounds += 1
            if not goes_on:
                break
    assert rounds == SOURCES // 500
    with database.read() as session:
        waiting = select(func.count()).select_from(Update).where(Update.state == "waiting")
        assert session.scalar(waiting) == SOURCES
        next_one = session.scalar(select(func.min(Source.next_update_at)))
        assert next_one is not None
        assert next_one > tools.time()
    with within(1, "what can begin"):
        assert len(tools.updates._ready()) == 50
    with within(1, "the next look"):
        tools.updates._next_look()
    with within(1, "a list for a page"):
        assert len(tools.updates.list(is_open=True)) == 25
    with database.write() as session:
        session.execute(update(Update).values(state="done"))
    with within(1, "nothing to do"):
        assert tools.updates._ready() == []

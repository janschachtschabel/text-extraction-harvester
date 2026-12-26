"""The list stays quick after years of updates, and it looks at no page."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event, insert

from harvester.db import Database
from harvester.llm.models import LlmJob
from harvester.queue.models import Run
from harvester.secrets import SecretBox
from harvester.selection.models import Judgement
from harvester.sources.models import Discovery
from harvester.updates.models import Update
from jobs.test_service import Jobs

ENDED = 40_000  # of the runs, the updates and the language models, a third of them each
FEW = 5_000

pytestmark = pytest.mark.xdist_group("measured")


@contextmanager
def within(seconds: float, what: str) -> Iterator[None]:
    began = time.process_time()
    yield
    took = time.process_time() - began
    print(f"{what}: {took:.3f} s")
    assert took < seconds, what


def test_many_jobs_that_are_over(database: Database, secrets: SecretBox) -> None:
    jobs = Jobs(database, secrets)
    ids = [jobs.list_of("a", name=f"L{n}") for n in range(10)]
    now = jobs.time()

    def rows(count: int, **values: Any) -> list[dict[str, Any]]:
        moments = [now - timedelta(minutes=count - n) for n in range(count)]
        return [
            {"id": n, "source_id": ids[n % 10], "created_at": at, "finished_at": at} | values
            for n, at in enumerate(moments, 1)
        ]

    run = {"title": "R", "kind": "harvest", "state": "finished", "contract": False, "options": {}}
    run |= {"pages_per_minute": 1, "pages_at_once": 1, "counts": {"states": {}, "errors": {}}}
    states = dict.fromkeys(("queued", "sent", "done", "partial", "failed", "cancelled"), 1)
    run["counts"] = {"states": states, "errors": {}}
    progress = {"step": "done", "texts": {str(n): ["x" * 100] * 2 for n in range(200)}}
    judged = {"among": "all", "wish": "", "state": "done", "progress": progress, "automatic": True}
    updates = rows(ENDED // 2, state="done", trigger="schedule", read_all=False, counts={})
    with database.write() as session:
        session.execute(insert(Run), rows(ENDED, **run))
        session.execute(insert(Discovery), rows(FEW, state="finished", stage={}, warnings=[]))
        session.execute(insert(Judgement), rows(FEW, **judged))
        session.execute(insert(LlmJob), rows(ENDED, kind="run", state="done", run_id=None))
        session.execute(insert(Update), [one | {"run_id": one["id"]} for one in updates])
    open_id = jobs.judgement(ids[0])

    asked: list[str] = []

    def listen(*given: Any) -> None:
        asked.append(given[2])

    event.listen(database.engine, "before_cursor_execute", listen)
    service = jobs.service
    total = ENDED // 2 + ENDED + 2 * FEW + ENDED // 2 + 1
    for page in (1, 2, 2000):
        with within(0.5, f"page {page}"):
            found = service.list(page=page)
        assert (found.total, found.open, len(found.items)) == (total, 1, 25)
    with within(0.5, "a source"):
        assert len(service.list(source_id=ids[3]).items) == 25
    with within(0.05, "what is open"):
        assert [one.id for one in service.list(is_open=True).items] == [open_id]
    assert not [one for one in asked if " pages" in one or "records " in one]
    with within(1.5, "all are taken out"):
        assert service.hide_ended(now) == total - 1
    with within(0.5, "none is left"):
        assert [one.id for one in service.list().items] == [open_id]

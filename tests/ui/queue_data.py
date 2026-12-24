"""A harvester in the middle of its work: three workers, four runs and their pages."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final

from fastapi import FastAPI
from sqlalchemy import update

from harvester.db import Database
from harvester.queue.models import Run, Task
from harvester.queue.store import QueueStore
from harvester.workers.client import WorkerFeatures, WorkerInfo, WorkerLimits
from harvester.workers.service import CheckResult, WorkerService
from queue_tools import OPTIONS

LONG_URL: Final = (
    "https://www.lernportal-beispiel.example/unterrichtsmaterialien/sekundarstufe-eins/mathematik/"
    "bruchrechnung/arbeitsblaetter/brueche-addieren-und-subtrahieren-mit-loesungen.html?ansicht=druck"
)
_ERRORS: Final[list[tuple[str, int | None]]] = [
    ("timeout", None),
    ("target_http_error", 404),
    ("bot_protection", 403),
    ("login_required", 200),
    ("blocked_by_robots", None),
    ("target_http_error", 500),
]


def workers_of(app: FastAPI) -> WorkerService:
    service = app.state.workers
    assert isinstance(service, WorkerService)
    return service


def queue_of(app: FastAPI) -> QueueStore:
    store = app.state.queue
    assert isinstance(store, QueueStore)
    return store


def set_task(database: Database, task_id: int, **values: Any) -> None:
    with database.write() as session:
        session.execute(update(Task).where(Task.id == task_id).values(**values))


def info(*, role: str = "admin", **features: Any) -> WorkerInfo:
    known: dict[str, Any] = {
        "jobs": True,
        "browser": True,
        "unblock": role == "admin",
        "ocr": True,
        "search": True,
        "compliance_choice": True,
        "compliance_default": "enforce",
    }
    return WorkerInfo(
        version="0.1.17",
        role="admin" if role == "admin" else "user",
        features=WorkerFeatures(**(known | features)),
        limits=WorkerLimits(batch_max_urls=1000, rate_limit_per_minute=120),
    )


def fill(app: FastAPI, database: Database, clock: Callable[[], datetime]) -> None:
    """60 pages in four runs: one reads, one is paused, one waits for contract mode, one is over."""
    now = clock()
    workers, queue = workers_of(app), queue_of(app)
    hetzner = workers.add("Hetzner Falkenstein", "https://extract-1.example.org", "k" * 20)
    workers.record_check(hetzner.id, CheckResult(info=info(), address="203.0.113.7"))
    second = workers.add("Hetzner Zweitdienst", "https://extract-2.example.org", "k" * 20, 8)
    limited = info(role="user", ocr=False, compliance_choice=False, compliance_default="report")
    workers.record_check(second.id, CheckResult(info=limited, address="203.0.113.7"))
    school = workers.add("Schulserver", "http://192.0.2.44:8080", "k" * 20)
    workers.record_check(school.id, CheckResult(error="unreachable"))

    def pages(host: str, count: int) -> list[str]:
        return [f"https://{host}/artikel/thema-{n:03}" for n in range(1, count + 1)]

    over = queue.create_run("Linkliste Biologie", pages("biologie.example", 10), OPTIONS)
    paused = queue.create_run("Geschichte digital", pages("geschichte.example", 8), OPTIONS)
    queue.create_run("Lernportal Mathematik", [LONG_URL, *pages("mathe.example", 34)], OPTIONS)
    first = 1
    for states in (
        ["done"] * 9 + ["partial"],
        ["done"] * 3 + ["failed"] * 2 + ["queued"] * 3,
        ["failed"] * 7 + ["done"] * 14 + ["sent"] * 6 + ["queued"] * 8,
    ):
        for offset, state in enumerate(states):
            values: dict[str, Any] = {"state": state}
            ended = now - timedelta(minutes=2 + offset * 3)
            if state == "sent":
                ended = now
            if state != "queued":
                values |= {
                    "worker_id": hetzner.id if offset % 3 else second.id,
                    "sent_at": ended - timedelta(seconds=4),
                    "attempts": 1,
                }
            if state in ("done", "partial", "failed"):
                values |= {"finished_at": ended, "mode_used": "fast"}
            if state == "partial":
                values |= {"error_code": "content_too_short", "error_message": "12 words"}
            if state == "failed":
                code, status = _ERRORS[offset % len(_ERRORS)]
                values |= {
                    "error_code": code,
                    "error_message": f"{code}: details of the worker",
                    "upstream_status": status,
                    "attempts": 3,
                }
            if state == "queued" and offset == len(states) - 1:
                values |= {
                    "error_code": "timeout",
                    "attempts": 1,
                    "not_before": now + timedelta(minutes=2),
                }
            set_task(database, first + offset, **values)
        first += len(states)
    with database.write() as session:
        session.execute(update(Run).values(created_at=now - timedelta(hours=2)))
        session.execute(
            update(Run)
            .where(Run.id == over)
            .values(state="finished", finished_at=now - timedelta(minutes=2))
        )
    queue.pause(paused)
    queue.create_run("Partnerverlag", pages("verlag.example", 7), OPTIONS, contract=True)

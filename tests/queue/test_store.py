"""Runs, tasks and figures, without a dispatcher."""

import json
import statistics
import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from conftest import Clock
from harvester.accounts.service import AccountService
from harvester.db import Database
from harvester.queue.models import Run, SitePause, Task, WorkerJob
from harvester.queue.scheduler import Scheduler
from harvester.queue.store import (
    QueueStore,
    RunNotFoundError,
    RunView,
    TaskFilter,
    WorkerStats,
    site_of,
)
from harvester.secrets import SecretBox
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.workers.client import ExtractOptions
from harvester.workers.service import WorkerService
from queue_tools import OPTIONS, ready_worker, tasks_of, urls
from sourcing import add_users
from speed import cost_of


@pytest.fixture
def store(database: Database, clock: Clock) -> QueueStore:
    return QueueStore(database, clock)


@pytest.fixture
def workers(database: Database, secrets: SecretBox, clock: Clock) -> WorkerService:
    return WorkerService(database, secrets, clock)


def view(store: QueueStore, run_id: int) -> RunView:
    (one,) = store.runs(run_id=run_id)
    return one


def change(database: Database, task_id: int, **values: Any) -> None:
    with database.write() as session:
        task = session.get_one(Task, task_id)
        for name, value in values.items():
            setattr(task, name, value)


def test_a_new_run(store: QueueStore, database: Database, clock: Clock) -> None:
    run_id = store.create_run(
        "Artikel",
        [" https://B.example/2 ", "https://a.example/1?x=1", "https://B.example/2"],
        ExtractOptions(mode="browser"),
        contract=True,
        pages_per_minute=30,
        pages_at_once=2,
    )

    one = view(store, run_id)
    assert (one.title, one.kind, one.state, one.contract) == ("Artikel", "harvest", "active", True)
    assert (one.pages_per_minute, one.pages_at_once) == (30, 2)
    assert (one.created_at, one.finished_at, one.created_by) == (clock(), None, None)
    assert (one.total, one.open, one.errors) == (2, 2, {})
    assert one.counts == {
        "queued": 2,
        "sent": 0,
        "done": 0,
        "partial": 0,
        "failed": 0,
        "cancelled": 0,
    }
    first, second = tasks_of(database)
    assert (first.position, first.url, first.host) == (0, "https://B.example/2", "b.example")
    assert (second.position, second.host, second.attempts) == (1, "a.example", 0)
    with database.read() as session:
        stored = ExtractOptions.model_validate(session.get_one(Run, run_id).options)
    assert stored == ExtractOptions(mode="browser", contract=True)


@pytest.mark.parametrize(
    "url",
    [
        "example.org",
        "ftp://example.org/a",
        "https://",
        "https://[::1",
        "",
        "https://example.org/" + "a" * 2029,
        "https://example.org/a\nb",
        "https://example.org/\ud800",
    ],
)
def test_an_address_that_no_worker_can_read(
    store: QueueStore, database: Database, url: str
) -> None:
    """One of them would make a worker refuse the whole batch."""
    run_id = store.create_run("Run", [url, "https://example.org/" + "a" * 2028], OPTIONS)

    first, second = tasks_of(database)
    assert (first.state, first.error_code) == ("failed", "invalid_url")
    assert second.state == "queued"
    assert view(store, run_id).errors == {"invalid_url": 1}
    assert store.retry_failed(run_id) == 0
    json.dumps(first.url)

    alone = store.create_run("Run", [url], OPTIONS)
    assert view(store, alone).state == "finished"


@pytest.mark.parametrize(
    ("url", "site"),
    [
        ("https://www.example.org/a", "example.org"),
        ("https://WWW.Example.org", "example.org"),
        ("https://www2.example.org", "www2.example.org"),
        ("https://www.de/a", "www.de"),
        ("http://192.0.2.1/", "192.0.2.1"),
    ],
)
def test_the_name_of_a_website(url: str, site: str) -> None:
    assert site_of(url) == site


def test_what_a_run_cannot_be(store: QueueStore) -> None:
    for given, values in (
        ([], {}),
        (urls(1), {"pages_per_minute": 0}),
        (urls(1), {"pages_at_once": 0}),
        (urls(1), {"options": ExtractOptions(contract=True)}),  # not without saying so
    ):
        with pytest.raises(ValueError, match=r"run needs|contract"):
            store.create_run("Run", given, **({"options": OPTIONS} | values))
    assert store.runs() == []


def test_an_unknown_run(store: QueueStore) -> None:
    for action in (store.pause, store.resume, store.cancel, store.retry_failed):
        with pytest.raises(RunNotFoundError):
            action(7)
    assert store.runs(run_id=7) == []


def test_pause_and_resume(store: QueueStore) -> None:
    run_id = store.create_run("Run", urls(1), OPTIONS)

    store.resume(run_id)
    assert view(store, run_id).state == "active"
    store.pause(run_id)
    store.pause(run_id)
    assert view(store, run_id).state == "paused"
    store.resume(run_id)
    assert view(store, run_id).state == "active"
    store.cancel(run_id)
    for action in (store.pause, store.resume):
        action(run_id)
        assert view(store, run_id).state == "cancelled"


def test_cancel_keeps_what_is_read(store: QueueStore, database: Database, clock: Clock) -> None:
    run_id = store.create_run("Run", urls(4), OPTIONS)
    done, sent, *_ = tasks_of(database)
    change(database, done.id, state="done")
    change(database, sent.id, state="sent")

    clock.advance(minutes=1)
    store.cancel(run_id)
    clock.advance(minutes=1)
    store.cancel(run_id)

    one = view(store, run_id)
    assert (one.state, one.finished_at) == ("cancelled", clock() - timedelta(minutes=1))
    assert (one.counts["done"], one.counts["cancelled"], one.open) == (1, 3, 0)


def test_retry(store: QueueStore, database: Database, clock: Clock) -> None:
    run_id = store.create_run("Run", urls(5), OPTIONS)
    ids = [task.id for task in tasks_of(database)]
    for task_id, code in zip(ids, ("timeout", "timeout", "dns_error", "dns_error"), strict=False):
        change(database, task_id, state="failed", attempts=3, error_code=code, finished_at=clock())
    change(database, ids[4], state="done")
    with database.write() as session:
        run = session.get_one(Run, run_id)
        run.state, run.finished_at = "finished", clock()
    assert view(store, run_id).errors == {"dns_error": 2, "timeout": 2}

    assert store.retry_failed(run_id, task_id=ids[0]) == 1
    first = tasks_of(database)[0]
    assert (first.state, first.attempts, first.error_code, first.finished_at) == (
        "queued",
        0,
        None,
        None,
    )
    assert (view(store, run_id).state, view(store, run_id).finished_at) == ("active", None)
    assert store.retry_failed(run_id, "dns_error") == 2
    assert store.retry_failed(run_id, "dns_error") == 0
    assert store.retry_failed(run_id) == 1
    assert view(store, run_id).counts["queued"] == 4

    change(database, ids[0], state="failed")
    assert store.failed_pages() == 1
    assert store.tasks(TaskFilter()).items[0].run_state == "active"
    store.cancel(run_id)
    assert store.retry_failed(run_id) == 0
    assert store.failed_pages() == 0  # nobody can do anything about it
    assert store.tasks(TaskFilter()).items[0].run_state == "cancelled"


def test_a_page_that_is_gone_is_not_asked_for_again(
    store: QueueStore, database: Database, clock: Clock
) -> None:
    run_id = store.create_run("Run", urls(4), OPTIONS)
    ids = [task.id for task in tasks_of(database)]
    for task_id, code in zip(ids, ("page_gone", "invalid_url", "timeout", None), strict=True):
        change(database, task_id, state="failed", error_code=code, finished_at=clock())
    assert view(store, run_id).retryable == 2
    assert store.retry_failed(run_id) == 2
    assert view(store, run_id).errors == {"invalid_url": 1, "page_gone": 1}
    assert store.retry_failed(run_id) == 0
    # The website may have it again, and somebody who asks for this page knows that.
    assert store.retry_failed(run_id, task_id=ids[0]) == 1


def test_how_long_a_run_still_takes(
    store: QueueStore, database: Database, workers: WorkerService, clock: Clock
) -> None:
    ready_worker(workers)
    run_id = store.create_run("Run", urls(100), OPTIONS)
    ids = [task.id for task in tasks_of(database)]
    assert view(store, run_id).minutes_left is None  # nothing is known yet

    begun = clock()
    clock.advance(minutes=2)
    for task_id in ids[:4]:
        change(database, task_id, state="done", sent_at=begun, finished_at=clock())
    change(database, ids[5], state="sent", sent_at=clock())
    assert view(store, run_id).minutes_left is None  # four pages say too little
    change(database, ids[4], state="failed", sent_at=begun, finished_at=clock())
    assert view(store, run_id).minutes_left == 38  # 95 pages, 5 in two minutes

    store.pause(run_id)
    assert view(store, run_id).minutes_left is None
    store.resume(run_id)
    clock.advance(minutes=11)  # what was so long ago says nothing about now
    assert view(store, run_id).minutes_left is None


def test_the_sources_that_have_pages(store: QueueStore, database: Database, clock: Clock) -> None:
    add_users(database)
    sources = SourceService(database, clock, queue=store)
    first, _second = (sources.create(SourceDraft("list", name=name), 1) for name in "AB")
    store.create_run("-", urls(1), OPTIONS)
    assert store.source_ids() == set()
    store.create_run("A", urls(1), OPTIONS, source_id=first)
    assert store.source_ids() == {first}


def test_the_tasks_of_a_source(store: QueueStore, database: Database, clock: Clock) -> None:
    add_users(database)
    sources = SourceService(database, clock, queue=store)
    first, second = (sources.create(SourceDraft("list", name=name), 1) for name in "AB")
    store.create_run("A", urls(3), OPTIONS, source_id=first)
    store.cancel(1)
    newer = store.create_run("A", urls(2), OPTIONS, source_id=first)
    store.create_run("B", urls(4), OPTIONS, source_id=second)
    store.create_run("-", urls(5), OPTIONS)

    found = store.tasks(TaskFilter(source_id=first))
    assert [one.run_id for one in found.items] == [newer] * 2 + [1] * 3  # the newest first
    assert store.tasks(TaskFilter(source_id=first, state="cancelled")).total == 3
    assert store.tasks(TaskFilter(source_id=second, run_id=newer)).total == 0
    assert store.tasks(TaskFilter(source_id=99)).total == 0


def test_a_page_that_is_gone_is_no_failure(
    store: QueueStore, database: Database, clock: Clock
) -> None:
    """Nobody can do anything about it, whether it has answered 410 or the website names it no
    more."""
    add_users(database)
    sources = SourceService(database, clock, queue=store)
    source_id = sources.create(SourceDraft("list", name="A"), 1)
    sources.replace_list(source_id, [FoundPage(url, "file") for url in urls(3)], 1)
    with database.read() as session:
        ids = list(session.scalars(select(Page.id).order_by(Page.id)))
    store.create_run("A", urls(4), OPTIONS, source_id=source_id, page_ids=[*ids, None])
    for task in tasks_of(database):
        change(database, task.id, state="failed", error_code="target_http_error")
    assert store.failed_pages() == 4
    for page_id, by in zip(ids, ("answer", "missing"), strict=False):
        with database.write() as session:
            session.execute(
                update(Page).where(Page.id == page_id).values(gone_at=clock(), gone_by=by)
            )
    assert store.failed_pages() == 2


def test_a_page_whose_answer_was_unreadable_is_retried_alone(
    store: QueueStore, workers: WorkerService, database: Database, clock: Clock
) -> None:
    worker = ready_worker(workers)
    run_id = store.create_run("Run", urls(4), OPTIONS)
    for task, code in zip(tasks_of(database), ("unreadable_answer", "timeout"), strict=False):
        change(database, task.id, state="failed", attempts=3, error_code=code)
    assert store.retry_failed(run_id) == 2

    batches = Scheduler(database, clock).round([worker], [worker.id]).batches
    assert sorted(len(batch.urls) for batch in batches) == [1, 3]
    assert (urls(1)[0],) in [batch.urls for batch in batches]


def test_a_removed_user_leaves_the_run(
    store: QueueStore, database: Database, service: AccountService
) -> None:
    service.complete_setup("Anna", "correct horse", None)
    run_id = store.create_run("Run", urls(1), OPTIONS, created_by=1)
    assert view(store, run_id).created_by == 1

    with database.write() as session:
        session.connection().exec_driver_sql("DELETE FROM users")

    assert view(store, run_id).created_by is None


def test_every_address_needs_its_page(store: QueueStore) -> None:
    with pytest.raises(ValueError, match="zip"):
        store.create_run("Run", urls(2), OPTIONS, page_ids=[1])


def test_the_list_of_runs(store: QueueStore) -> None:
    ids = [store.create_run(f"Run {n}", urls(1), OPTIONS) for n in range(4)]
    store.cancel(ids[1])
    store.pause(ids[2])

    assert [run.id for run in store.runs()] == ids[::-1]
    assert [run.id for run in store.runs(limit=2)] == [ids[3], ids[2]]
    assert [run.id for run in store.runs(states=("active", "paused"))] == [ids[3], ids[2], ids[0]]


def test_why_nothing_moves(
    store: QueueStore, workers: WorkerService, database: Database, clock: Clock
) -> None:
    run_id = store.create_run("Run", urls(2), OPTIONS)
    contract = store.create_run("Contract", urls(1), OPTIONS, contract=True)
    assert view(store, run_id).waits == "no_worker"

    worker = ready_worker(workers, role="user")
    assert view(store, run_id).waits is None
    assert view(store, contract).waits == "no_contract_worker"

    with database.write() as session:
        session.add(SitePause(host="example.org", until=clock() + timedelta(minutes=1), step=1))
    assert view(store, run_id).waits == "sites_paused"
    clock.advance(minutes=1)
    assert view(store, run_id).waits is None

    first, second, _ = tasks_of(database)
    change(database, first.id, not_before=clock() + timedelta(minutes=1))
    assert view(store, run_id).waits is None
    change(database, second.id, not_before=clock() + timedelta(minutes=1))
    assert view(store, run_id).waits == "retry_wait"
    change(database, second.id, state="sent")
    assert view(store, run_id).waits is None

    change(database, second.id, state="queued")
    workers.set_enabled(worker.id, False)
    assert view(store, run_id).waits == "no_worker"
    workers.set_enabled(worker.id, True)
    assert view(store, run_id).waits == "no_ready_worker"
    store.pause(run_id)
    assert view(store, run_id).waits is None


def test_the_earliest_of_several_reasons_to_wait(
    store: QueueStore, workers: WorkerService, database: Database, clock: Clock
) -> None:
    ready_worker(workers)
    pages = [f"https://{host}.example/" for host in ("a", "b", "c", "d")]
    run_id = store.create_run("Run", pages, OPTIONS)
    _, _, c, d = tasks_of(database)
    now = clock()

    def soon(minutes: int) -> datetime:
        return now + timedelta(minutes=minutes)

    with database.write() as session:
        session.add(SitePause(host="a.example", until=soon(5), step=1))
        session.add(SitePause(host="b.example", until=soon(4), step=1))
        session.add(SitePause(host="foreign.example", until=soon(1), step=1))
    change(database, c.id, not_before=soon(3))
    assert view(store, run_id).waits is None  # d can go
    change(database, d.id, not_before=soon(2))

    one = view(store, run_id)
    assert (one.waits, one.next_retry_at) == ("retry_wait", soon(2))
    assert (one.paused_until, one.paused_host) == (soon(4), "b.example")
    for task in (c, d):
        change(database, task.id, not_before=soon(9))
    one = view(store, run_id)
    assert (one.waits, one.next_retry_at) == ("sites_paused", soon(9))
    assert (one.paused_until, one.paused_host) == (soon(4), "b.example")


def test_a_page_of_a_paused_site_may_have_to_wait_longer(
    store: QueueStore, workers: WorkerService, database: Database, clock: Clock
) -> None:
    ready_worker(workers)
    pages = [f"https://{host}.example/{n}" for host in ("a", "b") for n in range(2)]
    run_id = store.create_run("Run", pages, OPTIONS)
    now = clock()
    with database.write() as session:
        session.add(SitePause(host="a.example", until=now + timedelta(minutes=2), step=1))
        session.add(SitePause(host="b.example", until=now + timedelta(minutes=5), step=1))
    first, second, *_ = tasks_of(database)
    change(database, first.id, not_before=now + timedelta(minutes=4))
    one = view(store, run_id)
    assert (one.paused_host, one.paused_until) == ("a.example", now + timedelta(minutes=2))

    change(database, second.id, not_before=now + timedelta(minutes=3))
    one = view(store, run_id)
    assert (one.paused_host, one.paused_until) == ("a.example", now + timedelta(minutes=3))
    change(database, second.id, not_before=now + timedelta(minutes=9))
    change(database, first.id, not_before=now + timedelta(minutes=8))
    one = view(store, run_id)
    assert (one.paused_host, one.paused_until) == ("b.example", now + timedelta(minutes=5))


def test_a_worker_that_was_not_checked_yet_may_be_able(
    store: QueueStore, workers: WorkerService
) -> None:
    browser = OPTIONS.model_copy(update={"mode": "browser"})
    runs = [
        store.create_run("Contract", urls(1), OPTIONS, contract=True),
        store.create_run("Browser", urls(1), browser),
    ]
    ready_worker(workers, role="user", browser=False)
    assert [view(store, one).waits for one in runs] == ["no_contract_worker", "no_browser_worker"]
    workers.add("New", "https://new.example", "key")
    assert [view(store, one).waits for one in runs] == ["no_ready_worker"] * 2


def test_why_a_run_for_a_browser_does_not_move(store: QueueStore, workers: WorkerService) -> None:
    options = OPTIONS.model_copy(update={"mode": "browser"})
    run_id = store.create_run("Run", urls(1), options)
    contract = store.create_run("Contract", urls(1), options, contract=True)
    plain = store.create_run("Plain", urls(1), OPTIONS)

    ready_worker(workers, browser=False)
    assert view(store, run_id).waits == view(store, contract).waits == "no_browser_worker"
    assert view(store, plain).waits is None
    ready_worker(workers, "Two", unblock=False)
    assert view(store, run_id).waits is None
    # One could do the contract and another one has a browser, but none has both.
    assert view(store, contract).waits == "no_browser_worker"


def test_the_list_of_tasks(store: QueueStore, database: Database, workers: WorkerService) -> None:
    first = store.create_run("First", urls(120), OPTIONS)
    second = store.create_run("Second", ["https://other.example/100%25_A"], OPTIONS)
    worker = ready_worker(workers)
    tasks = tasks_of(database)
    change(database, tasks[3].id, state="failed", error_code="timeout", worker_id=worker.id)

    page = store.tasks(TaskFilter(run_id=first))
    assert (page.total, page.page, page.pages, len(page.items)) == (120, 1, 3, 50)
    assert [one.position for one in page.items] == list(range(50))
    assert page.items[0].run_title == "First"
    last = store.tasks(TaskFilter(run_id=first), 9)
    assert (last.page, len(last.items)) == (3, 20)
    assert store.tasks(TaskFilter(), 0).items[0].run_id == second  # the newest first

    def found(**filter: Any) -> list[int]:
        return [one.id for one in store.tasks(TaskFilter(**filter)).items]

    failed = [tasks[3].id]
    assert found(state="failed") == failed
    assert found(error_code="timeout") == failed
    assert found(worker_id=worker.id) == failed
    assert found(text="ORG/119") == [tasks[119].id]
    assert found(text="%25_A") == [tasks[120].id]  # no pattern
    assert found(text="%", run_id=first) == []
    empty = store.tasks(TaskFilter(state="done"))
    assert (empty.total, empty.page, empty.pages, list(empty.items)) == (0, 1, 1, [])


def test_the_figures_of_a_worker(
    store: QueueStore, database: Database, workers: WorkerService, clock: Clock
) -> None:
    worker, idle = ready_worker(workers), ready_worker(workers, "Two")
    store.create_run("Run", urls(8), OPTIONS)
    states = ("done", "partial", "failed", "failed", "sent", "queued")
    for number, (task, state) in enumerate(zip(tasks_of(database), states, strict=False)):
        ended = clock() - timedelta(minutes=5 * number)
        finished = state not in ("sent", "queued")
        change(
            database,
            task.id,
            state=state,
            worker_id=None if state == "queued" else worker.id,
            sent_at=ended - timedelta(seconds=4 + number),
            finished_at=ended if finished else None,
            error_code=f"error-{number}" if state == "failed" else None,
        )
    old = tasks_of(database)[6]
    change(
        database,
        old.id,
        state="done",
        worker_id=worker.id,
        sent_at=clock() - timedelta(days=1, seconds=9),
        finished_at=clock() - timedelta(days=1),
    )

    stats = store.worker_stats()

    assert stats[idle.id] == WorkerStats()
    assert stats[worker.id] == WorkerStats(
        in_work=1,
        finished_today=4,
        pages_per_minute=0.3,  # 0, 5 and 10 minutes ago
        average_seconds=(4 + 5 + 6 + 7 + 9) / 5,
        error_share=2 / 5,
        last_error="error-2",
        last_error_at=clock() - timedelta(minutes=10),
    )


@pytest.mark.xdist_group("measured")
def test_a_large_run_is_stored_quickly(store: QueueStore) -> None:
    pages = [url for host in range(50) for url in urls(400, f"host{host}.example")]

    run_id = store.create_run("Large", pages, OPTIONS)
    spent = cost_of(lambda: store.create_run("Again", pages, OPTIONS), 5)

    assert view(store, run_id).counts["queued"] == 20_000
    print(f"20,000 pages stored in {spent:.2f} s")
    assert spent < 5


@pytest.fixture
def hundred_thousand(
    store: QueueStore, database: Database, workers: WorkerService, clock: Clock
) -> int:
    worker = ready_worker(workers)
    run_id = store.create_run("Run", urls(1), OPTIONS)
    row = {"run_id": run_id, "host": "example.org", "state": "done", "attempts": 1}
    with database.write() as session:
        session.connection().execute(
            insert(Task),
            [
                row
                | {
                    "position": n,
                    "url": f"https://example.org/{n}",
                    "worker_id": worker.id,
                    "sent_at": clock() - timedelta(seconds=n / 10 + 3),
                    "finished_at": clock() - timedelta(seconds=n / 10),
                }
                for n in range(1, 100_001)
            ],
        )
    return worker.id


@pytest.mark.xdist_group("measured")
def test_the_figures_are_quick(store: QueueStore, hundred_thousand: int) -> None:
    stats = store.worker_stats()[hundred_thousand]
    spent = cost_of(store.worker_stats, 0.2)

    assert stats.finished_today == 100_000
    assert stats.average_seconds == pytest.approx(3)
    print(f"figures of 100,000 tasks in {spent * 1000:.0f} ms")
    assert spent < 0.2


@pytest.mark.xdist_group("measured")
def test_the_queue_page_is_quick(store: QueueStore, hundred_thousand: int) -> None:
    def page() -> None:
        store.runs()
        store.tasks(TaskFilter(text="99"), 3)

    spent = cost_of(page, 1)

    print(f"runs and tasks of 100,000 tasks in {spent * 1000:.0f} ms")
    assert spent < 1


# A round of planning


@pytest.mark.xdist_group("measured")
def test_a_round_is_quick_however_many_wait(
    store: QueueStore, database: Database, workers: WorkerService, clock: Clock
) -> None:
    """50 active runs with 100,000 waiting pages, of one website, of 20 or each of its own."""
    for number in range(50):
        hosts = (1, 20, 2000)[number % 3]
        pages = [f"https://h{number}-{n % hosts}.example/{n}" for n in range(1970)]
        shared = [f"https://shared-{n % 7}.example/{number}/{n}" for n in range(30)]
        store.create_run(
            "Run", shared + pages, OPTIONS, pages_per_minute=60 + number, pages_at_once=8
        )
    ready = [ready_worker(workers, name, max_pages=80) for name in ("One", "Two", "Three")]
    scheduler = Scheduler(database, clock)
    spent, sent = [], []
    for _ in range(12):
        began = time.process_time()
        batches = scheduler.round(ready, [one.id for one in ready]).batches
        spent.append(time.process_time() - began)
        sent.append(sum(len(batch.urls) for batch in batches))
        clock.advance(seconds=2)
        with database.write() as session:  # all of it comes back at once
            session.connection().exec_driver_sql("UPDATE tasks SET state='done' WHERE state='sent'")
            for row in session.query(WorkerJob):
                row.closed_at = clock()

    print(f"rounds of planning: {[round(one * 1000) for one in spent]} ms, pages: {sent}")
    # GitHub's runners need 0.1 s; a round that grows with the queue would need seconds.
    assert statistics.median(spent) < 0.25
    assert min(sent) > 0
    with database.read() as session:
        assert session.query(Task.run_id).where(Task.state == "done").distinct().count() == 50

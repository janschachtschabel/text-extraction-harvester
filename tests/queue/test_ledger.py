"""What becomes of pages at a worker: results, retries, pauses of websites, lost jobs."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from conftest import Clock
from harvester.db import Database
from harvester.queue.ledger import LOST, Ledger
from harvester.queue.models import SitePause, Task, WorkerJob
from harvester.queue.scheduler import Batch, Scheduler
from harvester.queue.store import QueueStore, ResultHandler, ignore_result
from harvester.secrets import SecretBox
from harvester.workers.client import PageError, PageResult
from harvester.workers.service import WorkerService, WorkerView
from queue_tools import OPTIONS, Recorder, bad, good, ready_worker, tasks_of, urls


class Bench:
    """The queue without a network: ``send`` plans a round, and the test plays the worker."""

    def __init__(self, database: Database, secrets: SecretBox, clock: Clock) -> None:
        self.database, self.clock = database, clock
        self.store = QueueStore(database, clock)
        self.workers = WorkerService(database, secrets, clock)
        self.scheduler = Scheduler(database, clock)
        self.ledger = self.with_handler(ignore_result)

    def with_handler(self, handler: ResultHandler) -> Ledger:
        self.ledger = Ledger(self.database, handler, self.clock)
        return self.ledger

    def worker(self, name: str = "One", **changes: Any) -> WorkerView:
        return ready_worker(self.workers, name, **changes)

    def send(self) -> list[Batch]:
        views = self.workers.list_workers()
        ready = [view.id for view in views if view.state == "ready"]
        batches = self.scheduler.round(views, ready).batches
        for batch in batches:
            assert self.ledger.accepted(batch.row_id, f"job-{batch.row_id}")
        return batches

    def answer(self, result: PageResult) -> Task:
        """Send the only waiting page and let it end with ``result``."""
        (batch,) = self.send()
        self.ledger.take_over(batch.row_id, [(0, result)], complete=True)
        with self.database.read() as session:
            return session.query(Task).order_by(Task.finished_at.desc(), Task.id).all()[-1]

    def pause(self, host: str = "example.org") -> float | None:
        """The seconds that the website still has to rest."""
        with self.database.read() as session:
            pause = session.get(SitePause, host)
            return None if pause is None else (pause.until - self.clock()).total_seconds()

    def rest_for_five_seconds(self, host: str) -> None:
        with self.database.write() as session:
            session.add(SitePause(host=host, until=self.clock() + timedelta(seconds=5), step=1))

    def states(self) -> list[str]:
        return [task.state for task in tasks_of(self.database)]


@pytest.fixture
def bench(database: Database, secrets: SecretBox, clock: Clock) -> Bench:
    return Bench(database, secrets, clock)


def test_results_are_taken_over_once(bench: Bench) -> None:
    seen = Recorder()
    ledger = bench.with_handler(seen)
    worker = bench.worker()
    run_id = bench.store.create_run("Run", urls(4), OPTIONS)
    (batch,) = bench.send()
    assert bench.states() == ["sent"] * 4
    bench.clock.advance(seconds=3)

    first = ledger.take_over(batch.row_id, [(2, good()), (0, good("partial"))], complete=False)
    assert first.outcomes == ["done", "partial"]
    assert first.pages == {1: urls(4)[1], 3: urls(4)[3]}
    again = ledger.take_over(
        batch.row_id, [(2, bad()), (0, good()), (17, good()), (-1, good())], complete=False
    )
    assert again.outcomes == []
    last = ledger.take_over(
        batch.row_id, [(1, good()), (3, bad("login_required", retryable=False))], complete=True
    )
    assert (last.pages, last.outcomes) == ({}, ["done", "failed"])
    late = ledger.take_over(batch.row_id, [(1, bad())], complete=True)
    assert (late.pages, late.outcomes) == ({}, [])

    assert seen.calls == [
        (urls(4)[2], "done"),
        (urls(4)[0], "partial"),
        (urls(4)[1], "done"),
        (urls(4)[3], "failed"),
    ]
    page = tasks_of(bench.database)[3]
    assert (page.state, page.attempts, page.worker_id) == ("failed", 1, worker.id)
    assert (page.error_code, page.error_message) == ("login_required", "login_required.")
    assert page.sent_at
    assert page.finished_at == bench.clock() == page.sent_at + timedelta(seconds=3)
    done = tasks_of(bench.database)[1]
    assert (done.mode_used, done.upstream_status, done.error_code) == ("fast", 200, None)
    (run,) = bench.store.runs(run_id=run_id)
    assert (run.state, run.finished_at) == ("finished", bench.clock())
    assert ledger.open_jobs(worker.id) == []


def test_a_page_has_three_attempts(bench: Bench) -> None:
    seen = Recorder()
    bench.with_handler(seen)
    bench.worker()
    run_id = bench.store.create_run("Run", urls(1), OPTIONS)

    for wait in (30, 120):
        page = bench.answer(bad("timeout"))
        assert (page.state, page.error_code, page.finished_at) == ("queued", "timeout", None)
        assert page.not_before == bench.clock() + timedelta(seconds=wait)
        bench.clock.advance(seconds=wait - 1)
        assert bench.send() == []
        bench.clock.advance(seconds=1)
        assert seen.calls == []
    page = bench.answer(bad("timeout"))

    assert (page.state, page.attempts, page.not_before) == ("failed", 3, None)
    assert seen.calls == [(urls(1)[0], "failed")]
    assert bench.store.runs(run_id=run_id)[0].state == "finished"

    assert bench.store.retry_failed(run_id) == 1
    assert bench.store.runs(run_id=run_id)[0].state == "active"
    assert bench.answer(good()).state == "done"
    assert bench.store.runs(run_id=run_id)[0].state == "finished"


@pytest.mark.parametrize(
    "result", [bad("bot_protection", retryable=True), bad("dns_error", retryable=False)]
)
def test_what_is_never_tried_again(bench: Bench, result: PageResult) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)

    page = bench.answer(result)

    assert (page.state, page.attempts) == ("failed", 1)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "target_http_error"),
        (429, "target_busy"),
        (503, "target_busy"),
        (500, "target_failed"),
        (None, "target_http_error"),
    ],
)
def test_a_website_in_trouble_is_no_missing_page(
    bench: Bench, status: int | None, code: str
) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)
    result = bad("target_http_error", retryable=False, upstream_status=status)
    assert bench.answer(result).error_code == code


# Pauses of websites


@pytest.mark.parametrize(
    "refusal",
    [
        bad("target_http_error", upstream_status=429),
        bad("target_http_error", upstream_status=503),
    ],
)
def test_a_website_is_paused_longer_each_time(bench: Bench, refusal: PageResult) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(8), OPTIONS)
    (batch,) = bench.send()
    bench.ledger.take_over(batch.row_id, [(n, refusal) for n in range(8)], complete=True)
    assert bench.pause() == 60  # once for all of them

    for seconds in (120, 240, 480, 900, 900):
        bench.store.create_run("Next", urls(1, start=100 + seconds), OPTIONS)
        while not (batches := bench.send()):
            rest = bench.pause()
            assert rest is not None
            bench.clock.advance(seconds=max(rest, 1))
        for batch in batches:
            bench.ledger.take_over(
                batch.row_id, [(n, refusal) for n in range(len(batch.urls))], complete=True
            )
        assert bench.pause() == seconds

    # It survives a restart, and holds for every run and worker.
    bench.scheduler = Scheduler(bench.database, bench.clock)
    bench.worker("Two")
    bench.store.create_run("Other", urls(1, start=5000), OPTIONS)
    assert bench.send() == []

    bench.clock.advance(seconds=900)
    for batch in bench.send():
        bench.ledger.take_over(
            batch.row_id, [(n, good()) for n in range(len(batch.urls))], complete=True
        )
    assert bench.pause() is None


REFUSED = bad("target_http_error", upstream_status=503)


def finish(bench: Bench, outcome: Callable[[str], PageResult]) -> list[str]:
    """Let the next pages end; return their addresses."""
    while not (batches := bench.send()):
        bench.clock.advance(seconds=5)
    for batch in batches:
        results = [(n, outcome(url)) for n, url in enumerate(batch.urls)]
        bench.ledger.take_over(batch.row_id, results, complete=True)
    return [url for batch in batches for url in batch.urls]


@pytest.mark.parametrize("answers_first", [False, True])
def test_one_page_that_is_always_refused_pauses_its_website_once(
    bench: Bench, answers_first: bool
) -> None:
    """The others go on while it waits for its next attempts."""
    bench.worker()
    wrong, *others = urls(40)
    bench.store.create_run("Run", [wrong], OPTIONS, pages_per_minute=600)
    began = bench.clock()
    finish(bench, lambda _: REFUSED)
    assert bench.pause() == 60

    if answers_first:  # then nothing is left of the pause when it is refused again
        bench.store.create_run("Before", ["https://example.org/first"], OPTIONS)
        bench.clock.advance(seconds=60)
        with bench.database.write() as session:
            session.query(Task).filter(Task.url == wrong).update(
                {"not_before": bench.clock() + timedelta(seconds=10)}
            )
        assert finish(bench, lambda _: good()) == ["https://example.org/first"]
        assert bench.pause() is None

    bench.store.create_run("Others", others, OPTIONS, pages_per_minute=600)
    while not all(task.finished_at for task in tasks_of(bench.database)):
        finish(bench, lambda url: REFUSED if url == wrong else good())
        assert (bench.pause() or 0) <= 0
    done = [one.finished_at for one in tasks_of(bench.database) if one.state == "done"]
    assert max(one for one in done if one) - began <= timedelta(seconds=90)


def test_a_website_that_refuses_all_of_its_few_pages(bench: Bench) -> None:
    """Every page alone is refused only three times, but the pause still grows."""
    bench.worker()
    bench.store.create_run("Run", urls(4), OPTIONS)
    pauses = []
    while not all(task.finished_at for task in tasks_of(bench.database)):
        finish(bench, lambda _: REFUSED)
        pauses.append(bench.pause())
    assert pauses == [60, 120, 240]


def test_the_page_that_caused_a_pause(bench: Bench) -> None:
    bench.worker()
    url = "https://www.example.org/slow"
    run_id = bench.store.create_run("Run", [url], OPTIONS)
    finish(bench, lambda _: REFUSED)
    (view,) = bench.store.runs(run_id=run_id)
    assert (view.waits, view.paused_url) == ("sites_paused", url)
    assert view.paused_host == "www.example.org"  # as the user knows it


def test_a_website_with_and_without_www_is_one(bench: Bench) -> None:
    bench.worker()
    pages = [
        url for pair in zip(urls(20), urls(20, "www.example.org"), strict=True) for url in pair
    ]
    bench.store.create_run("Run", pages, OPTIONS, pages_per_minute=60, pages_at_once=6)
    (batch,) = bench.send()
    assert len(batch.urls) == 6  # at once, and not 6 for each name

    results = [(n, REFUSED) for n in range(6)]
    bench.ledger.take_over(batch.row_id, results, complete=True)
    assert bench.pause() == 60
    assert bench.send() == []


def test_the_reported_wait_counts(bench: Bench) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(3), OPTIONS)
    (batch,) = bench.send()

    results = [
        (0, bad("rate_limited", retry_after=7)),
        (1, bad("rate_limited", retry_after=200)),
        (2, bad("rate_limited", retry_after=9)),
    ]
    bench.ledger.take_over(batch.row_id, results, complete=True)

    assert bench.pause() == 200


def test_a_page_from_before_the_pause_does_not_end_it(bench: Bench) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(3), OPTIONS)
    (batch,) = bench.send()

    for index, result in enumerate((good(), bad(upstream_status=429), good())):
        bench.ledger.take_over(batch.row_id, [(index, result)], complete=False)

    assert bench.pause() == 60


def test_other_websites_go_on(bench: Bench) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)
    bench.answer(bad(upstream_status=503))
    bench.store.create_run("Run", urls(1) + urls(2, "other.example"), OPTIONS)

    (batch,) = bench.send()

    assert batch.urls == tuple(urls(2, "other.example"))


def test_a_worker_that_is_busy_itself_does_not_pause_a_website(bench: Bench) -> None:
    """Its own full pools answer ``rate_limited`` too, without a wait and without a status."""
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)

    page = bench.answer(bad("rate_limited"))

    assert bench.pause() is None
    assert page.not_before == bench.clock() + timedelta(seconds=30)


@pytest.mark.parametrize(("seconds", "wait"), [(300, 300), (5, 30), (99_999, 3600)])
def test_a_wait_in_the_text_is_that_of_the_page(bench: Bench, seconds: int, wait: int) -> None:
    """A media platform's refusal names it nowhere else."""
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)
    refusal = PageResult(
        status="failed",
        error=PageError(
            code="rate_limited",
            message=f"The platform asked for fewer requests. Retry after {seconds} s.",
            retryable=True,
        ),
    )

    page = bench.answer(refusal)

    assert bench.pause() is None
    assert page.not_before == bench.clock() + timedelta(seconds=wait)


# The handler


def test_a_handler_that_fails_loses_only_its_page(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = Recorder(broken=[urls(3)[1]])

    def handler(session: Session, task: Task, result: PageResult) -> None:
        session.connection().exec_driver_sql(
            "INSERT INTO site_pauses (host, until, step) "
            "VALUES (?, '2000-01-01 00:00:00.000000', 1)",
            (task.url,),
        )
        seen(session, task, result)

    ledger = bench.with_handler(handler)
    bench.worker()
    bench.store.create_run("Run", urls(3), OPTIONS)
    (batch,) = bench.send()

    taken = ledger.take_over(batch.row_id, [(n, good()) for n in range(3)], complete=True)

    assert taken.outcomes == ["done", "retried", "done"]
    first, second, third = tasks_of(bench.database)
    assert (first.state, third.state) == ("done", "done")
    assert (second.state, second.attempts, second.error_code) == ("queued", 1, "internal_error")
    with bench.database.read() as session:
        written = {pause.host for pause in session.query(SitePause)}
    assert written == {urls(3)[0], urls(3)[2]}  # nothing is left of the failed one
    assert "result_not_stored" in capsys.readouterr().out

    for wait in (30, 120):
        bench.clock.advance(seconds=wait)
        (batch,) = bench.send()
        ledger.take_over(batch.row_id, [(0, good())], complete=True)
    second = tasks_of(bench.database)[1]
    assert (second.state, second.attempts, second.error_code) == ("failed", 3, "internal_error")
    assert bench.store.runs()[0].state == "finished"


def test_a_handler_that_fails_for_a_failure(bench: Bench) -> None:
    bench.with_handler(Recorder(broken=urls(1)))
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)

    page = bench.answer(bad("login_required", retryable=False))

    assert (page.state, page.attempts, page.error_code) == ("failed", 1, "login_required")


# Jobs that end without results


def test_a_completed_job_with_missing_pages(bench: Bench) -> None:
    worker = bench.worker()
    bench.store.create_run("Run", urls(3), OPTIONS)
    (batch,) = bench.send()

    taken = bench.ledger.take_over(batch.row_id, [(1, good())], complete=True)

    assert (taken.pages, sorted(taken.outcomes)) == ({}, ["done", "retried", "retried"])
    assert bench.states() == ["queued", "done", "queued"]
    assert [task.attempts for task in tasks_of(bench.database)] == [1, 1, 1]
    assert bench.ledger.open_jobs(worker.id) == []


def test_pages_go_back_without_an_attempt(bench: Bench) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(2), OPTIONS)
    (batch,) = bench.send()

    assert bench.ledger.give_back([batch.row_id]) == 2
    assert bench.ledger.give_back([batch.row_id]) == 0

    for page in tasks_of(bench.database):
        assert (page.state, page.attempts, page.not_before) == ("queued", 0, None)
        assert (page.worker_id, page.job_row_id, page.item_index) == (None, None, None)
    late = bench.ledger.take_over(batch.row_id, [(0, good())], complete=False)
    assert (late.pages, late.outcomes) == ({}, [])
    assert bench.states() == ["queued", "queued"]


def test_a_page_that_is_lost_three_times_fails(bench: Bench) -> None:
    seen = Recorder()
    bench.with_handler(seen)
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)
    for wait in (0, 30, 120):
        bench.clock.advance(seconds=wait)
        (batch,) = bench.send()
        bench.ledger.give_back([batch.row_id], LOST)

    (page,) = tasks_of(bench.database)
    assert (page.state, page.attempts, page.error_code) == ("failed", 3, "internal_error")
    assert seen.calls == [(page.url, "failed")]
    assert bench.store.runs()[0].state == "finished"


def test_results_after_a_cancel(bench: Bench) -> None:
    bench.worker()
    run_id = bench.store.create_run("Run", urls(2), OPTIONS)
    (batch,) = bench.send()
    bench.store.cancel(run_id)

    late = bench.ledger.take_over(batch.row_id, [(0, good()), (1, bad())], complete=True)

    assert (late.pages, late.outcomes) == ({}, [])
    assert bench.states() == ["cancelled", "cancelled"]
    assert bench.store.runs(run_id=run_id)[0].state == "cancelled"


def test_a_batch_that_was_cancelled_on_its_way(bench: Bench) -> None:
    worker = bench.worker()
    run_id = bench.store.create_run("Run", urls(2), OPTIONS)
    (batch,) = bench.scheduler.round([worker], [worker.id]).batches
    bench.store.cancel(run_id)

    assert not bench.ledger.accepted(batch.row_id, "job")
    assert not bench.ledger.accepted(batch.row_id, "job")
    assert not bench.ledger.accepted(999, "job")
    assert bench.ledger.open_jobs(worker.id) == []


def test_after_a_crash(bench: Bench) -> None:
    """One batch has its job id, of the other nobody knows whether the worker has it."""
    worker = bench.worker(max_pages=80)
    bench.store.create_run("Known", urls(2), OPTIONS)
    (known,) = bench.send()
    bench.store.create_run("Unknown", urls(3, "other.example"), OPTIONS)
    (unknown,) = bench.scheduler.round([worker], [worker.id]).batches

    assert Ledger(bench.database, ignore_result, bench.clock).recover() == 3

    assert bench.states() == ["sent"] * 2 + ["queued"] * 3
    (job,) = bench.ledger.open_jobs(worker.id)
    assert (job.row_id, job.job_id) == (known.row_id, f"job-{known.row_id}")
    assert job.pages == dict(enumerate(urls(2)))
    with bench.database.read() as session:
        assert session.get_one(WorkerJob, unknown.row_id).closed_at
    assert bench.ledger.recover() == 0


def test_waits_end_earlier_after_the_clock_was_set_back(bench: Bench) -> None:
    bench.worker()
    bench.store.create_run("Run", urls(1), OPTIONS)
    bench.answer(bad())  # again after 30 seconds
    bench.rest_for_five_seconds("example.org")
    bench.clock.advance(hours=-24)

    bench.ledger.recover(timedelta(hours=24))

    (task,) = tasks_of(bench.database)
    assert task.not_before == bench.clock() + timedelta(seconds=30)
    assert bench.pause() == 5


def test_a_removed_worker(bench: Bench) -> None:
    worker = bench.worker()
    bench.store.create_run("Run", urls(2), OPTIONS)
    (batch,) = bench.send()

    bench.workers.remove(worker.id)

    assert bench.ledger.take_over(batch.row_id, [(0, good())], complete=True).outcomes == []
    assert bench.ledger.give_back_orphans() == 2
    assert bench.states() == ["queued", "queued"]


# The scheduler


def test_a_batch_carries_the_options_of_its_run(bench: Bench) -> None:
    bench.worker()
    options = OPTIONS.model_copy(update={"mode": "browser", "languages": ("de",)})
    run_id = bench.store.create_run("Run", urls(2), options, contract=True)

    (batch,) = bench.send()

    assert (batch.run_id, batch.urls) == (run_id, tuple(urls(2)))
    assert batch.options == options.model_copy(update={"contract": True})


def test_the_stricter_of_two_runs_counts(bench: Bench) -> None:
    bench.worker(max_pages=80)
    bench.store.create_run("Fast", urls(50), OPTIONS, pages_per_minute=600, pages_at_once=80)
    slow = bench.store.create_run("Slow", urls(2, start=90), OPTIONS, pages_per_minute=18)

    assert sum(len(batch.urls) for batch in bench.send()) == 3
    bench.store.cancel(slow)
    bench.clock.advance(seconds=2)
    assert sum(len(batch.urls) for batch in bench.send()) == 20


def test_the_rates_survive_a_restart(bench: Bench) -> None:
    bench.worker(max_pages=80)
    bench.store.create_run("Run", urls(50), OPTIONS, pages_at_once=50)
    assert len(bench.send()[0].urls) == 10

    bench.scheduler = Scheduler(bench.database, bench.clock)
    bench.scheduler.restore(bench.workers.list_workers())
    assert bench.send() == []
    bench.clock.advance(seconds=2)
    assert len(bench.send()[0].urls) == 2


def test_after_a_restart_the_stricter_of_two_runs_counts(bench: Bench) -> None:
    bench.worker(max_pages=80)
    bench.store.create_run("Fast", urls(50), OPTIONS, pages_per_minute=600, pages_at_once=80)
    bench.store.create_run("Slow", urls(9, start=90), OPTIONS, pages_per_minute=6, pages_at_once=80)
    assert sum(len(batch.urls) for batch in bench.send()) == 1  # of the fast run
    bench.clock.advance(seconds=5)

    bench.scheduler = Scheduler(bench.database, bench.clock)
    bench.scheduler.restore(bench.workers.list_workers())

    assert bench.send() == []
    bench.clock.advance(seconds=5)
    assert sum(len(batch.urls) for batch in bench.send()) == 1


def test_the_pages_in_work_count(bench: Bench) -> None:
    bench.worker(max_pages=80)
    bench.store.create_run("Run", urls(50), OPTIONS, pages_per_minute=600)
    (batch,) = bench.send()
    assert len(batch.urls) == 8

    bench.clock.advance(seconds=60)
    assert bench.send() == []
    bench.ledger.take_over(batch.row_id, [(n, good()) for n in range(3)], complete=False)
    assert len(bench.send()[0].urls) == 3


def test_every_website_has_its_turn(bench: Bench) -> None:
    """Far more websites than one round looks at, and the first ones are paused."""
    worker = bench.worker(max_pages=80)
    hosts = [f"h{n:03}.example" for n in range(450)]
    bench.store.create_run("Run", [f"https://{host}/" for host in hosts], OPTIONS)
    with bench.database.write() as session:
        until = bench.clock() + timedelta(hours=9)
        session.add_all(SitePause(host=host, until=until, step=1) for host in hosts[:250])

    seen: set[str] = set()
    for _ in range(20):
        found = bench.scheduler.round([worker], [worker.id])
        assert found.next_at is not None
        for batch in found.batches:
            seen |= set(batch.urls)
            bench.ledger.take_over(
                batch.row_id, [(n, good()) for n in range(len(batch.urls))], complete=True
            )
        bench.clock.advance(seconds=2)

    assert seen == {f"https://{host}/" for host in hosts[250:]}


def test_when_to_look_again(bench: Bench) -> None:
    worker = bench.worker()

    def next_in() -> float | None:
        found = bench.scheduler.round([worker], [worker.id])
        assert found.batches == []
        return None if found.next_at is None else (found.next_at - bench.clock()).total_seconds()

    assert next_in() is None  # nothing waits
    run_id = bench.store.create_run("Run", urls(1), OPTIONS)
    bench.answer(bad("timeout"))
    bench.clock.advance(seconds=10)
    assert next_in() == 20  # the next attempt
    for _ in range(2):
        bench.store.create_run("Slow", urls(1, "slow.example"), OPTIONS, pages_per_minute=2)
    bench.answer(good())
    assert next_in() == 20
    bench.store.cancel(run_id)
    assert next_in() == pytest.approx(30)  # the bucket of the other website
    bench.store.create_run("Paused", urls(1, "c.example"), OPTIONS)
    bench.rest_for_five_seconds("c.example")
    assert next_in() == 5


def test_when_a_group_with_tokens_is_full(bench: Bench) -> None:
    """One group may not send more now, the other one has to wait for its bucket."""
    one = bench.worker("One", max_pages=80, ip_group="one")
    two = bench.worker("Two", max_pages=80, ip_group="two")
    bench.store.create_run("Run", urls(60), OPTIONS, pages_per_minute=6, pages_at_once=2)
    for worker in (one, one):
        assert bench.scheduler.round([one], [worker.id]).batches
        bench.clock.advance(seconds=10)
    (batch,) = bench.scheduler.round([one, two], [two.id]).batches

    found = bench.scheduler.round([one, two], [one.id, two.id])

    assert found.batches == []
    assert found.next_at == bench.clock() + timedelta(seconds=10)
    bench.clock.advance(seconds=10)
    (batch,) = bench.scheduler.round([one, two], [one.id, two.id]).batches
    assert batch.worker_id == two.id


def test_a_worker_without_a_free_slot_does_not_count_for_the_next_look(bench: Bench) -> None:
    one = bench.worker("One", max_pages=1, ip_group="one")
    two = bench.worker("Two", max_pages=80, ip_group="two")
    bench.store.create_run("Other", urls(1, "other.example"), OPTIONS)
    assert bench.scheduler.round([one], [one.id]).batches
    bench.store.create_run("Run", urls(60), OPTIONS, pages_per_minute=6)
    assert bench.scheduler.round([one, two], [one.id, two.id]).batches

    found = bench.scheduler.round([one, two], [one.id, two.id])

    assert found.next_at == bench.clock() + timedelta(seconds=10)


def test_runs_that_cannot_go_on_do_not_make_the_others_slower(bench: Bench) -> None:
    bench.worker(max_pages=80)
    for number in range(40):
        bench.store.create_run("Paused", urls(1, "paused.example", number), OPTIONS)
    bench.store.create_run("Run", urls(70), OPTIONS, pages_per_minute=6000, pages_at_once=100)
    with bench.database.write() as session:
        until = bench.clock() + timedelta(hours=9)
        session.add(SitePause(host="paused.example", until=until, step=1))

    assert sum(len(batch.urls) for batch in bench.send()) == 70


def test_what_is_over_is_removed(bench: Bench) -> None:
    worker = bench.worker(max_pages=80)
    bench.store.create_run("Back", urls(2), OPTIONS)
    (back,) = bench.send()
    bench.ledger.give_back([back.row_id])
    (done,) = bench.send()
    bench.ledger.take_over(done.row_id, [(0, good()), (1, good())], complete=True)
    bench.store.create_run("Open", urls(2, "other.example"), OPTIONS)
    (at_work,) = bench.send()
    now = bench.clock()
    with bench.database.write() as session:
        for host, hours in (("old.example", 25), ("recent.example", 23), ("ahead.example", -1)):
            session.add(SitePause(host=host, until=now - timedelta(hours=hours), step=3))

    assert bench.ledger.tidy() == (1, 1)

    with bench.database.read() as session:
        assert {row.id for row in session.query(WorkerJob)} == {done.row_id, at_work.row_id}
        assert {one.host for one in session.query(SitePause)} == {"recent.example", "ahead.example"}
    assert len(bench.ledger.open_jobs(worker.id)) == 1


def test_nothing_is_read_while_no_worker_has_room(bench: Bench) -> None:
    worker = bench.worker(max_pages=1)
    bench.store.create_run("Run", urls(9), OPTIONS)
    bench.send()

    found = bench.scheduler.round([worker], [worker.id])

    assert (found.batches, found.next_at) == ([], None)


def test_unreadable_options_stop_only_their_run(bench: Bench) -> None:
    bench.worker()
    broken = bench.store.create_run("Broken", urls(1), OPTIONS)
    with bench.database.write() as session:
        session.connection().exec_driver_sql('UPDATE runs SET options = \'{"mode": "new"}\'')
    fine = bench.store.create_run("Fine", urls(1, "other.example"), OPTIONS)

    (batch,) = bench.send()

    assert batch.run_id == fine
    assert bench.store.runs(run_id=broken)[0].state == "paused"

"""The dispatcher when a job cannot be read, a worker allows little, or its slots are taken."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from fakes.worker import Answer, FakeWorker, _RefusedError
from harvester.db import Database
from harvester.queue.scheduler import Scheduler
from harvester.secrets import SecretBox
from harvester.workers.service import CheckResult
from queue_tools import OPTIONS, Harness, tasks_of, urls
from speed import WHOLE


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def poison(fake: FakeWorker, pages: Collection[str], status: int | None) -> None:
    """A job with one of the pages cannot be read: ``status``, or None for an answer that is
    none."""
    view = fake._view

    def broken(job: Any, request: Any) -> dict[str, Any]:
        if any(page.url in pages for page in job.pages):
            if status is None:
                return {"status": "success", "data": {"id": "?"}, "error": None}
            raise _RefusedError(status, "internal_error", "No.")
        return view(job, request)

    fake._view = broken  # type: ignore[method-assign]


def refusals(fake: FakeWorker) -> list[_RefusedError]:
    """Every 429 of the worker from now on."""
    seen: list[_RefusedError] = []
    route = fake._route

    def watched(request: Any, raw: bytes) -> tuple[int, dict[str, Any]]:
        try:
            return route(request, raw)
        except _RefusedError as refusal:
            if refusal.status == 429:
                seen.append(refusal)
            raise

    fake._route = watched  # type: ignore[method-assign]
    return seen


def busiest_minute(fake: FakeWorker) -> int:
    times = [call.at for call in fake.calls]
    return max(sum(at <= one < at + 60 for one in times) for at in times)


# A job that cannot be read


@pytest.mark.parametrize("status", [500, 502, None])
def test_a_poison_page_ends_alone(
    database: Database, secrets: SecretBox, status: int | None
) -> None:
    harness = Harness(database, secrets, simulated=True)
    bad = urls(6)[2]

    async def test() -> None:
        with harness.fake() as one, harness.fake() as two:
            for fake, name in ((one, "One"), (two, "Two")):
                harness.register(fake, name, ip_group="same")
                poison(fake, [bad], status)
            run_id = harness.store.create_run("Run", urls(6), OPTIONS)
            other = harness.store.create_run("Other", urls(40, "other.example"), OPTIONS)
            states: set[str] = set()

            def over() -> bool:
                states.update((harness.state("One"), harness.state("Two")))
                return harness.finished(run_id, other)

            async with harness.running():
                await harness.until(lambda: harness.state("One") == harness.state("Two") == "ready")
                await harness.until(over)
                await harness.until(lambda: not one.job_ids and not two.job_ids)
            assert states == {"ready"}  # it is not the workers' fault
            assert harness.counts(run_id) == {"done": 5, "failed": 1}
            assert harness.counts(other) == {"done": 40}
            visits = Counter(visit.url for visit in one.visits + two.visits)
            assert visits.pop(bad) == 3
            assert max(visits.values()) == 2  # those that were with it in the first batch
            assert sum(visits.values()) == 40 + 10

    run(test)


def test_batches_that_are_taken_do_not_hide_a_job_that_cannot_be_read(
    database: Database, secrets: SecretBox
) -> None:
    harness = Harness(database, secrets, simulated=True)
    bad = "https://bad.example/"

    async def test() -> None:
        with harness.fake(latency=4) as fake:
            harness.register(fake)
            poison(fake, [bad], 500)
            harness.store.create_run("Many", urls(300), OPTIONS)
            run_id = harness.store.create_run("Bad", [bad], OPTIONS)
            async with harness.running():
                await harness.until(lambda: len(fake.page_times("bad.example")) == 2)
            first, second = fake.page_times("bad.example")
            assert 90 <= second - first < 130  # a minute, and the wait before the next attempt
            assert harness.counts(run_id) == {"sent": 1}

    run(test)


def test_a_worker_whose_jobs_are_all_unreadable(database: Database, secrets: SecretBox) -> None:
    # The clock of the test is simulated: on a fast one the time that the computer needs for a
    # request counts 240 times, and one that is busy broke the bounds below.
    harness = Harness(database, secrets, simulated=True)
    pages = [url for n in range(6) for url in urls(2, f"h{n}.example")]

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            view = fake._view
            poison(fake, pages, 500)
            runs = [harness.store.create_run("Run", pages[n : n + 2], OPTIONS) for n in range(12)]

            def problem() -> tuple[str, str | None]:
                (one,) = harness.workers.list_workers()
                return one.state, one.last_error

            async with harness.running():
                await harness.simulate_until(lambda: harness.state() == "ready", 10)
                distrusted = ("faulty", "unreadable_jobs")
                await harness.simulate_until(lambda: problem() == distrusted, 300)
                await harness.simulate_until(lambda: not fake.job_ids, 100)
                before, ended = len(fake.batches), harness.time.timestamp()
                assert before >= 5
                times = []
                for trial in (1, 2):
                    await harness.simulate_until(
                        lambda n=before + trial: len(fake.batches) == n,  # type: ignore[misc]
                        400,
                    )
                    times.append(harness.time.timestamp())
                    assert len(fake.batches[-1]["urls"]) == 1
                    assert problem() == distrusted  # though /v1/info is good
                assert 290 < times[0] - ended <= 301
                assert 360 <= times[1] - times[0] < 375  # a minute until it is given up
                fake._view = view  # type: ignore[method-assign]
                await harness.simulate_until(lambda: harness.state() == "ready", 400)
                await harness.simulate_until(lambda: harness.finished(*runs), 400)

    run(test)


def test_a_worker_with_unreadable_jobs_is_tried_with_one_page_after_a_start(
    database: Database, secrets: SecretBox
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            harness.workers.record_check(worker_id, CheckResult(error="unreadable_jobs"))
            run_id = harness.store.create_run("Run", urls(5), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
                assert harness.state() == "ready"
            assert len(fake.batches[0]["urls"]) == 1

    run(test)


@pytest.mark.parametrize("ending", ["gone", "without results"])
def test_a_trial_that_is_lost_is_not_repeated_at_once(
    database: Database, secrets: SecretBox, ending: str
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            harness.workers.record_check(worker_id, CheckResult(error="unreadable_jobs"))
            view = fake._view

            def lost(job: Any, request: Any) -> dict[str, Any]:
                if ending == "gone":
                    raise _RefusedError(404, "not_found", "No.")
                answer = view(job, request)
                for item in answer["data"]["items"]:
                    item["result"] = None
                return answer

            fake._view = lost  # type: ignore[method-assign]
            harness.store.create_run("Run", urls(5), OPTIONS)
            async with harness.running():
                await harness.until(lambda: len(fake.batches) == 1)
                began = harness.time.timestamp()
                await harness.until(lambda: len(fake.batches) == 2)
                assert harness.time.timestamp() - began > 290

    run(test)


# A worker that allows few requests


@pytest.mark.parametrize("rate_limit", [10, 5])
def test_eight_runs_and_few_requests(
    database: Database, secrets: SecretBox, rate_limit: int
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake(rate_limit_per_minute=rate_limit) as fake:
            refused = refusals(fake)
            harness.register(fake)
            runs = [
                harness.store.create_run(f"Run {n}", urls(2, f"h{n}.example"), OPTIONS)
                for n in range(8)
            ]
            async with harness.running():
                await harness.until(lambda: harness.finished(*runs))
            assert not refused
            assert busiest_minute(fake) <= int(0.7 * rate_limit)
            assert len(fake.visits) == 16

    run(test)


@pytest.mark.parametrize("rate_limit", [1, 2])
def test_one_request_a_minute_is_enough(
    database: Database, secrets: SecretBox, rate_limit: int
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake(rate_limit_per_minute=rate_limit, latency=30) as fake:
            harness.register(fake)
            runs = [
                harness.store.create_run(f"Run {n}", urls(3, f"h{n}.example"), OPTIONS)
                for n in range(2)
            ]
            async with harness.running():
                await harness.until(lambda: harness.finished(*runs))
            assert len(fake.visits) == 6

    run(test)


# Slots


def test_slots_are_free_only_when_the_worker_has_dropped_the_jobs(
    database: Database, secrets: SecretBox
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as fake:
            refused = refusals(fake)
            harness.register(fake, max_pages=80)
            fake.hold()

            def create(start: int) -> list[int]:
                return [
                    harness.store.create_run("Run", urls(1, f"h{n}.example"), OPTIONS)
                    for n in range(start, start + 4)
                ]

            first = create(0)
            async with harness.running():
                await harness.until(lambda: len(fake.job_ids) == 4)
                second = create(4)
                for run_id in first:
                    harness.store.cancel(run_id)
                harness.dispatcher.wake()
                await harness.until(lambda: len(fake.batches) == 8)
                fake.release()
                await harness.until(lambda: harness.finished(*second))
            assert not refused

    run(test)


def test_a_limited_worker_is_not_ready_before_its_time(
    database: Database, secrets: SecretBox
) -> None:
    """One batch is refused with a wait while another one is on its way and accepted."""
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake, max_pages=80)
            accept = fake._accept

            def second_refused(raw: bytes) -> dict[str, Any]:
                if b"limited.example" in raw:
                    raise _RefusedError(429, "rate_limited", "Wait.", retry_after=60)
                return accept(raw)

            fake._accept = second_refused  # type: ignore[method-assign]
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                (loop,) = harness.dispatcher._loops.values()
                submit, record = loop._submit, loop._record
                states: list[tuple[str, float]] = []
                refused = asyncio.Event()

                async def in_order(batch: Any) -> None:
                    if "limited.example" not in batch.urls[0]:
                        client = loop._client
                        assert client is not None
                        await refused.wait()
                    await submit(batch)
                    if "limited.example" in batch.urls[0]:
                        refused.set()

                async def noted(result: Any) -> None:
                    await record(result)
                    states.append((loop._state, harness.time.timestamp()))

                loop._submit = in_order  # type: ignore[method-assign]
                loop._record = noted  # type: ignore[method-assign]
                harness.store.create_run("Limited", ["https://limited.example/"], OPTIONS)
                run_id = harness.store.create_run("Run", urls(1), OPTIONS)
                harness.dispatcher.wake()

                def times(state: str) -> list[float]:
                    return [at for one, at in states if one == state]

                await harness.until(lambda: times("limited"))
                await harness.until(lambda: len(fake.batches) == 1)
                # Ready for a moment only: the page that it refuses is sent at once.
                await harness.until(lambda: times("ready"))
                assert times("ready")[0] - times("limited")[0] >= 60
                await harness.until(lambda: harness.finished(run_id))

    run(test)


# A job without progress


def test_the_time_on_hold_does_not_count_for_a_job(database: Database, secrets: SecretBox) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.answers["GET", "/v1/jobs/{id}"] = Answer(429, headers={"Retry-After": "1200"})
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.state() == "limited")
                fake.answers.clear()
                await harness.until(lambda: harness.finished(run_id))
            assert len(fake.visits) == 3
            assert {task.attempts for task in tasks_of(database)} == {1}

    run(test)


# The database


def test_a_round_is_repeated_after_an_error_of_the_database(
    database: Database,
    secrets: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        errors: list[Exception] = []
        plan = Scheduler.round

        def failing(self: Scheduler, *given: Any, **named: Any) -> Any:
            if errors:
                raise errors.pop()
            return plan(self, *given, **named)

        monkeypatch.setattr(Scheduler, "round", failing)
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                locked = OperationalError("SELECT 1", {}, Exception("database is locked"))
                errors.append(locked)
                run_id = harness.store.create_run("Run", urls(3), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
                assert "dispatcher_crashed" not in capsys.readouterr().out

                errors += [locked, locked]  # twice in a row is more than a moment
                run_id = harness.store.create_run("Next", urls(3, "other.example"), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
                assert capsys.readouterr().out.count("dispatcher_crashed") == 1

    run(test)


# A page that needs a browser


def test_a_page_for_a_browser_waits_for_one(database: Database, secrets: SecretBox) -> None:
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake() as plain, harness.fake() as able:
            plain.features["browser"] = False
            harness.register(plain, "Plain")
            options = OPTIONS.model_copy(update={"mode": "browser"})
            run_id = harness.store.create_run("Run", urls(3), options)
            async with harness.running():
                await harness.until(lambda: harness.state("Plain") == "ready")
                await harness.passes(10)
                assert harness.store.runs(run_id=run_id)[0].waits == "no_browser_worker"
                harness.register(able, "Able")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
            assert (len(plain.batches), len(able.visits)) == (0, 3)

    run(test)

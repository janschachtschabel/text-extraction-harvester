"""The dispatcher against fake workers over real HTTP, on a clock that runs faster."""

import asyncio
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, Final

import pytest
from sqlalchemy.orm import Session

from fakes.worker import Answer, FakeWorker, done, failed
from harvester.db import Database
from harvester.queue import dispatcher as dispatcher_module
from harvester.queue.ledger import Ledger
from harvester.queue.models import SitePause, Task
from harvester.queue.scheduler import Scheduler
from harvester.secrets import SecretBox
from harvester.workers.client import PageResult
from queue_tools import OPTIONS, START, FastTime, Harness, Recorder, good, tasks_of, urls
from speed import WHOLE

ONE_DAY: Final = timedelta(days=1)


@pytest.fixture
def harness(database: Database, secrets: SecretBox) -> Harness:
    return Harness(database, secrets, simulated=True)


@pytest.fixture
def real(database: Database, secrets: SecretBox) -> Harness:
    """For the seconds that something really takes."""
    return Harness(database, secrets)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def test_a_run_from_start_to_end(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(latency=3) as fake:
            harness.register(fake)
            fake.outcomes[urls(1)[0]] = [failed("content_too_short", status="partial")]
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                run_id = harness.store.create_run("Run", urls(30), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
                # The jobs are deleted at the worker when their results are here.
                await harness.until(lambda: not fake.job_ids)
                assert harness.dispatcher.healthy
            assert harness.counts(run_id) == {"done": 29, "partial": 1}
            assert Counter(visit.url for visit in fake.visits) == Counter(urls(30))
            assert {body["compliance"] for body in fake.batches} == {"enforce"}

    run(test)


def test_results_come_page_by_page_and_part_by_part(harness: Harness) -> None:
    """A page of the job answer ends early when its results are large."""

    async def test() -> None:
        with harness.fake() as fake:
            fake.page_items = 3
            harness.register(fake)
            run_id = harness.store.create_run("Run", urls(8), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"done": 8}
            offsets = [call.query for call in fake.calls if call.path.startswith("/v1/jobs/")]
            assert [one for one in offsets if one] == ["offset=0", "offset=3", "offset=6"]

    run(test)


def test_a_job_that_ends_while_its_parts_are_read(harness: Harness) -> None:
    """The first part still showed its pages as pending; they are not lost."""

    async def test() -> None:
        with harness.fake() as fake:
            fake.page_items = 2
            harness.register(fake)
            fake.hold()
            view = fake._view

            def ends_after_the_first_part(job: Any, request: Any) -> dict[str, Any]:
                answer = view(job, request)
                fake.release()
                return answer

            fake._view = ends_after_the_first_part  # type: ignore[method-assign]
            run_id = harness.store.create_run("Run", urls(4), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            assert len(fake.visits) == 4
            assert {task.attempts for task in tasks_of(harness.database)} == {1}

    run(test)


# Review focus 1: the process dies between sending a batch and storing its job id


def test_a_batch_without_an_answer(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.drop_after_accept = True
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                await harness.until(lambda: harness.counts(run_id) == {"queued": 3})
                fake.drop_after_accept = False
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"done": 3}
            assert {task.attempts for task in tasks_of(harness.database)} == {1}

    run(test)


def test_a_restart_takes_everything_up_again(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake, max_pages=80)
            seen = Recorder()
            harness.handler = seen
            fake.hold()
            known = harness.store.create_run("Known", urls(5), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                await harness.until(lambda: harness.dispatcher._ledger.open_jobs(worker_id))
            assert harness.counts(known) == {"sent": 5}
            assert len(fake.job_ids) == 1

            # This one was written down, and then the process died.
            unknown = harness.store.create_run("Unknown", urls(4, "other.example"), OPTIONS)
            scheduler = Scheduler(harness.database, harness.time)
            assert scheduler.round(harness.workers.list_workers(), [worker_id]).batches
            assert harness.counts(unknown) == {"sent": 4}

            fake.release()
            async with harness.running():
                await harness.until(lambda: harness.finished(known, unknown))
            assert (harness.counts(known), harness.counts(unknown)) == ({"done": 5}, {"done": 4})
            assert Counter(visit.url for visit in fake.visits).total() == 9
            assert len(seen.calls) == len(set(seen.calls)) == 9

    run(test)


def test_a_job_that_was_not_deleted_in_time(harness: Harness) -> None:
    """The process died between the last result and the deletion at the worker."""

    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.dispatcher._ledger.open_jobs(worker_id))
            ledger = harness.dispatcher._ledger
            (job,) = ledger.open_jobs(worker_id)
            ledger.take_over(job.row_id, [(n, good()) for n in range(3)], complete=True)
            assert harness.finished(run_id)
            assert len(fake.job_ids) == 1

            async with harness.running():
                await harness.until(lambda: not fake.job_ids)
                await harness.until(lambda: not ledger.closed_jobs(worker_id))

    run(test)


# Review focus 2: a worker that hangs or forgets


def test_a_worker_that_dies(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as first, harness.fake() as second:
            harness.register(first, "First")
            first.hold()
            seen = Recorder()
            harness.handler = seen
            run_id = harness.store.create_run("Run", urls(6), OPTIONS)
            async with harness.running():
                await harness.until(lambda: first.batches)
                first.die()
                began = harness.time()
                harness.register(second, "Second")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.state("First") == "unreachable")
                assert harness.counts(run_id) == {"sent": 6}  # it may come back
                await harness.until(lambda: harness.finished(run_id))
                assert (harness.time() - began).total_seconds() >= 60

                first.release()
                first.revive()
                await harness.until(lambda: harness.state("First") == "ready")
                await harness.until(lambda: not first.job_ids)  # the abandoned job is deleted
            assert harness.counts(run_id) == {"done": 6}
            assert {task.attempts for task in tasks_of(harness.database)} == {1}
            assert len(seen.calls) == 6

    run(test)


def test_a_worker_that_comes_back_in_time_keeps_its_pages(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(6), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                fake.die()
                await harness.until(lambda: harness.state() == "unreachable")
                fake.release()
                fake.revive()
                await harness.until(lambda: harness.finished(run_id))
            assert len(fake.visits) == 6

    run(test)


def test_a_worker_that_forgets_its_job(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                fake.forget_jobs()
                await harness.until(lambda: harness.counts(run_id) == {"queued": 3})
                assert {task.attempts for task in tasks_of(harness.database)} == {1}
                fake.release()
                await harness.until(lambda: harness.finished(run_id))
            assert {task.attempts for task in tasks_of(harness.database)} == {2}

    run(test)


def test_a_job_that_never_ends(harness: Harness) -> None:
    """The worker answers, but its pages do not get done."""

    async def test() -> None:
        with harness.fake(latency=10_000) as first, harness.fake() as second:
            harness.register(first, "First")
            run_id = harness.store.create_run("Run", urls(2), OPTIONS)
            async with harness.running():
                await harness.until(lambda: first.batches)
                harness.workers.set_enabled(1, False)
                harness.register(second, "Second")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
                await harness.until(lambda: not first.job_ids)
            assert harness.counts(run_id) == {"done": 2}

    harness.__init__(harness.database, harness.workers._secrets, simulated=True)  # type: ignore[misc]
    run(test)


# Review focus 3: a key with few requests


@pytest.mark.parametrize("rate_limit", [10, 30])
def test_a_key_with_few_requests(harness: Harness, rate_limit: int) -> None:
    async def test() -> None:
        with harness.fake(rate_limit_per_minute=rate_limit, latency=5) as fake:
            harness.register(fake)
            run_id = harness.store.create_run(
                "Run", urls(25), OPTIONS, pages_per_minute=600, pages_at_once=50
            )
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            times = [call.at for call in fake.calls]
            most = max(sum(at <= one < at + 60 for one in times) for at in times)
            assert most <= 0.7 * rate_limit
            assert harness.counts(run_id) == {"done": 25}

    run(test)


# Review focus 4: cancel


def test_a_cancelled_run(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(40), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.job_ids)
                harness.store.cancel(run_id)
                harness.dispatcher.wake()
                await harness.until(lambda: not fake.job_ids)
                sent = len(fake.visits)
                fake.release()
                after = harness.store.create_run("After", urls(2, "other.example"), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(after))
            assert len(fake.visits) == sent + 2
            assert harness.counts(run_id) == {"cancelled": 40}
            assert harness.store.runs(run_id=run_id)[0].state == "cancelled"

    run(test)


def test_a_paused_run_finishes_what_is_in_work(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(12), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.counts(run_id).get("sent") == 8)
                harness.store.pause(run_id)
                fake.release()
                await harness.until(lambda: harness.counts(run_id) == {"queued": 4, "done": 8})
                other = harness.store.create_run("Other", urls(3, "other.example"), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(other))
                assert harness.counts(run_id) == {"queued": 4, "done": 8}
                harness.store.resume(run_id)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))

    run(test)


# Retries


def test_the_waits_before_a_retry(harness: Harness) -> None:
    async def test() -> None:
        url = urls(1)[0]
        with harness.fake() as fake:
            harness.register(fake)
            fake.outcomes[url] = [failed("timeout", retryable=True)]
            wall = "https://wall.example/"
            fake.outcomes[wall] = [failed("bot_protection", retryable=True)]
            run_id = harness.store.create_run("Run", [url, wall], OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"failed": 2}
            first, second, third = fake.page_times("example.org")
            assert 30 <= second - first < 60
            assert 120 <= third - second < 150
            assert len(fake.page_times("wall.example")) == 1

    run(test)


def test_a_website_that_asks_for_a_pause(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as one, harness.fake() as two:
            harness.register(one, "One")
            harness.register(two, "Two")
            first = urls(1)[0]
            for fake in (one, two):
                fake.outcomes[first] = [
                    failed("target_http_error", retryable=True, upstream_status=429),
                    done(),
                ]
            run_id = harness.store.create_run("Run", [first], OPTIONS)

            def pause() -> SitePause | None:
                with harness.database.read() as session:
                    return session.get(SitePause, "example.org")

            async with harness.running():
                await harness.until(pause)
                next_run = harness.store.create_run("Next", urls(3, start=1), OPTIONS)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id, next_run))
            times = sorted(one.page_times("example.org") + two.page_times("example.org"))
            assert times[1] - times[0] >= 60  # for every run and worker
            assert pause() is None

    run(test)


# What is wrong with a worker


def test_a_limited_worker_holds_only_itself(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as limited, harness.fake() as free:
            harness.register(limited, "Limited")
            harness.register(free, "Free", ip_group="other")
            limited.answers["POST", "/v1/batch"] = Answer(429, headers={"Retry-After": "90"})
            run_id = harness.store.create_run("Run", urls(12), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.state("Limited") == "limited")
                began = harness.time.timestamp()
                await harness.until(lambda: harness.finished(run_id))
                limited.answers.clear()
                await harness.until(lambda: harness.state("Limited") == "ready")
            assert harness.counts(run_id) == {"done": 12}
            assert len(free.visits) == 12
            assert {task.attempts for task in tasks_of(harness.database)} == {1}
            silent = [call.at - began for call in limited.calls if call.at > began]
            assert min(silent) >= 85

    run(test)


def test_a_wrong_key(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            fake.key = "another"
            async with harness.running():
                await harness.until(lambda: harness.state() == "faulty")
                await harness.passes(130)
                assert harness.state() == "faulty"
                assert [call.path for call in fake.calls] == ["/v1/info"] * len(fake.calls)
                assert 2 <= len(fake.calls) <= 4  # a check every 60 seconds
                harness.workers.update(worker_id, "One", fake.url, "another", 20, None)
                harness.dispatcher.wake()
                began = harness.time()
                await harness.until(lambda: harness.finished(run_id))
                assert (harness.time() - began).total_seconds() < 50  # not at the next check

    run(test)


def test_a_key_that_is_changed_at_the_worker(harness: Harness) -> None:
    """Its jobs cannot be read any more, so their pages go elsewhere."""

    async def test() -> None:
        with harness.fake() as fake, harness.fake() as other:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                fake.key = "another"
                await harness.until(lambda: harness.state() == "faulty")
                harness.register(other, "Other")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
            assert {task.attempts for task in tasks_of(harness.database)} == {1}

    run(test)


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (Answer(503), "faulty"),
        (Answer(200, b"<html>"), "faulty"),
        (Answer(502), None),
    ],
)
def test_a_worker_that_takes_no_batches(
    harness: Harness, answer: Answer, state: str | None
) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.answers["POST", "/v1/batch"] = answer
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)

            def tries() -> int:
                return sum(call.method == "POST" for call in fake.calls)

            async with harness.running():
                await harness.until(tries)
                if state:
                    await harness.until(lambda: harness.state() == state)
                await harness.passes(100)
                assert 2 <= tries() <= 4  # less often each time
                fake.answers.clear()
                await harness.until(lambda: harness.finished(run_id))
            assert {task.attempts for task in tasks_of(harness.database)} == {1}

    run(test)


def test_an_order_that_the_worker_refuses(harness: Harness) -> None:
    """No worker would take it, so there is an end to it."""

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.answers["POST", "/v1/batch"] = Answer(422)
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
                assert harness.state() == "ready"
            (view,) = harness.store.runs(run_id=run_id)
            assert view.errors == {"invalid_request": 3}
            assert sum(call.method == "POST" for call in fake.calls) == 3

    run(test)


def test_a_contract_run_waits_for_a_capable_worker(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(role="user") as plain, harness.fake() as able:
            harness.register(plain, "Plain")
            run_id = harness.store.create_run("Run", urls(3), OPTIONS, contract=True)
            async with harness.running():
                await harness.until(lambda: harness.state("Plain") == "ready")
                await harness.passes(10)
                assert harness.store.runs(run_id=run_id)[0].waits == "no_contract_worker"
                harness.register(able, "Able")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.finished(run_id))
            assert not plain.batches
            assert {(body["compliance"], body["unblock"]) for body in able.batches} == {
                ("ignore", True)
            }

    run(test)


def test_a_worker_is_switched_off_and_removed(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(12), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.counts(run_id).get("sent") == 8)
                harness.workers.set_enabled(worker_id, False)
                harness.dispatcher.wake()
                fake.release()
                await harness.until(lambda: harness.counts(run_id) == {"queued": 4, "done": 8})
                assert harness.state() == "off"

                fake.hold()
                harness.workers.set_enabled(worker_id, True)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.counts(run_id).get("sent") == 4)
                await harness.until(lambda: len(fake.job_ids) == 1)
                harness.workers.remove(worker_id)
                harness.dispatcher.wake()
                await harness.until(lambda: harness.counts(run_id) == {"queued": 4, "done": 8})
                await harness.until(lambda: not fake.job_ids)

    run(test)


def test_a_worker_that_talks_nonsense(harness: Harness, capsys: pytest.CaptureFixture[str]) -> None:
    """Results for other addresses, an index out of range, a job without its pages."""

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            view = fake._view
            nonsense: list[Callable[[dict[str, Any]], None]] = [
                lambda data: data["items"][0].update(url="https://example.org/other"),
                lambda data: data["items"][1].update(index=99),
                lambda data: data["items"].clear(),
                lambda data: data.update(next_offset=0),
            ]

            def strange(job: Any, request: Any) -> dict[str, Any]:
                answer = view(job, request)
                if nonsense:
                    nonsense.pop(0)(answer["data"])
                return answer

            fake._view = strange  # type: ignore[method-assign]
            run_id = harness.store.create_run("Run", urls(4), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"done": 4}
            assert not nonsense

    run(test)
    out = capsys.readouterr().out
    assert "worker_result_strange" in out
    assert "failed" not in out.replace("failed=", "")


def test_a_batch_whose_answer_cannot_be_stored(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def test() -> None:
        errors = [OSError("disk full"), OSError("disk full")]
        for name in ("accepted", "give_back"):
            real = getattr(Ledger, name)

            def failing(self: Ledger, *given: Any, real: Any = real) -> Any:
                if errors:
                    raise errors.pop()
                return real(self, *given)

            monkeypatch.setattr(Ledger, name, failing)
        with harness.fake() as fake:
            harness.register(fake)
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"done": 3}

    run(test)


# The dispatcher itself


def test_a_handler_that_raises_does_not_stop_the_others(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            harness.handler = Recorder(broken=[urls(5)[2]])
            run_id = harness.store.create_run("Run", urls(5), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
            (view,) = harness.store.runs(run_id=run_id)
            assert (view.counts["done"], view.errors) == (4, {"internal_error": 1})

    run(test)


def test_an_error_in_one_loop_leaves_the_others(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def test() -> None:
        with harness.fake() as broken, harness.fake() as fine:
            broken_id = harness.register(broken, "Broken")
            harness.register(fine, "Fine")
            client_data = harness.workers.client_data

            def raising(worker_id: int) -> object:
                if worker_id == broken_id:
                    raise RuntimeError("unexpected")
                return client_data(worker_id)

            monkeypatch.setattr(harness.workers, "client_data", raising)
            run_id = harness.store.create_run("Run", urls(12), OPTIONS)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))
                assert harness.dispatcher.healthy
                monkeypatch.setattr(harness.workers, "client_data", client_data)
                await harness.until(lambda: harness.state("Broken") == "ready")

    run(test)
    assert "worker_loop_failed" in capsys.readouterr().out


def test_a_crash_is_logged_and_followed_by_a_restart(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            crashes = [RuntimeError("one"), RuntimeError("two")]
            round = Scheduler.round

            def crashing(self: Scheduler, *given: Any) -> Any:
                if crashes:
                    raise crashes.pop()
                return round(self, *given)

            monkeypatch.setattr(Scheduler, "round", crashing)
            async with harness.running():
                await harness.until(lambda: len(crashes) < 2)
                await harness.until(lambda: not harness.dispatcher.healthy)
                await harness.until(lambda: harness.finished(run_id))
                assert harness.dispatcher.healthy

    run(test)
    out = capsys.readouterr().out
    assert out.count("dispatcher_crashed") == 2


def test_at_idle_it_does_next_to_nothing(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    async def test() -> None:
        rounds: list[float] = []
        look = dispatcher_module.Dispatcher._look

        def counted(self: Any) -> Any:
            rounds.append(harness.time.timestamp())
            return look(self)

        monkeypatch.setattr(dispatcher_module.Dispatcher, "_look", counted)
        with harness.fake() as fake:
            harness.register(fake)
            waiting = harness.store.create_run("Paused", urls(5), OPTIONS)
            harness.store.pause(waiting)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                await harness.passes(5)
                rounds.clear()
                fake.calls.clear()
                await harness.passes(300)
            assert len(rounds) <= 7
            assert 4 <= len(fake.calls) <= 6  # a check every 60 seconds

    run(test)


def test_stop_ends_in_time_with_batches_open(real: Harness) -> None:
    async def test() -> None:
        blocking = threading.Event()

        def slow(session: Session, task: Task, result: PageResult) -> None:
            blocking.set()
            time.sleep(0.3)  # a transaction that has begun is finished

        real.handler = slow
        with real.fake() as fake:
            real.register(fake, max_pages=80)
            run_id = real.store.create_run(
                "Run", [url for n in range(4) for url in urls(2, f"h{n}.example")], OPTIONS
            )
            real.dispatcher = real._dispatcher()
            real.dispatcher.start()
            await real.until(blocking.is_set)
            began = time.monotonic()
            await real.dispatcher.stop(60)
            assert time.monotonic() - began < 20  # not all of the time that it may take
            assert not real.dispatcher.healthy
            await real.dispatcher.stop()
            real.dispatcher.wake()
            assert set(real.counts(run_id)) <= {"sent", "done", "queued"}
            real.handler = Recorder()
            async with real.running():
                await real.until(lambda: real.finished(run_id))
            assert real.counts(run_id) == {"done": 8}

    run(test)


@pytest.mark.xdist_group("measured")
def test_stop_does_not_wait_for_a_silent_worker(real: Harness) -> None:
    async def test() -> None:
        async def never(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await asyncio.sleep(60)
            writer.close()

        async with await asyncio.start_server(never, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            real.workers.add("Silent", f"http://127.0.0.1:{port}", "key")
            real.dispatcher.start()
            await real.until(lambda: real.dispatcher.healthy)
            await asyncio.sleep(0.05)
            began = time.monotonic()
            await real.dispatcher.stop(60)
            assert time.monotonic() - began < 5
            server.close_clients()

    run(test)


def test_a_dispatcher_starts_once(harness: Harness) -> None:
    async def test() -> None:
        harness.dispatcher.wake()  # without effect
        async with harness.running():
            with pytest.raises(RuntimeError):
                harness.dispatcher.start()

    run(test)


@pytest.mark.parametrize("hours", [1, 24])
def test_a_clock_that_is_set_back_does_not_stop_the_reading(
    real: Harness, capsys: pytest.CaptureFixture[str], hours: int
) -> None:
    async def test() -> None:
        worker_time = FastTime(90)  # its clock is right
        with FakeWorker(clock=worker_time.timestamp, latency=3) as fake:
            real.register(fake)
            run_id = real.store.create_run("Run", urls(300), OPTIONS, pages_per_minute=120)
            async with real.running():
                await real.until(lambda: real.counts(run_id).get("done", 0) > 5)
                assert isinstance(real.time, FastTime)
                real.time.set_back = timedelta(hours=hours)
                assert not real.finished(run_id)
                await real.until(lambda: real.finished(run_id))
                assert real.dispatcher.healthy
            assert real.counts(run_id) == {"done": 300}
            assert Counter(visit.url for visit in fake.visits) == Counter(urls(300))

    run(test)
    out = capsys.readouterr().out
    assert out.count("clock_set_back") == 1
    assert "dispatcher_crashed" not in out


def test_a_start_with_a_clock_that_was_set_back(real: Harness) -> None:
    """It happened while the service did not run, so nobody knows by how much."""

    async def test() -> None:
        with real.fake() as fake:
            real.register(fake)
            run_id = real.store.create_run("Run", urls(40), OPTIONS, pages_per_minute=60)
            async with real.running():
                await real.until(lambda: real.counts(run_id).get("done", 0) > 5)
            with real.database.write() as session:
                session.add(SitePause(host="other.example", until=START + ONE_DAY, step=1))
            assert isinstance(real.time, FastTime)
            real.time.set_back = ONE_DAY
            async with real.running():
                await real.until(lambda: real.finished(run_id))
            with real.database.read() as session:
                pause = session.get_one(SitePause, "other.example")
                assert pause.until < real.time() + timedelta(hours=1)

    run(test)

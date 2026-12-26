"""Single calls of the rest of the application, beside batches and polls."""

import asyncio
import contextlib
import dataclasses
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from fakes.worker import Answer, FakeWorker
from harvester.db import Database
from harvester.queue.dispatcher import Dispatcher, Needs, NoWorkerError
from harvester.queue.limits import RequestBudget
from harvester.secrets import SecretBox
from harvester.workers.client import ExtractOptions, PageResult, SiteOptions, WorkerClient
from harvester.workers.errors import WorkerError
from harvester.workers.service import WorkerView
from queue_tools import OPTIONS, START, Harness, urls
from speed import WHOLE

PAGE = "https://example.org/page"


@pytest.fixture
def harness(database: Database, secrets: SecretBox) -> Harness:
    return Harness(database, secrets, simulated=True)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


async def extract(client: WorkerClient) -> PageResult:
    return await client.extract(PAGE, ExtractOptions())


def extract_times(fake: FakeWorker) -> list[float]:
    return [call.at for call in fake.calls if call.path == "/v1/extract"]


def busiest_minute(times: list[float]) -> int:
    return max(sum(at <= one < at + 60 for one in times) for at in times)


def test_a_new_worker_is_known_as_soon_as_it_is_ready(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also before the dispatcher has read again what is stored of the workers. Else a call could
    go to it without the wish to respect robots.txt."""
    look = Dispatcher._look

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            # What the dispatcher reads stays that of a worker that nobody has checked.
            old = harness.workers.list_workers()
            monkeypatch.setattr(
                Dispatcher, "_look", lambda self: dataclasses.replace(look(self), workers=old)
            )
            async with harness.running():
                loops = harness.dispatcher._loops
                seen: list[WorkerView] = []

                def picked() -> bool:
                    if not harness.dispatcher.healthy or not loops:
                        return False
                    with contextlib.suppress(NoWorkerError):
                        seen.append(harness.dispatcher.pick())
                    return bool(seen)

                await harness.until(picked)
            assert seen[0].version is not None
            assert seen[0].features.compliance_choice

    run(test)


def test_a_call_and_who_can_take_it(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as plain, harness.fake() as able:
            plain.features |= {"unblock": False, "browser": False, "search": False}
            async with harness.running():
                with pytest.raises(NoWorkerError) as caught:
                    await harness.dispatcher.call(extract)
                # The first round may not be over yet.
                await harness.until(lambda: harness.dispatcher.healthy)
                with pytest.raises(NoWorkerError) as caught:
                    await harness.dispatcher.call(extract)
                assert caught.value.reason == "no_worker"

                plain_id = harness.register(plain, "Plain")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.state("Plain") == "ready")
                await harness.until(lambda: harness.dispatcher._loops[plain_id].view.version)
                assert (await harness.dispatcher.call(extract)).status == "success"
                for needs, reason in (
                    (Needs(contract=True), "no_contract_worker"),
                    (Needs(browser=True), "no_browser_worker"),
                    (Needs(search=True), "no_search_worker"),
                ):
                    with pytest.raises(NoWorkerError) as caught:
                        await harness.dispatcher.call(extract, needs=needs)
                    assert caught.value.reason == reason

                able_id = harness.register(able, "Able")
                harness.dispatcher.wake()
                await harness.until(lambda: harness.state("Able") == "ready")
                await harness.until(lambda: harness.dispatcher._loops[able_id].view.version)
                everything = Needs(contract=True, browser=True, search=True)
                await harness.dispatcher.call(extract, needs=everything)
                await harness.dispatcher.call(extract, worker_id=plain_id)
                assert harness.dispatcher.pick(avoid=[plain_id]).id == able_id
                with pytest.raises(NoWorkerError) as caught:
                    await harness.dispatcher.call(extract, worker_id=99)
                assert caught.value.reason == "no_ready_worker"
            assert (len(plain.extracts), len(able.extracts)) == (2, 1)

    run(test)


def test_the_worker_with_the_most_free_requests(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as small, harness.fake() as large:
            small.rate_limit_per_minute, large.rate_limit_per_minute = 20, 60
            harness.register(small, "Small")
            harness.register(large, "Large")
            async with harness.running():
                await harness.until(lambda: harness.state("Small") == "ready")
                await harness.until(lambda: harness.state("Large") == "ready")
                await asyncio.gather(*(harness.dispatcher.call(extract) for _ in range(20)))
            assert len(large.extracts) == 20

    run(test)


def test_the_time_of_more_than_one_request() -> None:
    budget = RequestBudget()
    budget.per_minute = 5  # 3 of them
    assert budget.call_seconds() == 80
    for second in (0, 10, 20):
        budget.take(START.replace(second=second))
    now = START.replace(second=30)

    assert [(budget.free_at(now, count) - START).seconds for count in (1, 2, 3, 4)] == [
        60,
        70,
        80,
        80,
    ]


def test_calls_keep_to_the_budget(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(rate_limit_per_minute=20) as fake:
            worker_id = harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                calls = [harness.dispatcher.call(extract, worker_id=worker_id) for _ in range(40)]
                await asyncio.gather(*calls)
            assert busiest_minute([call.at for call in fake.calls]) <= 14  # 70 % of 20
            times = extract_times(fake)
            assert times[-1] - times[0] < 240  # nobody else wants the others

    run(test)


@pytest.mark.parametrize(("rate_limit", "pages"), [(2, 80), (6, 400), (20, 400)])
def test_calls_and_batches_do_not_starve_each_other(
    database: Database, secrets: SecretBox, rate_limit: int, pages: int
) -> None:
    """On a clock that only waiting moves, so a busy machine has no part in it. Still caught: a
    run that calls hold up, calls that a run holds up, and more requests than allowed."""
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake(rate_limit_per_minute=rate_limit) as fake:
            worker_id = harness.register(fake)
            run_id = harness.store.create_run(
                "Run", urls(pages), OPTIONS, pages_per_minute=6000, pages_at_once=200
            )
            async with harness.running():
                await harness.simulate_until(lambda: harness.state() == "ready", 60)

                async def call_without_end() -> None:
                    while True:
                        await harness.dispatcher.call(extract, worker_id=worker_id)

                callers = [asyncio.create_task(call_without_end()) for _ in range(5)]
                began = harness.time.timestamp()
                await harness.simulate_until(lambda: harness.finished(run_id), 1800)
                ended = harness.time.timestamp()
                for caller in callers:
                    caller.cancel()
                await asyncio.gather(*callers, return_exceptions=True)
            assert busiest_minute([call.at for call in fake.calls]) <= max(1, 0.7 * rate_limit)
            during = [at for at in extract_times(fake) if began <= at <= ended]
            budget = RequestBudget()
            budget.per_minute = rate_limit
            assert len(during) >= (ended - began) / budget.call_seconds() / 2

    run(test)


def test_a_pause_that_the_worker_asks_for(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                limited = Answer(429, headers={"Retry-After": "120"})
                fake.answers["POST", "/v1/extract"] = limited
                with pytest.raises(WorkerError) as caught:
                    await harness.dispatcher.call(extract)
                assert caught.value.kind == "limited"
                began = harness.time.timestamp()
                assert harness.state() == "limited"
                fake.answers.clear()

                with pytest.raises(NoWorkerError) as nobody:
                    await harness.dispatcher.call(extract)
                assert nobody.value.reason == "no_ready_worker"
                await harness.dispatcher.call(extract, worker_id=worker_id)  # waits for its end
                assert extract_times(fake)[-1] - began >= 119
                assert not [call for call in fake.calls if began < call.at < began + 119]

    run(test)


def test_a_check_on_its_way_does_not_end_a_pause(harness: Harness) -> None:
    """Else a job there counts as lost, and a search for pages begins once more."""

    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                check, is_asked, goes_on = harness.workers.check, asyncio.Event(), asyncio.Event()

                async def slow(*given: Any) -> Any:
                    result = await check(*given)
                    is_asked.set()
                    await goes_on.wait()
                    return result

                harness.workers.check = slow  # type: ignore[method-assign, assignment]
                loop = harness.dispatcher._loops[worker_id]
                loop._health.check_at = harness.time()
                harness.dispatcher.wake()
                loop._alarm.ring()
                await is_asked.wait()
                fake.answers["POST", "/v1/extract"] = Answer(429, headers={"Retry-After": "300"})
                with pytest.raises(WorkerError):
                    await harness.dispatcher.call(extract)
                fake.answers.clear()
                began = harness.time.timestamp()
                goes_on.set()
                await harness.passes(1)
                assert harness.state() == "limited"
                await harness.dispatcher.call(extract, worker_id=worker_id)
                assert extract_times(fake)[-1] - began >= 299
                assert harness.state() == "ready"

    run(test)


def test_a_call_that_fails_makes_the_worker_be_checked(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                fake.die()
                with pytest.raises(WorkerError) as caught:
                    await harness.dispatcher.call(extract)
                assert caught.value.kind == "unreachable"
                await harness.until(lambda: harness.state() == "unreachable")
                fake.revive()
                await harness.until(lambda: harness.state() == "ready")
                await harness.dispatcher.call(extract)

    run(test)


def test_a_worker_removed_while_a_call_waits(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(rate_limit_per_minute=2) as fake:
            worker_id = harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                loop = harness.dispatcher._loops[worker_id]
                loop._budget.take(harness.time())  # so that there is no free one for a minute
                named = asyncio.create_task(harness.dispatcher.call(extract, worker_id=worker_id))
                anyone = asyncio.create_task(harness.dispatcher.call(extract))
                await harness.until(lambda: loop._call_waits)
                harness.workers.remove(worker_id)
                harness.dispatcher.wake()
                errors = await asyncio.gather(named, anyone, return_exceptions=True)
            assert [getattr(one, "reason", one) for one in errors] == [
                "no_ready_worker",
                "no_worker",
            ]
            assert not fake.extracts

    run(test)


def test_a_worker_removed_during_a_call(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            worker_id = harness.register(fake)
            begun = asyncio.Event()

            async def endless(client: WorkerClient) -> None:
                begun.set()
                await asyncio.Event().wait()

            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                call = asyncio.create_task(harness.dispatcher.call(endless))
                await begun.wait()
                harness.workers.remove(worker_id)
                harness.dispatcher.wake()
                with pytest.raises(WorkerError) as caught:
                    await call
                assert caught.value.kind == "unreachable"

    run(test)


def test_a_cancelled_call_leaves_the_turn_to_the_next(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(rate_limit_per_minute=4) as fake:
            worker_id = harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                calls = [
                    asyncio.create_task(harness.dispatcher.call(extract, worker_id=worker_id))
                    for _ in range(4)
                ]
                await harness.until(lambda: fake.extracts)
                calls[1].cancel()
                calls[2].cancel()
                done = await asyncio.gather(*calls, return_exceptions=True)
                assert [isinstance(one, PageResult) for one in done] == [True, False, False, True]
            assert len(fake.extracts) == 2

    run(test)


def test_the_fifth_job_while_four_batches_run(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake, max_pages=80)
            fake.hold()
            for host in ("a.example", "b.example", "c.example", "d.example", "e.example"):
                harness.store.create_run("Run", urls(8, host), OPTIONS)
            async with harness.running():
                await harness.until(lambda: len(fake.job_ids) == 4)
                options = SiteOptions(depth=1, max_pages=10)
                await harness.dispatcher.call(lambda c: c.site_structure(PAGE, options))
                assert len(fake.job_ids) == 5
                await harness.passes(10)
                assert (len(fake.job_ids), harness.state()) == (5, "ready")

    run(test)

"""Screenshots stand behind the harvest of every website, also at a worker that allows few
requests; at one that allows any number see `test_1000_previews_while_a_run_goes_on`."""

from collections import Counter
from functools import partial

import pytest

from fakes.worker import Answer, done, failed
from harvester.previews import runner as module
from harvester.previews.service import RETRY_WAITS
from harvester.workers.client import ScreenshotResult, WorkerClient
from harvester.workers.errors import WorkerError
from previews.setting import SITE
from previews.test_runner import Previews, previews, run
from queue_tools import OPTIONS, urls

__all__ = ["previews"]

ALLOWED = 60  # requests a minute, the default of text-extraction


def add_shots(previews: Previews, count: int = 500) -> None:
    previews.setting.add(
        count, site="https://shots.example/", pages_per_minute=600, pages_at_once=20
    )


def harvest(previews: Previews, websites: int, *, contract: bool = False) -> int:
    pages = [url for n in range(websites) for url in urls(240 // websites, f"h{n}.example")]
    run_id = previews.store.create_run(
        "R", pages, OPTIONS, contract=contract, pages_per_minute=60, pages_at_once=8
    )
    previews.dispatcher.wake()
    return run_id


@pytest.mark.parametrize(
    ("websites", "before", "alone"),
    [(1, 60, 234.5), (5, 60, 43), (12, 60, 34.5), (12, 3, 34.5), (12, 200, 34.5)],
)
def test_a_harvest_of_other_websites(
    previews: Previews, websites: int, before: float, alone: float
) -> None:
    """It takes hardly longer than ``alone``, whenever it begins."""

    async def test() -> None:
        with previews.fake(rate_limit_per_minute=ALLOWED, latency=2) as fake:
            previews.register(fake)
            add_shots(previews)
            async with previews.running():
                await previews.passes(before)
                began = previews.time.timestamp()
                run_id = harvest(previews, websites)
                await previews.simulate_until(lambda: previews.finished(run_id), 2000)
                took = previews.time.timestamp() - began
                during = [one for one in fake.shots if one.at >= began]
                assert took <= alone * 1.15
                assert during  # they do not stand still either
                assert 2 * len(during) <= 0.1 * ALLOWED * took / 60 + 4

                await previews.passes(60)
                now = len(fake.shots)
                await previews.passes(120)
                assert len(fake.shots) >= now + 10  # they get more when the harvest is over

    run(test)


def test_how_long_the_harvest_takes_alone(previews: Previews) -> None:
    async def test() -> None:
        with previews.fake(rate_limit_per_minute=ALLOWED, latency=2) as fake:
            previews.register(fake)
            async with previews.running():
                for websites, alone in ((12, 34.5), (5, 43), (1, 234.5)):
                    await previews.passes(60)
                    began = previews.time.timestamp()
                    finished = partial(previews.finished, harvest(previews, websites))
                    await previews.simulate_until(finished, 2000)
                    assert previews.time.timestamp() - began == pytest.approx(alone, abs=2)

    run(test)


def test_a_harvest_that_this_worker_cannot_do(previews: Previews) -> None:
    async def test() -> None:
        with previews.fake(rate_limit_per_minute=ALLOWED) as fake:
            fake.features["unblock"] = False
            previews.register(fake)
            add_shots(previews)
            async with previews.running():
                await previews.passes(3)
                harvest(previews, 1, contract=True)
                await previews.passes(300)
                assert len(fake.shots) >= 25

    run(test)


def test_a_call_for_a_user_does_not_wait(previews: Previews) -> None:
    async def test() -> None:
        with previews.fake(rate_limit_per_minute=ALLOWED) as fake:
            previews.register(fake)
            add_shots(previews)
            async with previews.running():
                await previews.passes(100)
                for _ in range(8):
                    began = previews.time.timestamp()
                    await previews.dispatcher.call(lambda client: client.info())
                    assert previews.time.timestamp() - began <= 1
                    await previews.passes(2)

    run(test)


# A worker in trouble


@pytest.mark.parametrize("status", [401, 403, 502, 503])
def test_a_worker_that_takes_no_screenshots(previews: Previews, status: int) -> None:
    """Its check goes well, and the fault is not that of the pages."""

    async def test() -> None:
        with previews.fake() as fake:
            view = previews.register(fake)
            previews.setting.add(100, pages_per_minute=600, pages_at_once=20)
            answer = Answer(status, b"{}", {"content-type": "application/json"})
            fake.answers["POST", "/v1/screenshot"] = answer
            async with previews.running():
                await previews.passes(400)
                states = Counter((one.state, one.attempts) for one in previews.setting.rows())
                assert states == {("waiting", 0): 100}
                assert previews.runner.in_trouble([view])
                assert not previews.runner.in_trouble([view, 99])
                asked = sum(one.path == "/v1/screenshot" for one in fake.calls)
                assert asked <= 2 * 6  # it rests longer each time
                fake.answers.clear()
                await previews.all_done(400)
                assert not previews.runner.in_trouble([view])
            assert set(previews.setting.states()) == {"done"}

    run(test)


def break_at(
    monkeypatch: pytest.MonkeyPatch, urls: set[str], error: WorkerError, calls: list[str]
) -> None:
    screenshot = WorkerClient.screenshot

    async def breaks(
        self: WorkerClient, page: str, *, contract: bool = False, enforce: bool = False
    ) -> ScreenshotResult:
        if page in urls:
            calls.append(page)
            raise error
        return await screenshot(self, page, contract=contract, enforce=enforce)

    monkeypatch.setattr(WorkerClient, "screenshot", breaks)


@pytest.mark.parametrize("error", [("unreachable", None), ("overloaded", 500)])
def test_a_page_that_the_worker_cannot_stand(
    previews: Previews, monkeypatch: pytest.MonkeyPatch, error: tuple[str, int | None]
) -> None:
    """There is no answer in time, but the worker passes its next check: the page is to blame, and
    does not hold up the others."""
    calls: list[str] = []
    break_at(monkeypatch, {f"{SITE}0"}, WorkerError(error[0], status=error[1]), calls)  # type: ignore[arg-type]

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            previews.setting.add(30, pages_per_minute=600, pages_at_once=20)
            async with previews.running():
                await previews.all_done(1200)
            first, *others = previews.setting.rows()
            assert (first.state, first.attempts) == ("failed", 1 + len(RETRY_WAITS))
            assert len(calls) == first.attempts
            assert {(one.state, one.attempts) for one in others} == {("done", 0)}

    run(test)


@pytest.mark.parametrize("status", [502, 503, 504])
@pytest.mark.parametrize("bad", [range(6), range(57, 60), range(0, 60, 5)])
def test_pages_that_a_proxy_always_ends(
    previews: Previews, monkeypatch: pytest.MonkeyPatch, status: int, bad: range
) -> None:
    """The others get their pictures in time, and these fail after a few tries."""
    calls: list[str] = []
    broken = {f"{SITE}{number}" for number in bad}
    break_at(monkeypatch, broken, WorkerError("overloaded", status=status), calls)

    async def test() -> None:
        with previews.fake() as fake:
            view = previews.register(fake)
            previews.setting.add(60, pages_per_minute=600, pages_at_once=20)
            async with previews.running():
                await previews.simulate_until(
                    lambda: previews.setting.states().count("done") == 60 - len(bad), 1200
                )
                await previews.all_done(4 * 3600)
                assert not previews.runner.in_trouble([view])
            rows = previews.setting.rows()
            assert {one.state for number, one in enumerate(rows) if number in bad} == {"failed"}
            assert len(calls) <= 9 * len(bad)
            assert previews.runner._strikes == {}

    run(test)


def test_no_answer_from_a_worker_that_is_down(
    previews: Previews, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            previews.setting.add(1)
            break_at(monkeypatch, {f"{SITE}0"}, WorkerError("unreachable"), calls)
            fake.answers["GET", "/v1/info"] = Answer(503, b"{}")
            async with previews.running():
                fake.answers.clear()
                await previews.simulate_until(lambda: previews.state() == "ready", 200)
                fake.answers["GET", "/v1/info"] = Answer(503, b"{}")
                await previews.simulate_until(lambda: calls, 30)
                await previews.passes(300)
                (row,) = previews.setting.rows()
                assert (row.state, row.attempts) == ("waiting", 0)

    run(test)


def test_a_failure_of_a_page_is_no_trouble_of_the_worker(previews: Previews) -> None:
    async def test() -> None:
        with previews.fake() as fake:
            view = previews.register(fake)
            fake.shot_outcomes[f"{SITE}0"] = [failed("timeout", retryable=True), done()]
            previews.setting.add(5)
            async with previews.running():
                await previews.simulate_until(lambda: len(fake.shots) >= 5, module._FIRST_REST)
                assert not previews.runner.in_trouble([view])

    run(test)

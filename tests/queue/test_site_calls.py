"""Single calls that visit a website: they keep to its rate, and harvest pages go first."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest

from fakes.worker import done, failed
from harvester.db import Database
from harvester.queue.dispatcher import NoWorkerError, SiteBusyError, SiteVisit
from harvester.queue.ledger import note_site
from harvester.queue.limits import SiteLimit
from harvester.queue.models import SitePause
from harvester.secrets import SecretBox
from harvester.workers.client import ScreenshotResult, WorkerClient
from queue_tools import OPTIONS, Harness, urls
from speed import WHOLE

HOST = "example.org"
LIMIT = SiteLimit(pages_per_minute=30, pages_at_once=2)
PAGE = f"https://{HOST}/page"
VISIT = SiteVisit(HOST, LIMIT)


@pytest.fixture
def harness(database: Database, secrets: SecretBox) -> Harness:
    return Harness(database, secrets, simulated=True)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


async def shoot(client: WorkerClient) -> ScreenshotResult:
    return await client.screenshot(f"https://{HOST}/page")


def is_ready(harness: Harness) -> bool:
    """With a worker whose first check has reached the dispatcher."""
    loops = harness.dispatcher._loops.values()
    return harness.dispatcher.healthy and any(one.view.version for one in loops)


async def ready(harness: Harness) -> None:
    await harness.simulate_until(lambda: is_ready(harness), 30)


async def shoot_all(harness: Harness, count: int, visit: SiteVisit = VISIT) -> None:
    """One after the other, each as soon as the website allows it."""
    while count:
        try:
            await harness.dispatcher.call(shoot, site=visit)
            count -= 1
        except SiteBusyError as busy:
            await harness.passes((busy.until - harness.time()).total_seconds())


def most_in_a_minute(times: list[float]) -> int:
    return max(sum(at <= one < at + 60 for one in times) for at in times)


def test_visits_keep_to_the_rate_of_the_website(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await ready(harness)
                await shoot_all(harness, 60)
                assert most_in_a_minute(fake.page_times(HOST)) <= 30 + LIMIT.burst
                times = fake.page_times(HOST)
                assert times[-1] - times[0] <= 125  # and are not slower than they may be

                # Another website has its own rate.
                other = SiteVisit("example.net", LIMIT)
                await harness.dispatcher.call(shoot, site=other)

    run(test)


def test_visits_and_harvest_pages_share_the_rate(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await ready(harness)
                await shoot_all(harness, 5)
                run_id = harness.store.create_run(
                    "Run", urls(30, HOST), OPTIONS, pages_per_minute=30, pages_at_once=2
                )
                harness.dispatcher.wake()
                with pytest.raises(SiteBusyError):  # pages wait, and they go first
                    await harness.dispatcher.call(shoot, site=VISIT)
                assert len(fake.shots) == 5
                await harness.simulate_until(lambda: harness.finished(run_id), 200)
                await shoot_all(harness, 5)
            assert most_in_a_minute(fake.page_times(HOST)) <= 30 + LIMIT.burst

    run(test)


def test_the_stricter_limit_of_a_run_holds(harness: Harness) -> None:
    """Its pages are in work, so none waits; the rate is still that of the run."""

    async def test() -> None:
        with harness.fake(latency=600) as fake:
            harness.register(fake)
            async with harness.running():
                await ready(harness)
                harness.store.create_run(
                    "Run", urls(1, HOST), OPTIONS, pages_per_minute=2, pages_at_once=1
                )
                harness.dispatcher.wake()
                await harness.simulate_until(lambda: fake.batches, 30)
                await harness.passes(60)
                with pytest.raises(SiteBusyError):  # one page at once, and it is there
                    await harness.dispatcher.call(shoot, site=VISIT)
            assert fake.shots == []

    run(test)


def test_visits_at_once(database: Database, secrets: SecretBox) -> None:
    harness = Harness(database, secrets, scale=30)

    async def test() -> None:
        with harness.fake() as fake:
            fake.shot_seconds = 1.5  # really: long beside all that happens meanwhile
            harness.register(fake)
            async with harness.running():
                with pytest.raises(NoWorkerError):
                    await harness.dispatcher.call(shoot, site=VISIT)
                await harness.until(lambda: is_ready(harness))
                calls = [harness.dispatcher.call(shoot, site=VISIT) for _ in range(5)]
                results = await asyncio.gather(*calls, return_exceptions=True)
                assert sum(isinstance(one, SiteBusyError) for one in results) == 3

                # Pages of a run count them, too.
                call = asyncio.create_task(
                    harness.dispatcher.call(shoot, site=SiteVisit(HOST, SiteLimit(60, 1)))
                )
                await harness.until(lambda: fake._shots_now)
                run_id = harness.store.create_run(
                    "Run", urls(1, HOST), OPTIONS, pages_per_minute=60, pages_at_once=1
                )
                harness.dispatcher.wake()
                await harness.passes(3)
                assert fake.batches == []
                await call
                await harness.until(lambda: harness.finished(run_id))
            assert fake.most_shots == 2

    run(test)


def test_a_website_that_asked_for_a_pause(harness: Harness, database: Database) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.shot_outcomes[PAGE] = [
                failed("target_http_error", upstream_status=429, retry_after=90),
                done(),
            ]
            async with harness.running():
                await ready(harness)
                began = harness.time()
                result = await harness.dispatcher.call(shoot, site=VISIT)
                with database.write() as session:
                    note_site(session, HOST, began, result, harness.time(), url=PAGE)
                with pytest.raises(SiteBusyError) as caught:
                    await harness.dispatcher.call(shoot, site=VISIT)
                assert caught.value.until >= began + timedelta(seconds=90)
                assert len(fake.shots) == 1
                await harness.passes(91)
                result = await harness.dispatcher.call(shoot, site=VISIT)
                with database.write() as session:
                    note_site(session, HOST, harness.time(), result, harness.time(), url=PAGE)
                    assert session.get(SitePause, HOST) is None

    run(test)


def test_a_busy_website_costs_no_request(harness: Harness) -> None:
    async def test() -> None:
        with harness.fake(rate_limit_per_minute=20) as fake:
            harness.register(fake)
            async with harness.running():
                await ready(harness)
                slow = SiteVisit(HOST, SiteLimit(1, 1))
                await harness.dispatcher.call(shoot, site=slow)
                for _ in range(50):
                    with pytest.raises(SiteBusyError):
                        await harness.dispatcher.call(shoot, site=slow)
                assert harness.dispatcher.pick().id
                await harness.dispatcher.call(lambda client: client.info())

    run(test)

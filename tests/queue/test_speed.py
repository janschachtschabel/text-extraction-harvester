"""How fast one website is read, on the simulated clock."""

import asyncio

import pytest

from harvester.db import Database
from harvester.secrets import SecretBox
from queue_tools import OPTIONS, START, Harness, urls

PAGES = 150


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize(("latency", "rate_limit"), [(1, 60), (3, 60), (1, None)])
def test_a_website_is_read_with_the_speed_that_was_asked_for(
    database: Database, secrets: SecretBox, latency: float, rate_limit: int | None
) -> None:
    """The defaults of a source and of the service, which waits half a second between two
    requests to a website."""
    harness = Harness(database, secrets, simulated=True)

    async def test() -> None:
        with harness.fake(rate_limit_per_minute=rate_limit, latency=latency) as fake:
            fake.spacing = 0.5
            harness.register(fake)
            run_id = harness.store.create_run(
                "Run", urls(PAGES), OPTIONS, pages_per_minute=60, pages_at_once=8
            )
            async with harness.running():
                await harness.simulate_until(lambda: harness.finished(run_id), 1000)
                seconds = harness.time.timestamp() - START.timestamp()
            assert harness.counts(run_id) == {"done": PAGES}
            print(f"{60 * PAGES / seconds:.1f} pages per minute, {len(fake.batches)} batches")
            assert 60 * PAGES / seconds >= 55
            times = fake.page_times("example.org")
            assert times[0] - START.timestamp() < 1  # the first page goes out at once
            assert max(sum(at <= one < at + 60 for one in times) for at in times) <= 60 + 10
            if rate_limit is not None:
                calls = [call.at for call in fake.calls]
                assert max(sum(at <= one < at + 60 for one in calls) for at in calls) <= 42

    asyncio.run(test())

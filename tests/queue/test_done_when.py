"""The criterion of package 2: 500 pages of 5 websites over 3 workers, one of which dies."""

import asyncio
from collections import Counter

from harvester.db import Database
from harvester.queue.limits import SiteLimit
from harvester.secrets import SecretBox
from queue_tools import OPTIONS, START, Harness, Recorder, tasks_of, urls
from speed import WHOLE

HOSTS = [f"site{n}.example" for n in range(5)]
LIMIT = SiteLimit(pages_per_minute=48, pages_at_once=16)


def most_in_a_minute(times: list[float]) -> int:
    return max(sum(at <= one < at + 60 for one in times) for at in times)


def test_500_pages_while_a_worker_dies(database: Database, secrets: SecretBox) -> None:
    seen = Recorder()
    harness = Harness(database, secrets, handler=seen, simulated=True)
    pages = [url for host in HOSTS for url in urls(100, host)]

    async def test() -> None:
        with (
            harness.fake(latency=4) as north_1,
            harness.fake(latency=4) as north_2,
            harness.fake(latency=4) as south,
        ):
            harness.register(north_1, "North 1", max_pages=80, ip_group="north")
            harness.register(north_2, "North 2", max_pages=80, ip_group="north")
            harness.register(south, "South", max_pages=80, ip_group="south")
            run_id = harness.store.create_run(
                "Run",
                pages,
                OPTIONS,
                pages_per_minute=LIMIT.pages_per_minute,
                pages_at_once=LIMIT.pages_at_once,
            )
            async with harness.running():
                await harness.until(lambda: harness.counts(run_id).get("done", 0) >= 250)
                north_2.die()
                await harness.until(lambda: harness.finished(run_id))
            assert harness.counts(run_id) == {"done": 500}
            assert north_2.visits

            allowed = LIMIT.pages_per_minute + LIMIT.burst
            busiest = 0
            for host in HOSTS:
                times_north = sorted(north_1.page_times(host) + north_2.page_times(host))
                for times in (times_north, south.page_times(host)):
                    busiest = max(busiest, most_in_a_minute(times))
            print(f"busiest minute of a website and group: {busiest} pages, allowed {allowed:.0f}")
            assert busiest <= allowed
            north, all_pages = len(north_1.visits) + len(north_2.visits), len(pages)
            print(f"group north: {north} visits, group south: {len(south.visits)}")
            # The groups share the work, also after one of three workers is gone.
            assert north >= 0.3 * all_pages
            assert len(south.visits) >= 0.3 * all_pages

    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())
    assert Counter(url for url, _ in seen.calls) == Counter(pages)  # each page exactly once
    assert {task.attempts for task in tasks_of(database)} == {1}
    print(f"{(harness.time() - START).total_seconds():.0f} s on the clock of the test")

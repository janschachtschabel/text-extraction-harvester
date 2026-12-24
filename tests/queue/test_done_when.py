"""The criterion of package 2: 500 pages of 5 websites over 3 workers, one of which dies."""

import asyncio
from collections import Counter
from itertools import pairwise

from harvester.db import Database
from harvester.queue.limits import SiteLimit
from harvester.secrets import SecretBox
from queue_tools import OPTIONS, START, Harness, Recorder, tasks_of, urls

HOSTS = [f"site{n}.example" for n in range(5)]
LIMIT = SiteLimit(pages_per_minute=48, pages_at_once=16)
SCALE = 15


def most_in_a_minute(times: list[float]) -> int:
    return max(sum(at <= one < at + 60 for one in times) for at in times)


def test_500_pages_while_a_worker_dies(database: Database, secrets: SecretBox) -> None:
    seen = Recorder()
    harness = Harness(database, secrets, scale=SCALE, handler=seen)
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
                await harness.until(lambda: harness.counts(run_id).get("done", 0) >= 250, 30)
                north_2.die()
                await harness.until(lambda: harness.finished(run_id), 45)
            assert harness.counts(run_id) == {"done": 500}
            assert north_2.visits

            allowed = LIMIT.pages_per_minute + LIMIT.burst
            busiest = 0
            for host in HOSTS:
                north = sorted(north_1.page_times(host) + north_2.page_times(host))
                for times in (north, south.page_times(host)):
                    busiest = max(busiest, most_in_a_minute(times))
            print(f"busiest minute of a website and group: {busiest} pages, allowed {allowed:.0f}")
            assert busiest <= allowed
            gaps = [
                after - before for before, after in pairwise(sorted(south.page_times(HOSTS[0])))
            ]
            assert gaps  # both groups took part

    async def bounded() -> None:
        async with asyncio.timeout(60):
            await test()

    asyncio.run(bounded())
    assert Counter(url for url, _ in seen.calls) == Counter(pages)  # each page exactly once
    assert {task.attempts for task in tasks_of(database)} == {1}
    print(f"{(harness.time() - START).total_seconds():.0f} s on the clock of the test")

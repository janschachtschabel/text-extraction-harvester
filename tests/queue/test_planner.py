"""Every rule of the distribution as its own case."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from harvester.queue.limits import RateBook, SiteLimit
from harvester.queue.planner import (
    Assignment,
    Candidate,
    GroupUse,
    PlanInput,
    PlanRun,
    PlanSite,
    PlanWorker,
    plan,
)

NOW = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)
WIDE = SiteLimit(pages_per_minute=6000, pages_at_once=1000)


def worker(id: int = 1, **changes: Any) -> PlanWorker:
    values: dict[str, Any] = {"group": f"group-{id}", "free_pages": 20, "free_jobs": 4} | changes
    return PlanWorker(id=id, **values)


def run(id: int = 1, pages: int = 5, hosts: tuple[str, ...] = ("a",), **changes: Any) -> PlanRun:
    pages_of = tuple(Candidate(id * 100_000 + n, hosts[n % len(hosts)]) for n in range(pages))
    return PlanRun(id=id, candidates=pages_of, **changes)


def planned(
    workers: list[PlanWorker], runs: list[PlanRun], sites: dict[str, PlanSite] | None = None
) -> list[Assignment]:
    hosts = {page.host for one in runs for page in one.candidates}
    return plan(
        PlanInput(
            now=NOW,
            workers=tuple(workers),
            runs=tuple(runs),
            sites={host: PlanSite(WIDE) for host in hosts} | (sites or {}),
        )
    )


def pages(assignments: list[Assignment], **where: int) -> list[int]:
    return [
        task_id
        for one in assignments
        if all(getattr(one, name) == value for name, value in where.items())
        for task_id in one.task_ids
    ]


def hosts_of(assignments: list[Assignment], *runs: PlanRun) -> Counter[str]:
    host = {page.id: page.host for one in runs for page in one.candidates}
    return Counter(host[task_id] for task_id in pages(assignments))


def test_pages_go_out_in_order() -> None:
    assert planned([worker()], [run(pages=3)]) == [Assignment(1, 1, (100_000, 100_001, 100_002))]


def test_nothing_to_do() -> None:
    assert planned([], [run()]) == []
    assert planned([worker()], []) == []
    assert planned([worker()], [run(pages=0)]) == []


def test_a_paused_run_is_skipped() -> None:
    assert planned([worker()], [run(active=False)]) == []


def test_a_paused_site_is_skipped() -> None:
    later, over = NOW + timedelta(seconds=1), NOW
    the_run = run(hosts=("a", "b"), pages=4)

    result = planned([worker()], [the_run], {"a": PlanSite(WIDE, later), "b": PlanSite(WIDE, over)})

    assert hosts_of(result, the_run) == {"b": 2}


def test_a_page_waits_for_its_time() -> None:
    waiting = Candidate(1, "a", NOW + timedelta(seconds=1))
    due = Candidate(2, "a", NOW)

    assert pages(planned([worker()], [PlanRun(1, (waiting, due))])) == [2]


@pytest.mark.parametrize("change", [{"ready": False}, {"free_pages": 0}, {"free_jobs": 0}])
def test_a_worker_that_takes_nothing(change: dict[str, Any]) -> None:
    assert planned([worker(**change)], [run()]) == []


def test_a_worker_gets_no_more_than_it_may() -> None:
    assert len(pages(planned([worker(free_pages=3)], [run(pages=9)]))) == 3


def test_a_batch_has_at_most_twenty_pages_of_one_run() -> None:
    result = planned([worker(free_pages=80)], [run(1, 50), run(2, 7)])

    assert Counter(one.run_id for one in result) == {1: 3, 2: 1}
    assert max(len(one.task_ids) for one in result) == 20
    assert len(pages(result, run_id=1)) == 50


def test_a_worker_may_take_smaller_batches() -> None:
    result = planned([worker(batch_pages=8)], [run(pages=20)])

    assert [len(one.task_ids) for one in result] == [8, 8, 4]


def test_at_most_the_free_jobs() -> None:
    result = planned([worker(free_jobs=2, free_pages=80)], [run(n, 1) for n in range(1, 6)])

    assert [one.run_id for one in result] == [1, 2]


def test_runs_take_turns() -> None:
    result = planned([worker(free_pages=20)], [run(1, 5000), run(2, 10)])

    assert (len(pages(result, run_id=1)), len(pages(result, run_id=2))) == (10, 10)


def test_a_small_run_is_done_in_the_first_rounds() -> None:
    large, small = run(1, 5000), run(2, 10)
    rounds = 0
    while small.candidates:
        rounds += 1
        taken = set(pages(planned([worker(free_pages=6)], [large, small])))
        large, small = (
            replace(one, candidates=tuple(p for p in one.candidates if p.id not in taken))
            for one in (large, small)
        )

    assert rounds == 4


def test_sites_of_a_run_take_turns() -> None:
    the_run = PlanRun(
        1, tuple(Candidate(n, "large" if n < 100 else f"small-{n}") for n in range(103))
    )

    result = planned([worker(free_pages=8)], [the_run])

    assert hosts_of(result, the_run) == {
        "large": 5,
        "small-100": 1,
        "small-101": 1,
        "small-102": 1,
    }


def test_a_site_gets_no_more_than_its_bucket_holds() -> None:
    limit = SiteLimit(60, 100)
    full = planned([worker()], [run(pages=20)], {"a": PlanSite(limit)})
    assert len(pages(full)) == 10

    used = PlanSite(limit, groups={"group-1": GroupUse(tokens=2.9)})
    assert len(pages(planned([worker()], [run(pages=20)], {"a": used}))) == 2


def test_a_site_has_at_most_so_many_pages_at_once() -> None:
    site = PlanSite(SiteLimit(6000, 8), groups={"group-1": GroupUse(tokens=100, in_work=5)})

    assert len(pages(planned([worker()], [run(pages=20)], {"a": site}))) == 3


def test_two_runs_share_the_limit_of_a_site() -> None:
    result = planned([worker()], [run(1, 20), run(2, 20)], {"a": PlanSite(SiteLimit(60, 8))})

    assert (len(pages(result, run_id=1)), len(pages(result, run_id=2))) == (4, 4)


def test_workers_of_one_group_share_the_limit() -> None:
    pair = [worker(1, group="same"), worker(2, group="same")]

    result = planned(pair, [run(pages=20)], {"a": PlanSite(SiteLimit(60, 8))})

    assert len(pages(result)) == 8


def test_the_group_that_waited_longest_is_next() -> None:
    use = {
        "group-1": GroupUse(tokens=5, last_sent=NOW - timedelta(seconds=1)),
        "group-2": GroupUse(tokens=5, last_sent=NOW - timedelta(seconds=9)),
    }
    three = [worker(1), worker(2), worker(3)]
    site = PlanSite(WIDE, groups=use)

    def order(count: int) -> list[int]:
        result = planned(three, [run(pages=count)], {"a": site})
        return sorted(one.worker_id for one in result)

    assert order(1) == [3]  # it has never sent the site anything
    assert order(2) == [2, 3]
    assert order(3) == [1, 2, 3]


def test_the_groups_share_a_site_evenly() -> None:
    """Three workers, two of them on one server."""
    three = [worker(1, group="x"), worker(2, group="x"), worker(3, group="y")]
    limit, book = SiteLimit(60, 100), RateBook()
    left, sent, moment = run(pages=300), Counter[str](), NOW
    while left.candidates:
        moment += timedelta(seconds=2)
        use = {
            group: GroupUse(
                book.tokens(("a", group), limit, moment), 0, book.last_sent(("a", group))
            )
            for group in ("x", "y")
        }
        result = planned(three, [left], {"a": PlanSite(limit, None, use)})
        for one in result:
            group = "y" if one.worker_id == 3 else "x"
            sent[group] += len(one.task_ids)
            for _ in one.task_ids:
                book.take(("a", group), limit, moment)
        taken = set(pages(result))
        left = replace(left, candidates=tuple(p for p in left.candidates if p.id not in taken))

    assert sent == {"x": 150, "y": 150}


def test_in_a_group_the_worker_with_the_most_room_is_next() -> None:
    pair = [worker(1, group="x", free_pages=5), worker(2, group="x", free_pages=9)]

    result = planned(pair, [run(pages=4)])

    assert (len(pages(result, worker_id=1)), len(pages(result, worker_id=2))) == (0, 4)
    result = planned(pair, [run(pages=6)])
    assert (len(pages(result, worker_id=1)), len(pages(result, worker_id=2))) == (1, 5)


def test_contract_runs_only_go_to_capable_workers() -> None:
    both = [worker(1), worker(2, can_unblock=True, free_pages=3)]

    result = planned(both, [run(1, contract=True), run(2)])

    assert len(pages(result, run_id=1)) == 3 - len(pages(result, run_id=2, worker_id=2))
    assert pages(result, run_id=1, worker_id=1) == []
    assert planned([worker(1)], [run(1, contract=True)]) == []


def test_a_run_that_cannot_go_on_does_not_hold_the_others() -> None:
    result = planned([worker()], [run(1, contract=True), run(2, 3), run(3, active=False)])

    assert [one.run_id for one in result] == [2]


def test_pages_for_a_browser_only_go_to_workers_with_one() -> None:
    both = [worker(1), worker(2, has_browser=True)]

    result = planned(both, [run(1, browser=True)])

    assert {one.worker_id for one in result} == {2}
    assert planned([worker(1)], [run(1, browser=True)]) == []


def test_a_page_that_goes_alone() -> None:
    """It made a batch unreadable, or was in one that was."""
    alone = [Candidate(n, "a", alone=True) for n in (1, 2)]
    others = [Candidate(n, "a") for n in (3, 4, 5)]

    result = planned([worker(free_jobs=3)], [PlanRun(1, (*alone, *others))])

    assert [one.task_ids for one in result] == [(1,), (2,), (3, 4, 5)]
    result = planned([worker(free_jobs=1)], [PlanRun(1, (*alone, *others))])
    assert [one.task_ids for one in result] == [(1,)]


# A small batch waits for more pages, while a worker allows few requests

SOON = NOW + timedelta(seconds=7)
POLITE = SiteLimit(pages_per_minute=60, pages_at_once=8)


def filling(tokens: float, in_work: int = 0, limit: SiteLimit = POLITE) -> PlanSite:
    return PlanSite(limit, None, {"group-1": GroupUse(tokens, in_work, NOW)})


def test_a_small_batch_waits_for_more_pages() -> None:
    patient, site = worker(fill_until=SOON), {"a": filling(3, in_work=5)}

    assert planned([patient], [run(pages=20)], site) == []
    assert len(pages(planned([worker(fill_until=NOW)], [run(pages=20)], site))) == 3
    assert len(pages(planned([worker()], [run(pages=20)], site))) == 3


def test_a_batch_that_cannot_grow_goes_out_at_once() -> None:
    patient = worker(fill_until=SOON)

    def sent(the_run: PlanRun, site: PlanSite, by: PlanWorker = patient) -> int:
        return len(pages(planned([by], [the_run], {"a": site})))

    assert sent(run(pages=3), filling(3, in_work=5)) == 3  # the last ones
    assert sent(run(pages=20), filling(10)) == 8  # as many as the website ever takes at once
    assert sent(run(pages=99), filling(100, 0, WIDE)) == 20  # a full batch
    assert sent(run(pages=20), filling(1, 0, SiteLimit(6, 8))) == 1  # the next page is far away
    assert sent(run(pages=20), filling(100, 0, WIDE), worker(free_pages=5, fill_until=SOON)) == 5


def test_a_batch_waits_for_room_at_the_worker() -> None:
    busy = worker(free_pages=5, in_work=15, fill_until=SOON)

    assert planned([busy], [run(pages=20)]) == []
    assert len(pages(planned([busy], [run(pages=5)]))) == 5


def test_a_batch_waits_for_other_websites_of_its_run() -> None:
    patient, last = worker(fill_until=SOON), run(pages=2)

    assert planned([patient], [replace(last, more_at=NOW + timedelta(seconds=3))]) == []
    assert len(pages(planned([patient], [replace(last, more_at=SOON)]))) == 2


def test_a_page_that_goes_alone_does_not_wait() -> None:
    the_run = PlanRun(1, (Candidate(1, "a", alone=True), *(Candidate(n, "a") for n in range(2, 9))))

    result = planned([worker(fill_until=SOON)], [the_run], {"a": filling(3, in_work=2)})

    assert [one.task_ids for one in result] == [(1,)]

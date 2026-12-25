"""A source may choose some of the workers: for its runs, its single calls, and what it says when
none of them can work."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from harvester.db import Database
from harvester.queue.dispatcher import Needs, NoWorkerError
from harvester.queue.scheduler import Scheduler
from harvester.queue.store import WaitReason
from harvester.secrets import SecretBox
from harvester.sources.errors import SourceBusyError, SourceInputError, SourceNotFoundError
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from queue_tools import OPTIONS, Harness, ready_worker, urls
from sourcing import add_users
from speed import WHOLE


class Choosing(Harness):
    """The harness of the queue with lists of pages."""

    def __init__(self, database: Database, secrets: SecretBox) -> None:
        super().__init__(database, secrets, simulated=True)
        add_users(database)
        self.sources = SourceService(
            database, self.time, queue=self.store, on_workers=lambda: self.dispatcher.wake()
        )

    def run_of(self, count: int, host: str = "example.org") -> tuple[int, int]:
        """A source and its run."""
        draft = SourceDraft("list", name="L", pages_per_minute=6000, pages_at_once=200)
        source_id = self.sources.create(draft, 1)
        found = [FoundPage(url, "file") for url in urls(count, host)]
        self.sources.replace_list(source_id, found, 1)
        return source_id, self.sources.start_run(source_id, 1, only_unread=False)

    def waits(self, run_id: int) -> WaitReason | None:
        (view,) = self.store.runs(run_id=run_id)
        return view.waits


@pytest.fixture
def choosing(database: Database, secrets: SecretBox) -> Choosing:
    return Choosing(database, secrets)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


# The choice


def test_the_choice_of_a_source(choosing: Choosing) -> None:
    first, second = (ready_worker(choosing.workers, name).id for name in ("One", "Two"))
    source_id, _ = choosing.run_of(1)
    sources = choosing.sources
    assert sources.get(source_id).worker_ids is None
    assert sources.workers_of(source_id) is None

    sources.set_workers(source_id, [second, first, second])
    assert sources.get(source_id).worker_ids == [first, second]
    assert sources.workers_of(source_id) == frozenset({first, second})
    sources.set_workers(source_id, [second, 99])  # the other one was removed a moment ago
    assert sources.get(source_id).worker_ids == [second]
    for none in ([], [99]):
        with pytest.raises(SourceInputError) as caught:
            sources.set_workers(source_id, none)
        assert caught.value.problem == "workers_missing"
    assert sources.get(source_id).worker_ids == [second]
    sources.set_workers(source_id, None)
    assert sources.get(source_id).worker_ids is None

    with pytest.raises(SourceNotFoundError):
        sources.set_workers(99, None)
    choosing.store.changing_sources.add(source_id)
    with pytest.raises(SourceBusyError):
        sources.set_workers(source_id, None)


def test_a_removed_worker_leaves_the_choices(choosing: Choosing) -> None:
    first, second = (ready_worker(choosing.workers, name).id for name in ("One", "Two"))
    (both, _), (one, run_id), (every, _) = (choosing.run_of(1) for _ in range(3))
    choosing.sources.set_workers(both, [first, second])
    choosing.sources.set_workers(one, [first])
    choosing.workers.remove(first)
    chosen = [choosing.sources.get(source_id).worker_ids for source_id in (both, one, every)]
    assert chosen == [[second], [], None]  # an empty choice does not turn into all
    assert choosing.waits(run_id) == "no_chosen_worker"
    choosing.sources.set_workers(one, None)
    assert choosing.waits(run_id) is None


def test_why_a_run_waits_for_its_workers(choosing: Choosing) -> None:
    source_id, run_id = choosing.run_of(1)
    assert choosing.waits(run_id) == "no_worker"
    first, second = (ready_worker(choosing.workers, name).id for name in ("One", "Two"))
    choosing.sources.set_workers(source_id, [first])
    assert choosing.waits(run_id) is None

    choosing.workers.set_enabled(first, False)
    assert choosing.waits(run_id) == "no_chosen_worker"
    choosing.workers.set_enabled(first, True)  # it waits for a check; the other one could read
    assert choosing.waits(run_id) == "no_chosen_worker"
    choosing.workers.set_enabled(second, False)
    choosing.workers.set_enabled(second, True)
    assert choosing.waits(run_id) == "no_ready_worker"


def test_the_chosen_ones_are_not_able(choosing: Choosing) -> None:
    source_id, _ = choosing.run_of(1)
    browser = OPTIONS.model_copy(update={"mode": "browser"})
    choosing.store.cancel(1)
    run_id = choosing.store.create_run("B", urls(1), browser, source_id=source_id)
    plain = ready_worker(choosing.workers, "Plain", browser=False).id
    choosing.sources.set_workers(source_id, [plain])
    assert choosing.waits(run_id) == "no_browser_worker"  # another choice would not help
    ready_worker(choosing.workers, "Able")
    assert choosing.waits(run_id) == "no_chosen_worker"


# Runs


def test_a_run_goes_only_to_the_chosen_workers(choosing: Choosing) -> None:
    async def test() -> None:
        with choosing.fake() as first, choosing.fake() as second:
            choosing.register(first, "One")
            second_id = choosing.register(second, "Two")
            source_id, run_id = choosing.run_of(60)
            _, other = choosing.run_of(60, "example.net")
            choosing.sources.set_workers(source_id, [second_id])
            async with choosing.running():
                await choosing.until(lambda: choosing.finished(run_id, other))
            assert not set(urls(60)) & {visit.url for visit in first.visits}
            assert set(urls(60)) <= {visit.url for visit in second.visits}
            assert first.visits  # the other source takes all

    run(test)


def test_a_change_counts_from_the_next_batch(choosing: Choosing) -> None:
    async def test() -> None:
        with choosing.fake() as first, choosing.fake() as second:
            first_id = choosing.register(first, "One", max_pages=5)
            second_id = choosing.register(second, "Two")
            source_id, run_id = choosing.run_of(30)
            choosing.sources.set_workers(source_id, [first_id])
            first.hold()
            async with choosing.running():
                await choosing.until(lambda: choosing.counts(run_id).get("sent") == 5)
                await choosing.passes(20)
                await asyncio.to_thread(choosing.sources.set_workers, source_id, [second_id])
                await choosing.until(lambda: choosing.counts(run_id).get("done") == 25)
                first.release()  # what it has it finishes
                await choosing.until(lambda: choosing.finished(run_id))
            assert (len(first.visits), len(second.visits)) == (5, 25)

    run(test)


def test_a_run_waits_and_goes_on(choosing: Choosing) -> None:
    async def test() -> None:
        with choosing.fake() as first, choosing.fake() as second:
            first_id = choosing.register(first, "One")
            choosing.register(second, "Two")
            source_id, run_id = choosing.run_of(3)
            choosing.sources.set_workers(source_id, [first_id])
            choosing.workers.remove(first_id)
            async with choosing.running():
                await choosing.until(lambda: choosing.state("Two") == "ready")
                await choosing.passes(60)
                assert choosing.counts(run_id) == {"queued": 3}
                assert choosing.waits(run_id) == "no_chosen_worker"
                await asyncio.to_thread(choosing.sources.set_workers, source_id, None)
                await choosing.until(lambda: choosing.finished(run_id))
            assert len(second.visits) == 3

    run(test)


def test_a_change_between_the_plan_and_the_batch(
    choosing: Choosing, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = (ready_worker(choosing.workers, name) for name in ("One", "Two"))
    source_id, run_id = choosing.run_of(3)
    choosing.sources.set_workers(source_id, [first.id])
    send = Scheduler._send

    def late(self: Scheduler, *given: object) -> object:
        monkeypatch.setattr(Scheduler, "_send", send)
        choosing.sources.set_workers(source_id, [second.id])
        return send(self, *given)  # type: ignore[arg-type]

    monkeypatch.setattr(Scheduler, "_send", late)
    scheduler = Scheduler(choosing.database, choosing.time)
    workers = choosing.workers.list_workers()
    ready = [first.id, second.id]
    assert scheduler.round(workers, ready).batches == []
    assert choosing.counts(run_id) == {"queued": 3}
    [batch] = scheduler.round(workers, ready).batches
    assert batch.worker_id == second.id


def test_a_visit_does_not_make_way_for_pages_of_others(choosing: Choosing) -> None:
    first, second = (ready_worker(choosing.workers, name) for name in ("One", "Two"))
    source_id, _ = choosing.run_of(3)
    choosing.sources.set_workers(source_id, [first.id])
    scheduler = Scheduler(choosing.database, choosing.time)
    assert [scheduler.has_pages_for(one) for one in (first, second)] == [True, False]


# Single calls


def test_who_is_picked_for_a_call(choosing: Choosing) -> None:
    async def test() -> None:
        with choosing.fake() as first, choosing.fake() as second:
            second.features["browser"] = False
            ids = [choosing.register(first, "One"), choosing.register(second, "Two")]

            def reason(needs: Needs) -> str:
                with pytest.raises(NoWorkerError) as caught:
                    choosing.dispatcher.pick(needs)
                return caught.value.reason

            async with choosing.running():
                dispatcher = choosing.dispatcher
                await choosing.until(lambda: len(dispatcher._loops) == 2)
                loops = dispatcher._loops.values()
                await choosing.until(lambda: all(one.view.version for one in loops))
                for one in ids:
                    assert dispatcher.pick(Needs(workers=frozenset({one}))).id == one
                assert dispatcher.pick(Needs(workers=frozenset(ids))).id in ids
                assert reason(Needs(workers=frozenset())) == "no_chosen_worker"
                only_second = frozenset({ids[1]})
                assert reason(Needs(browser=True, workers=only_second)) == "no_chosen_worker"
                with pytest.raises(NoWorkerError) as caught:
                    dispatcher.pick(Needs(workers=only_second), avoid=only_second)
                assert caught.value.reason == "no_chosen_worker"  # the other one is free
                with pytest.raises(NoWorkerError) as caught:
                    dispatcher.pick(Needs(workers=only_second), avoid=ids)
                assert caught.value.reason == "no_ready_worker"

    run(test)

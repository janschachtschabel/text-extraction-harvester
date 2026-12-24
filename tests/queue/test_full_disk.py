"""A full disk is nobody's fault: the queue pauses, goes on by itself, and no page counts an
attempt for it."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from full_disk import DiskOfDatabase, no_space
from harvester.db import Database
from harvester.disk import is_full_error
from harvester.queue.dispatcher import Dispatcher, NoWorkerError
from harvester.queue.ledger import Ledger
from harvester.queue.models import SitePause, Task
from harvester.queue.scheduler import Scheduler
from harvester.queue.store import QueueStore
from harvester.secrets import SecretBox
from harvester.workers.client import PageResult
from queue_tools import OPTIONS, Harness, tasks_of, urls
from speed import WHOLE


class SmallHarness(Harness):
    """Its disk may become full."""

    def __init__(self, database: Database, secrets: SecretBox) -> None:
        self.disk = DiskOfDatabase(database)
        self.has_room: Callable[[], bool] = lambda: True
        super().__init__(database, secrets, handler=keep_much, simulated=True)

    def _dispatcher(self) -> Dispatcher:
        dispatcher = super()._dispatcher()
        dispatcher._has_room = lambda: self.has_room()
        return dispatcher

    def attempts(self) -> set[int]:
        return {task.attempts for task in tasks_of(self.database)}


def keep_much(session: Session, task: Task, result: PageResult) -> None:
    """As a text of a page: more than there is room for in the file."""
    host = f"{task.id}-" + "x" * 50_000
    session.add(SitePause(host=host, until=datetime(2020, 1, 1, tzinfo=UTC), step=1))
    session.flush()


@pytest.fixture
def harness(database: Database, secrets: SecretBox) -> SmallHarness:
    return SmallHarness(database, secrets)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def test_little_room_stops_new_pages(
    harness: SmallHarness, capsys: pytest.CaptureFixture[str]
) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.state() == "ready")
                harness.has_room = lambda: False
                run_id = harness.store.create_run("Run", urls(5), OPTIONS)
                harness.dispatcher.wake()
                await harness.passes(600)
                assert fake.batches == []
                assert harness.dispatcher.healthy  # the pages of the harvester are still served
                with pytest.raises(NoWorkerError) as caught:
                    harness.dispatcher.pick()
                assert caught.value.reason == "disk_full"

                harness.has_room = lambda: True
                await harness.until(lambda: harness.finished(run_id), 200)
                harness.dispatcher.pick()
            assert harness.counts(run_id) == {"done": 5}
            assert harness.attempts() == {1}

    run(test)
    out = capsys.readouterr().out
    assert (out.count("queue_disk_full"), out.count("queue_goes_on")) == (1, 1)


def test_results_wait_at_the_worker_until_there_is_room(harness: SmallHarness) -> None:
    """The disk becomes full while pages are in work."""

    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(5), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                await harness.passes(5)
                harness.disk.full = True
                harness.has_room = harness.disk.room
                fake.release()
                await harness.passes(1800)
                assert harness.counts(run_id) == {"sent": 5}
                assert harness.dispatcher.healthy

                harness.disk.full = False
                await harness.until(lambda: harness.finished(run_id), 300)
            assert harness.counts(run_id) == {"done": 5}
            assert harness.attempts() == {1}
            assert len(fake.visits) == 5  # none was read twice

    run(test)


def test_a_worker_that_could_not_keep_the_results_so_long(harness: SmallHarness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                await harness.passes(5)
                harness.disk.full = True
                harness.has_room = harness.disk.room
                fake.release()
                await harness.passes(60)
                fake.forget_jobs()
                harness.disk.full = False
                await harness.until(lambda: harness.finished(run_id), 600)
            assert harness.counts(run_id) == {"done": 3}
            assert harness.attempts() == {1}

    run(test)


@pytest.mark.parametrize("name", ["round", "restore"])
def test_an_error_of_a_full_disk_is_no_crash(
    harness: SmallHarness, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Otherwise the container counts as broken, and no admin gets in to make room."""

    async def test() -> None:
        full = True
        real = getattr(Scheduler, name)

        def failing(self: Scheduler, *given: object) -> object:
            if full:
                raise no_space()
            return real(self, *given)

        monkeypatch.setattr(Scheduler, name, failing)
        with harness.fake() as fake:
            harness.register(fake)
            run_id = harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.passes(20)
                for _ in range(30):
                    assert harness.dispatcher.healthy
                    await harness.passes(10)
                full = False
                await harness.until(lambda: harness.finished(run_id), 300)
            assert harness.attempts() == {1}

    run(test)


def test_why_a_run_waits(database: Database, harness: SmallHarness) -> None:
    store = QueueStore(database, harness.time, has_room=harness.disk.room)
    run_id = store.create_run("Run", urls(2), OPTIONS)
    assert store.runs(run_id=run_id)[0].waits == "no_worker"
    harness.disk.full = True
    assert store.runs(run_id=run_id)[0].waits == "disk_full"


def test_the_ledger_leaves_everything_as_it_was(database: Database, harness: SmallHarness) -> None:
    async def test() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            fake.hold()
            harness.store.create_run("Run", urls(3), OPTIONS)
            async with harness.running():
                await harness.until(lambda: fake.batches)
                await harness.passes(5)

    run(test)
    harness.disk.full = True
    ledger = Ledger(database, keep_much, harness.time)
    (job,) = {task.job_row_id for task in tasks_of(database)}
    assert job is not None
    result = PageResult(status="success")
    with pytest.raises(OperationalError) as caught:
        ledger.take_over(job, [(0, result), (1, result)], complete=False)
    assert is_full_error(caught.value)
    assert [task.state for task in tasks_of(database)] == ["sent"] * 3
    harness.disk.full = False
    ledger.take_over(job, [(0, result), (1, result)], complete=False)
    assert [task.state for task in tasks_of(database)] == ["done", "done", "sent"]

"""The list of all jobs and its buttons, with the real services behind them."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from fakes.worker import FakeWorker
from harvester.app import create_public_app
from harvester.db import Database
from harvester.jobs.kinds import JobKind
from harvester.jobs.service import JobsService
from harvester.jobs.views import Job
from harvester.llm.errors import NoProfileError
from harvester.llm.models import LlmJob
from harvester.queue.models import Run
from harvester.secrets import SecretBox
from harvester.selection.models import Judgement
from harvester.settings import Settings
from harvester.sources.models import Discovery
from harvester.updates.models import Update
from queue_tools import ready_worker
from speed import WHOLE
from updates.setting import Updates

type Row = Discovery | Run | Judgement | LlmJob | Update


class Jobs(Updates):
    def __init__(self, database: Database, secrets: SecretBox) -> None:
        super().__init__(database, secrets)
        self.updates.judges = self.judgements

    @property
    def service(self) -> JobsService:
        return JobsService(
            *(self.database, self.store, self.discoveries, self.updates, self.judgements),
            self.jobs,
            on_runs=self.dispatcher.wake,
        )

    def add(self, row: Row) -> int:
        with self.database.write() as session:
            session.add(row)
            session.flush()
            return row.id

    def state_of(self, table: type[Any], id: int) -> str:
        with self.database.read() as session:
            return str(session.get_one(table, id).state)

    # Rows of each kind

    def search(self, source_id: int, state: str = "running", **values: Any) -> int:
        known: dict[str, Any] = {
            "source_id": source_id,
            "state": state,
            "stage": {},
            "warnings": [],
        }
        return self.add(Discovery(**(known | self.times(state in ("waiting", "running")) | values)))

    def run(self, source_id: int | None, state: str = "active", **values: Any) -> int:
        known: dict[str, Any] = {
            "source_id": source_id,
            "state": state,
            "title": "T",
            "kind": "harvest",
        }
        known |= {"options": {}, "contract": False, "pages_per_minute": 60, "pages_at_once": 8}
        return self.add(Run(**(known | self.times(state in ("active", "paused")) | values)))

    def judgement(self, source_id: int, state: str = "judging", **values: Any) -> int:
        known: dict[str, Any] = {
            "source_id": source_id,
            "state": state,
            "among": "all",
            "wish": "x",
        }
        known |= {"progress": {}, "automatic": False}
        is_open = state in ("waiting", "judging")
        return self.add(Judgement(**(known | self.times(is_open) | values)))

    def ai_job(self, source_id: int, state: str = "active", **values: Any) -> int:
        known = {"source_id": source_id, "state": state, "kind": "recompute"}
        return self.add(LlmJob(**(known | self.times(state in ("active", "paused")) | values)))

    def update_row(self, source_id: int, state: str, **values: Any) -> int:
        known = {"source_id": source_id, "state": state, "trigger": "user", "read_all": False}
        known |= {"counts": {}}
        is_open = state in ("waiting", "finding", "reading", "describing")
        return self.add(Update(**(known | self.times(is_open) | values)))

    def times(self, is_open: bool) -> dict[str, Any]:
        self.jump(seconds=1)
        now = self.time()
        return {"created_at": now, "finished_at": None if is_open else now}


@pytest.fixture
def jobs(database: Database, secrets: SecretBox) -> Jobs:
    return Jobs(database, secrets)


@pytest.fixture
def fake(jobs: Jobs) -> Iterator[FakeWorker]:
    with jobs.fake() as fake:
        fake.rate_limit_per_minute = None
        jobs.register(fake)
        yield fake


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def keys(found: Any) -> list[tuple[str, int]]:
    return [(one.kind, one.id) for one in found.items]


def buttons(one: Job) -> tuple[bool, bool, bool]:
    return one.can_pause, one.can_resume, one.can_stop


# The list


def test_nothing(jobs: Jobs) -> None:
    page = jobs.service.list()
    assert (page.items, page.total, page.page, page.pages, page.open) == ([], 0, 1, 1, 0)


def test_the_application_has_it(database: Database, secrets: SecretBox, tmp_path: Path) -> None:
    app = create_public_app(Settings(data_dir=tmp_path), database, secrets)
    service = app.state.jobs
    assert isinstance(service, JobsService)
    assert service.list().total == service.stop_all() == 0


def test_each_kind_is_listed_once_with_its_figures(jobs: Jobs) -> None:
    worker_id = ready_worker(jobs.workers).id
    ids = [jobs.list_of("a", "b", "c", name=f"L{n}") for n in range(5)]
    jobs.sources.set_workers(ids[1], [worker_id])
    search = jobs.search(ids[0], found=7, worker_id=worker_id, created_by=2)
    reading = jobs.sources.start_run(ids[1], 1, only_unread=False)
    choosing = jobs.judgement(ids[2], progress={"step": "groups", "done": 2, "total": 9})
    describing = jobs.ai_job(ids[3], records=10, done=3, skipped=2, failed=1)
    update = jobs.updates.begin(ids[4], 1)

    found = {one.kind: one for one in jobs.service.list().items}
    assert {kind: one.id for kind, one in found.items()} == {
        "search": search,
        "reading": reading,
        "choosing": choosing,
        "describing": describing,
        "update": update,
    }
    assert [found[one].source_name for one in ("search", "reading", "update")] == ["L0", "L1", "L4"]
    figures = {kind: (one.done, one.total) for kind, one in found.items()}
    assert figures == {
        "search": (7, None),
        "reading": (0, 3),
        "choosing": (2, 9),
        "describing": (6, 10),
        "update": (0, None),
    }
    assert {kind: one.state for kind, one in found.items()} == {
        **dict.fromkeys(("search", "reading", "choosing", "describing"), "running"),
        "update": "waiting",
    }
    assert {kind: buttons(one) for kind, one in found.items()} == {
        "search": (False, False, True),
        "reading": (True, False, True),
        "choosing": (False, False, True),
        "describing": (True, False, True),
        "update": (False, False, True),
    }
    assert found["search"].worker_ids == (worker_id,)
    assert found["search"].created_by == 2
    assert [found[one].chosen_workers for one in ("search", "reading")] == [None, (worker_id,)]
    run = found["reading"].run
    assert run is not None
    assert run.id == found["reading"].run_id == reading
    assert found["update"].waits == "other_updates"


def test_the_workers_and_why_it_waits(jobs: Jobs, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = jobs.list_of("a", "b")
        run_id = jobs.sources.start_run(source_id, 1, only_unread=False)
        fake.hold()
        async with jobs.running():
            await jobs.sees(lambda: jobs.counts(run_id).get("sent"))
            found = jobs.service.get("reading", run_id)
            assert found is not None
            assert (found.worker_ids, found.waits, found.state) == ((1,), None, "running")
            fake.release()
            await jobs.sees(lambda: jobs.finished(run_id))
        found = jobs.service.get("reading", run_id)
        assert found is not None
        assert (found.worker_ids, found.state, found.done) == ((), "finished", 2)
        assert buttons(found) == (False, False, False)

    run(test)


def test_a_reading_that_waits_for_its_workers(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    jobs.sources.set_workers(source_id, [ready_worker(jobs.workers).id])
    ready_worker(jobs.workers, "Two")
    run_id = jobs.sources.start_run(source_id, 1, only_unread=False)
    jobs.workers.remove(1)
    [one] = jobs.service.list().items
    assert (one.id, one.state, one.waits) == (run_id, "waiting", "no_chosen_worker")
    assert (one.chosen_workers, buttons(one)) == ((), (True, False, True))


def test_an_update_with_its_parts_is_one_job(jobs: Jobs) -> None:
    source_id = jobs.list_of("a", "b", "c", "d")
    search = jobs.search(source_id, found=5)
    update = jobs.update_row(source_id, "finding", discovery_id=search)

    def only() -> Job:
        [one] = jobs.service.list().items
        assert (one.kind, one.id) == ("update", update)
        assert jobs.service.list().total == jobs.service.list(is_open=True).total == 1
        assert jobs.service.list(is_open=False).total == 0
        return one

    def move(table: type[Any], id: int, **values: Any) -> None:
        with jobs.database.write() as session:
            row = session.get_one(table, id)
            for name, value in values.items():
                setattr(row, name, value)

    one = only()
    assert (one.step, one.state, one.done, one.total) == ("finding", "running", 5, None)
    move(Discovery, search, state="waiting", stage={"waits": "no_chosen_worker"})
    assert (only().state, only().waits) == ("waiting", "no_chosen_worker")
    move(Discovery, search, state="finished", finished_at=jobs.time())
    assert (only().state, only().step) == ("running", "finding")

    judging = jobs.judgement(source_id, progress={"step": "pages", "done": 1, "total": 4})
    move(Update, update, judgement_id=judging)
    one = only()
    assert (one.step, one.done, one.total) == ("judging", 1, 4)
    move(Judgement, judging, state="done", finished_at=jobs.time())

    run_id = jobs.sources.start_run(source_id, 1, only_unread=False)
    move(Update, update, state="reading", run_id=run_id)
    # The first record with something to ask about has made it; the update does not know it yet.
    ai_job = jobs.ai_job(source_id, kind="run", run_id=run_id, records=4, done=1)
    one = only()
    assert (one.step, one.done, one.total, one.run_id) == ("reading", 0, 4, run_id)
    assert one.run is not None
    assert buttons(one) == (True, False, True)
    jobs.service.pause("update", update)
    assert jobs.state_of(Run, run_id) == only().state == "paused"
    assert buttons(only()) == (False, True, True)
    jobs.service.resume("update", update)
    assert jobs.state_of(Run, run_id) == "active"

    move(Run, run_id, state="finished", finished_at=jobs.time())
    move(Update, update, state="describing", llm_job_id=ai_job)
    one = only()
    assert (one.step, one.done, one.total) == ("describing", 1, 4)
    assert buttons(one) == (False, False, True)

    # A language model that is paused holds up no update, but somebody has to look at it.
    move(LlmJob, ai_job, state="paused", reason="quota")
    counts = {"new": 1, "changed": 1, "unchanged": 1, "failed": 1, "gone": 9}
    move(Update, update, state="done", finished_at=jobs.time(), counts=counts)
    page = jobs.service.list()
    assert keys(page) == [("describing", ai_job), ("update", update)]
    assert (page.items[0].waits, page.items[0].state) == ("quota", "paused")
    assert (page.items[1].done, page.items[1].total, page.items[1].step) == (4, None, None)
    jobs.jump(seconds=1)
    jobs.service.stop("describing", ai_job)
    assert keys(jobs.service.list()) == [("describing", ai_job), ("update", update)]
    # Its failed pages are asked for once more.
    move(Run, run_id, state="active", finished_at=None)
    assert keys(jobs.service.list(is_open=True)) == [("reading", run_id)]
    # What has ended after the update tells so itself, as it did while it went on.
    jobs.jump(seconds=1)
    move(Run, run_id, state="finished", finished_at=jobs.time())
    page = jobs.service.list()
    assert keys(page) == [("reading", run_id), ("describing", ai_job), ("update", update)]
    assert (page.total, page.open) == (3, 0)


def test_a_stopped_reading_tells_what_was_read(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    states = dict.fromkeys(("queued", "sent", "partial"), 0)
    states |= {"done": 50, "failed": 2, "cancelled": 3448}
    run_id = jobs.run(source_id, "cancelled", counts={"states": states, "errors": {}})
    one = jobs.service.get("reading", run_id)
    assert one is not None
    assert (one.done, one.total) == (52, 3500)


def test_the_states_of_what_is_over_or_waits(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    failed = jobs.search(source_id, "failed", error_code="worker_lost")
    waiting = jobs.judgement(source_id, "waiting")
    turn = jobs.judgement(source_id, progress={"step": "looking", "waits": True})
    no_model = jobs.judgement(source_id, "failed", reason="no_profile")
    stopped, done = jobs.ai_job(source_id, "stopped"), jobs.ai_job(source_id, "done")
    filling = jobs.ai_job(source_id, "paused", reason="filling")
    capped = jobs.ai_job(source_id, "paused", reason="cap")
    by_user = jobs.ai_job(source_id, "paused", reason="user")
    expected: dict[tuple[JobKind, int], tuple[Any, ...]] = {
        ("search", failed): ("failed", "worker_lost", (False, False, False)),
        ("choosing", waiting): ("waiting", None, (False, False, True)),
        ("choosing", turn): ("waiting", None, (False, False, True)),
        ("choosing", no_model): ("failed", "no_profile", (False, False, False)),
        ("describing", stopped): ("cancelled", None, (False, False, False)),
        ("describing", done): ("finished", None, (False, False, False)),
        ("describing", filling): ("waiting", None, (False, False, True)),
        ("describing", capped): ("paused", None, (False, False, True)),
        ("describing", by_user): ("paused", None, (False, True, True)),
    }
    found = {(one.kind, one.id): one for one in jobs.service.list().items}
    assert {
        key: (one.state, one.error_code, buttons(one)) for key, one in found.items()
    } == expected
    assert jobs.service.get("choosing", 99) is None
    assert jobs.service.get("update", 99) is None


def test_the_order_and_the_pages(jobs: Jobs) -> None:
    first, second = jobs.list_of("a", name="A"), jobs.list_of("a", name="B")
    old_open = jobs.search(first)
    ended = [jobs.run(first if n % 2 else second, "finished") for n in range(30)]
    late = jobs.run(first, "cancelled", finished_at=jobs.time() + timedelta(days=1))
    new_open = jobs.judgement(second)
    removed = jobs.run(None, "finished", title="Old name")

    service = jobs.service
    page = service.list()
    assert (page.total, page.open, page.page, page.pages) == (34, 2, 1, 2)
    assert keys(page)[:5] == [
        ("choosing", new_open),
        ("search", old_open),
        ("reading", late),
        ("reading", removed),
        ("reading", ended[-1]),
    ]
    assert (page.items[3].source_id, page.items[3].source_name) == (None, "Old name")
    last = service.list(page=99)
    assert (last.page, len(page.items), len(last.items)) == (2, 25, 9)
    assert len(set(keys(page)) | set(keys(last))) == 34
    assert service.list(page=-1).page == 1

    of_second = service.list(source_id=second)
    assert (of_second.total, of_second.open) == (16, 1)
    assert {one.source_name for one in of_second.items} == {"B"}
    assert keys(service.list(is_open=True)) == [("choosing", new_open), ("search", old_open)]
    over = service.list(is_open=False, page=2)
    assert (over.total, over.open, len(over.items)) == (32, 0, 7)
    short = service.list(page=2, rows=5)
    assert (short.pages, keys(short)) == (7, keys(page)[5:10])


def test_how_many_are_open(jobs: Jobs) -> None:
    first, second, third = (jobs.list_of("a", name=name) for name in "ABC")
    jobs.search(first)
    jobs.run(first, "paused")
    jobs.run(first, "finished")
    jobs.run(second, "finished")
    jobs.judgement(third)
    assert jobs.service.open_of([first, first, second]) == {first: 2}
    assert jobs.service.open_of([]) == {}


# The buttons


def test_each_kind_is_stopped_and_twice_is_no_error(jobs: Jobs) -> None:
    source_id = jobs.list_of("a", "b")
    rows: list[tuple[JobKind, int, type[Any], str]] = [
        ("search", jobs.search(source_id), Discovery, "cancelled"),
        ("reading", jobs.run(source_id), Run, "cancelled"),
        ("choosing", jobs.judgement(source_id), Judgement, "cancelled"),
        ("describing", jobs.ai_job(source_id), LlmJob, "stopped"),
        ("update", jobs.updates.begin(source_id, 1), Update, "cancelled"),
    ]
    for count, (kind, id, table, state) in enumerate(rows, 1):
        for _ in range(2):
            jobs.service.stop(kind, id)
            assert jobs.state_of(table, id) == state
        assert jobs.service.list(is_open=True).total == len(rows) - count
        jobs.service.pause(kind, id)
        jobs.service.resume(kind, id)
        assert jobs.state_of(table, id) == state
        for button in (jobs.service.stop, jobs.service.pause, jobs.service.resume):
            button(kind, 99)  # it went with its source


def test_pause_and_go_on(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    run_id, ai_job = jobs.run(source_id), jobs.ai_job(source_id, calls=1)
    search = jobs.search(source_id)
    rows: list[tuple[JobKind, int, type[Any]]] = [
        ("reading", run_id, Run),
        ("describing", ai_job, LlmJob),
    ]
    for kind, id, table in rows:
        jobs.service.pause(kind, id)
        assert jobs.state_of(table, id) == "paused"
        jobs.service.resume(kind, id)
        assert jobs.state_of(table, id) == "active"
    jobs.service.pause("search", search)
    assert jobs.state_of(Discovery, search) == "running"
    without = jobs.ai_job(source_id, "paused", reason="no_profile")
    with pytest.raises(NoProfileError):
        jobs.service.resume("describing", without)


def states(**counts: int) -> dict[str, Any]:
    known = dict.fromkeys(("queued", "sent", "done", "partial", "failed", "cancelled"), 0)
    return {"states": known | counts, "errors": {}}


def test_the_ai_of_a_reading_counts_the_pages_of_the_reading(jobs: Jobs) -> None:
    """Its own number grows with every page that is read, and so its end would move."""
    source_id = jobs.list_of("a")
    run_id = jobs.run(source_id, counts=states(queued=18, sent=4, done=6, failed=2))
    ai_job = jobs.ai_job(source_id, kind="run", run_id=run_id, records=5, done=3)

    def now() -> tuple[int, int | None]:
        one = jobs.service.get("describing", ai_job)
        assert one is not None
        return one.done, one.total

    assert now() == (6, 30)  # eight pages are over, and two of them wait for the AI
    with jobs.database.write() as session:
        run = session.get_one(Run, run_id)
        run.state, run.finished_at = "finished", jobs.time()
        run.counts = states(done=28, failed=2)
        session.get_one(LlmJob, ai_job).records = 28
    assert now() == (5, 30)
    with jobs.database.write() as session:
        job = session.get_one(LlmJob, ai_job)
        job.state, job.done, job.finished_at = "done", 28, jobs.time()
    assert now() == (30, 30)
    # The pages of a stopped reading will never come.
    with jobs.database.write() as session:
        session.get_one(Run, run_id).state = "cancelled"
    assert now() == (28, 28)


def test_a_reading_pauses_with_its_ai(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    run_id = jobs.run(source_id)
    ai_job = jobs.ai_job(source_id, kind="run", run_id=run_id, calls=1)
    other = jobs.ai_job(source_id, calls=1)
    jobs.service.pause("reading", run_id)
    assert [jobs.state_of(LlmJob, one) for one in (ai_job, other)] == ["paused", "active"]
    jobs.service.resume("reading", run_id)
    assert jobs.state_of(Run, run_id) == jobs.state_of(LlmJob, ai_job) == "active"

    # What waits for something else than a user goes on waiting for it.
    with jobs.database.write() as session:
        job = session.get_one(LlmJob, ai_job)
        job.state, job.reason = "paused", "quota"
    jobs.service.pause("reading", run_id)
    jobs.service.resume("reading", run_id)
    assert (jobs.state_of(Run, run_id), jobs.state_of(LlmJob, ai_job)) == ("active", "paused")
    # Its limit was reached meanwhile: that is no reason not to read.
    with jobs.database.write() as session:
        job = session.get_one(LlmJob, ai_job)
        job.reason, job.cap, job.cost = "user", Decimal(1), Decimal(1)
    jobs.service.pause("reading", run_id)
    jobs.service.resume("reading", run_id)
    assert jobs.state_of(Run, run_id) == "active"
    found = jobs.service.get("describing", ai_job)
    assert found is not None
    assert (found.state, found.waits) == ("paused", "cap")

    jobs.service.stop("reading", run_id)
    assert (jobs.state_of(Run, run_id), jobs.state_of(LlmJob, ai_job)) == ("cancelled", "stopped")
    assert jobs.state_of(LlmJob, other) == "active"


def test_a_stopped_reading_ends_its_update(jobs: Jobs, fake: FakeWorker) -> None:
    async def test() -> None:
        source_id = jobs.list_of("a", "b")
        fake.hold()
        async with jobs.running():
            update = jobs.updates.begin(source_id, 1)
            await jobs.sees(lambda: jobs.view(update).state == "reading")
            run_id = jobs.view(update).run_id
            assert run_id is not None
            ai_job = jobs.ai_job(source_id, kind="run", run_id=run_id)
            jobs.service.stop("reading", run_id)
            assert jobs.view(update).state == jobs.state_of(Run, run_id) == "cancelled"
            assert jobs.state_of(LlmJob, ai_job) == "stopped"
            fake.release()
            await jobs.passes(60)
        assert jobs.service.list().total == 1
        assert jobs.service.list(is_open=True).total == 0

    run(test)


def test_a_late_click_on_a_part_does_not_end_the_update(jobs: Jobs) -> None:
    """The reading was over a moment ago, and the update has gone on."""
    source_id = jobs.list_of("a")
    run_id = jobs.run(source_id, "finished")
    ai_job = jobs.ai_job(source_id, kind="run", run_id=run_id)
    update = jobs.update_row(source_id, "describing", run_id=run_id, llm_job_id=ai_job)
    jobs.service.stop("reading", run_id)
    assert (jobs.state_of(Update, update), jobs.state_of(LlmJob, ai_job)) == (
        "describing",
        "active",
    )


def test_everything_of_a_source_is_stopped(jobs: Jobs) -> None:
    source_id, other = jobs.list_of("a", name="A"), jobs.list_of("a", name="B")
    search = jobs.search(source_id)
    jobs.update_row(source_id, "finding", discovery_id=search)
    run_id = jobs.run(source_id, "paused")
    jobs.ai_job(source_id, kind="run", run_id=run_id)
    jobs.judgement(source_id)
    left = jobs.sources.start_run(other, 1, only_unread=False)

    assert jobs.service.open_of([source_id]) == {source_id: 4}
    assert jobs.service.stop_source(source_id) == 4  # the search belongs to the update
    assert jobs.service.list(source_id=source_id, is_open=True).total == 0
    assert jobs.state_of(Run, left) == "active"
    assert jobs.service.stop_source(source_id) == 0
    jobs.sources.remove(source_id, 1)  # nothing holds it back any more
    assert jobs.service.stop_all() == 1
    assert jobs.service.list(is_open=True).total == 0
    with jobs.database.read() as session:
        assert session.scalars(select(Update.id)).all() == []


# Out of the list


def test_what_is_over_leaves_the_list_and_nothing_else_goes(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    makers: dict[JobKind, Callable[[], int]] = {
        "search": lambda: jobs.search(source_id, "finished", found=3),
        "reading": lambda: jobs.run(source_id, "cancelled"),
        "choosing": lambda: jobs.judgement(source_id, "failed", reason="no_profile"),
        "describing": lambda: jobs.ai_job(source_id, "done"),
        "update": lambda: jobs.update_row(source_id, "done"),
    }
    service = jobs.service
    for kind, make in makers.items():
        gone, stays = make(), make()
        service.hide(kind, gone)
        assert keys(service.list()) == [(kind, stays)], kind
        assert service.get(kind, gone) is not None  # only the entry is gone
        service.hide(kind, gone)  # twice is no error
        service.hide(kind, 99)
        service.hide(kind, stays)
        page = service.list()
        assert (page.total, page.items, page.ended_until) == (0, [], None)


def test_what_is_open_stays_in_the_list(jobs: Jobs) -> None:
    source_id = jobs.list_of("a")
    rows: list[tuple[JobKind, int]] = [
        ("search", jobs.search(source_id)),
        ("reading", jobs.run(source_id, "paused")),
        ("choosing", jobs.judgement(source_id, "waiting")),
        ("describing", jobs.ai_job(source_id, "paused", reason="cap")),
        ("update", jobs.update_row(source_id, "waiting")),
    ]
    service = jobs.service
    for kind, id in rows:
        service.hide(kind, id)
    assert service.hide_ended(jobs.time() + timedelta(days=9)) == 0
    assert set(keys(service.list())) == set(rows)


def test_one_that_goes_on_is_there_again(jobs: Jobs) -> None:
    """Its failed pages are asked for once more, whatever the clock of the server says then."""
    run_id = jobs.run(jobs.list_of("a"), "finished")
    service = jobs.service
    service.hide("reading", run_id)
    assert service.list().total == 0

    def move(**values: Any) -> None:
        with jobs.database.write() as session:
            row = session.get_one(Run, run_id)
            for name, value in values.items():
                setattr(row, name, value)

    move(state="active", finished_at=None)
    service.hide("reading", run_id)
    assert keys(service.list()) == [("reading", run_id)]
    move(state="finished", finished_at=jobs.time() - timedelta(hours=1))
    assert keys(service.list()) == [("reading", run_id)]
    service.hide("reading", run_id)
    assert service.list().total == 0


def test_only_what_was_over_then_goes(jobs: Jobs) -> None:
    first, second = jobs.list_of("a", name="A"), jobs.list_of("a", name="B")
    old = [jobs.run(first, "finished"), jobs.run(second, "finished"), jobs.run(None, "finished")]
    running = jobs.search(first)
    service = jobs.service
    page = service.list()
    assert page.ended == 3
    assert page.ended_until == page.items[1].finished_at
    until = page.ended_until
    assert until is not None
    new = jobs.run(first, "finished")  # after the page was made
    assert service.ended(until) == 3
    assert service.ended(until, source_id=first) == 1

    assert service.hide_ended(until, source_id=first) == 1
    assert keys(service.list(source_id=first)) == [("search", running), ("reading", new)]
    assert service.list(source_id=second).total == 1
    assert service.hide_ended(until) == 2
    assert keys(service.list()) == [("search", running), ("reading", new)]
    assert service.hide_ended(until) == 0
    with jobs.database.read() as session:
        assert len(session.scalars(select(Run.id).where(Run.id.in_(old))).all()) == 3


@pytest.mark.parametrize("one_by_one", [True, False])
def test_an_update_goes_with_its_parts(jobs: Jobs, one_by_one: bool) -> None:
    source_id = jobs.list_of("a")
    search = jobs.search(source_id, "finished")
    run_id = jobs.run(source_id, "finished")
    ai_job = jobs.ai_job(source_id, "done", run_id=run_id)
    parts = {"discovery_id": search, "run_id": run_id, "llm_job_id": ai_job}
    open_id = jobs.update_row(source_id, "describing", **parts)
    service = jobs.service

    # While it goes on, its parts are no entries that could go.
    service.hide("reading", run_id)
    assert service.hide_ended(jobs.time()) == 0
    with jobs.database.write() as session:
        jobs.jump(seconds=1)
        row = session.get_one(Update, open_id)
        row.state, row.finished_at = "done", jobs.time()
        assert session.get_one(Run, run_id).hidden_at is None
    if one_by_one:
        service.hide("update", open_id)
    else:
        assert service.hide_ended(jobs.time()) == 1
    assert service.list().total == 0
    # The reading outlives its source, and is no entry for the first time then.
    with jobs.database.write() as session:
        session.delete(session.get_one(Update, open_id))
    assert service.list().total == 0

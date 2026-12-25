"""The jobs for a language model: how they begin, wait and end."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from fakes.llm import FakeLlm
from harvester.db import Database
from harvester.llm import jobs as module
from harvester.llm.errors import (
    CapChangedError,
    CapTooLowError,
    JobNotFoundError,
    JobOpenError,
    LlmOffError,
    NoProfileError,
)
from harvester.llm.models import LlmJob, LlmProfile, LlmTask
from harvester.llm.profiles import ProfileData
from harvester.queue.models import Run
from harvester.records.service import RecordFilter
from harvester.secrets import SecretBox
from harvester.sources.errors import SourceNotFoundError
from llm.setting import LlmSetting, llm_fake
from queue_tools import SimulatedTime


@pytest.fixture
def setting(database: Database, secrets: SecretBox) -> Iterator[LlmSetting]:
    for fake in llm_fake():
        yield LlmSetting(database, secrets, fake, SimulatedTime())


def recompute(setting: LlmSetting, source_id: int, **changes: Any) -> int:
    return setting.jobs.recompute(source_id, 1, **({"only": "all", "cap": None} | changes))


def total(setting: LlmSetting, source_id: int, which: Any) -> int:
    return setting.records.records(source_id, RecordFilter(llm=which)).total


def test_new_and_changed_pages_make_a_job(setting: LlmSetting) -> None:
    source_id = setting.add(3, enabled=False)
    setting.read(source_id, content="Neu.")
    assert setting.jobs.list(source_id) == []  # nobody has switched it on

    setting.set_source(source_id, llm_enabled=True, llm_cap=Decimal("0.5"))
    setting.read(source_id, content="Neu.")
    assert setting.jobs.list(source_id) == []  # nothing has changed

    run_id = setting.read(source_id, slice(0, 2), content="Noch neuer.")
    (job,) = setting.jobs.list(source_id)
    assert (job.kind, job.state, job.run_id, job.records) == ("run", "active", run_id, 2)
    assert (job.profile_id, job.profile_name) == (setting.profile_id, "One")
    assert (job.cap, job.cost, job.waiting) == (Decimal("0.5"), Decimal(0), 2)
    assert total(setting, source_id, "waiting") == 2

    setting.read(source_id, slice(2, 3), run_id, content="Noch neuer.")
    assert setting.job().records == 3
    setting.read(source_id, content="Wieder anders.")
    assert [one.records for one in setting.jobs.list(source_id)] == [3, 3]
    assert total(setting, source_id, "waiting") == 3


def test_a_page_that_comes_twice_in_a_run(setting: LlmSetting) -> None:
    source_id = setting.add(1)
    run_id = setting.read(source_id, content="Neu.")
    with setting.database.write() as session:
        session.execute(update(LlmTask).values(state="failed", error="refused"))
        session.execute(update(LlmJob).values(state="done", failed=1, finished_at=setting.time()))
    assert total(setting, source_id, "failed") == 1

    setting.read(source_id, run_id=run_id, content="Noch neuer.")
    job = setting.job()
    assert (job.state, job.records, job.failed, job.waiting) == ("active", 1, 0, 1)
    assert job.finished_at is None
    assert setting.tasks() == [("waiting", None)]


def test_the_last_pages_of_a_paused_reading(setting: LlmSetting) -> None:
    """They were in work when it paused, and the AI begins with them only when it goes on."""
    source_id = setting.add(1, enabled=False)
    run_id = setting.read(source_id, content="Neu.")
    with setting.database.write() as session:
        session.get_one(Run, run_id).state = "paused"
    setting.set_source(source_id, llm_enabled=True)
    setting.read(source_id, run_id=run_id, content="Noch neuer.")
    assert (setting.job().state, setting.job().reason) == ("paused", "user")
    setting.jobs.resume(1)
    assert setting.job().state == "active"


def test_a_stopped_job_takes_no_more(setting: LlmSetting) -> None:
    source_id = setting.add(2)
    run_id = setting.read(source_id, slice(0, 1), content="Neu.")
    setting.jobs.stop(1)
    setting.read(source_id, slice(1, 2), run_id, content="Neu.")
    assert setting.job().records == 1
    assert total(setting, source_id, "waiting") == 0


def test_without_a_profile_the_job_waits_for_one(setting: LlmSetting) -> None:
    source_id = setting.add(1)
    setting.profiles.set_enabled(setting.profile_id, False)
    setting.read(source_id, content="Neu.")
    job = setting.job()
    assert (job.state, job.reason, job.profile_id) == ("paused", "no_profile", None)
    assert job.cost is None
    with pytest.raises(NoProfileError):
        setting.jobs.resume(1)
    with pytest.raises(NoProfileError):
        recompute(setting, source_id)

    setting.profiles.set_enabled(setting.profile_id, True)
    setting.jobs.resume(1)
    job = setting.job()
    assert (job.state, job.profile_id, job.cost) == ("active", setting.profile_id, Decimal(0))


def test_recompute(setting: LlmSetting, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_PORTION", 2)
    source_id, other = setting.add(5), setting.add(1, name="M", enabled=False)
    job_id = recompute(setting, source_id, cap=Decimal(2), only="missing")
    job = setting.job(job_id)
    assert (job.kind, job.only, job.state, job.reason) == ("recompute", "missing", "active", None)
    assert (job.records, job.cap, job.created_by) == (5, Decimal(2), 1)

    with pytest.raises(JobOpenError) as caught:
        recompute(setting, source_id)
    assert caught.value.job_id == job_id
    one = recompute(setting, source_id, record_id=setting.record_ids(source_id)[0])
    assert setting.job(one).records == 1
    with pytest.raises(LlmOffError):
        recompute(setting, other)
    with pytest.raises(SourceNotFoundError):
        recompute(setting, 99)
    with pytest.raises(JobNotFoundError):
        setting.job(99)


def test_the_whole_source_takes_over_the_job_of_a_record(setting: LlmSetting) -> None:
    source_id, other = setting.add(3), setting.add(1, name="M")
    one = recompute(setting, source_id, record_id=1)
    elsewhere = recompute(setting, other, record_id=4)
    assert setting.job(one).kind == "record"
    setting.jobs.pause(one)
    again = recompute(setting, source_id, record_id=2)
    assert setting.job(one).state == "paused"  # it is about another record
    same = recompute(setting, source_id, record_id=1)
    assert setting.job(one).state == "stopped"

    whole = recompute(setting, source_id)
    assert [setting.job(it).state for it in (again, same, elsewhere)] == [
        *("stopped", "stopped", "active")
    ]
    assert (setting.job(whole).kind, setting.job(whole).waiting) == ("recompute", 3)
    assert total(setting, source_id, "waiting") == 3
    with pytest.raises(JobOpenError):
        recompute(setting, source_id)


def test_an_empty_source_is_done_at_once(setting: LlmSetting) -> None:
    source_id = setting.add(0)
    job = setting.job(recompute(setting, source_id))
    assert (job.state, job.records) == ("done", 0)
    assert job.finished_at is not None


def test_a_job_that_was_not_filled(setting: LlmSetting, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process ended in the middle: nothing was paid, so the job goes."""
    source_id = setting.add(3)
    monkeypatch.setattr(module, "_PORTION", 2)
    add, calls = module._add_tasks, []

    def broken(*given: Any) -> None:
        calls.append(given)
        if len(calls) == 2:
            raise KeyboardInterrupt
        add(*given)

    monkeypatch.setattr(module, "_add_tasks", broken)
    with pytest.raises(KeyboardInterrupt):
        recompute(setting, source_id)
    job = setting.job()
    assert (job.state, job.reason, job.records) == ("paused", "filling", 2)
    setting.jobs.resume(1)  # does nothing: only the one who fills it says when it begins
    assert setting.job().state == "paused"
    module.drop_unfilled(setting.database)
    assert setting.jobs.list(source_id) == []


def test_pause_go_on_and_stop(setting: LlmSetting) -> None:
    source_id = setting.add(2)
    recompute(setting, source_id, cap=Decimal(1))
    setting.jobs.pause(1)
    setting.jobs.pause(1)
    assert (setting.job().state, setting.job().reason) == ("paused", "user")
    with setting.database.write() as session:
        session.execute(update(LlmTask).values(attempts=2, limited=3, next_attempt=setting.time()))
        session.execute(update(LlmJob).values(cost=Decimal(1), calls=4))
    for cap in (None, Decimal(1), Decimal("0.5")):
        with pytest.raises(CapTooLowError):
            setting.jobs.resume(1, cap)
    setting.jobs.resume(1, Decimal(2))
    job = setting.job()
    assert (job.state, job.reason, job.cap) == ("active", None, Decimal(2))
    with setting.database.read() as session:
        tasks = session.scalars(select(LlmTask)).all()
        assert {(one.attempts, one.limited, one.next_attempt) for one in tasks} == {(0, 0, None)}

    # A page that was refused stays behind the others.
    setting.jobs.pause(1)
    with setting.database.write() as session:
        refused = {"attempts": 2, "error": "bad_request", "next_attempt": setting.time()}
        session.execute(update(LlmTask).where(LlmTask.record_id == 1).values(**refused))
    setting.jobs.resume(1)
    with setting.database.read() as session:
        first, second = session.scalars(select(LlmTask).order_by(LlmTask.record_id))
        assert (first.attempts, first.error, first.next_attempt) == (
            *(0, "bad_request", setting.time()),
        )
        assert second.next_attempt is None

    setting.jobs.resume(1, Decimal(3))  # while it works, only the cap changes
    assert (setting.job().state, setting.job().cap) == ("active", Decimal(3))
    setting.jobs.stop(1)
    job = setting.job()
    assert (job.state, job.waiting, job.finished_at) == ("stopped", 2, setting.time())
    for change in (setting.jobs.pause, setting.jobs.resume, setting.jobs.stop):
        change(1)
        assert setting.job().state == "stopped"
    for change in (setting.jobs.pause, setting.jobs.resume, setting.jobs.stop):
        with pytest.raises(JobNotFoundError):
            change(99)


def test_another_profile_before_the_first_call(setting: LlmSetting) -> None:
    source_id = setting.add(1)
    recompute(setting, source_id)
    data = ProfileData("Two", price_input=None, price_cached=None, price_output=None)
    other = setting.profiles.create(data, "key").id
    setting.set_source(source_id, llm_profile_id=other)
    setting.jobs.pause(1)
    setting.jobs.resume(1)
    assert (setting.job().profile_id, setting.job().cost) == (other, None)

    # After it the cost belongs to this one.
    with setting.database.write() as session:
        session.execute(update(LlmJob).values(calls=1))
    setting.set_source(source_id, llm_profile_id=setting.profile_id)
    setting.jobs.pause(1)
    setting.jobs.resume(1)
    assert setting.job().profile_id == other


def test_old_tasks_of_a_record_go(setting: LlmSetting) -> None:
    source_id = setting.add(2)
    first = recompute(setting, source_id)
    with setting.database.write() as session:
        session.execute(update(LlmTask).where(LlmTask.record_id == 1).values(state="failed"))
    setting.jobs.stop(first)
    recompute(setting, source_id)
    with setting.database.read() as session:
        assert set(session.scalars(select(LlmTask.job_id))) == {2}


def test_the_job_of_a_run_that_was_removed(setting: LlmSetting) -> None:
    source_id = setting.add(1)
    run_id = setting.read(source_id, content="Neu.")
    with setting.database.write() as session:
        session.delete(session.get_one(Run, run_id))
    assert setting.job().run_id is None


def test_the_profile_is_only_kept_by_open_jobs(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(1)
    recompute(setting, source_id)
    setting.jobs.stop(1)
    setting.profiles.remove(setting.profile_id)
    with setting.database.read() as session:
        assert session.scalars(select(LlmProfile)).all() == []
    assert (setting.job().profile_id, setting.job().profile_name) == (None, None)


@pytest.fixture
def llm(setting: LlmSetting) -> FakeLlm:
    return setting.fake


def test_a_cap_counts_only_for_the_one_that_was_seen(setting: LlmSetting) -> None:
    recompute(setting, setting.add(2), cap=Decimal(1))
    with setting.database.write() as session:
        session.execute(update(LlmJob).values(state="paused", reason="cap"))
    mark = setting.job().cap_mark
    assert mark
    for seen in ("", "7"):
        with pytest.raises(CapChangedError):
            setting.jobs.resume(1, Decimal(2), seen=seen)
    assert (setting.job().state, setting.job().cap) == ("paused", Decimal(1))
    setting.jobs.resume(1, Decimal(2), seen=mark)
    setting.jobs.resume(1, Decimal(2), seen=mark)  # two clicks
    with pytest.raises(CapChangedError):
        setting.jobs.resume(1, Decimal(3), seen=mark)
    setting.jobs.pause(1)  # by a user: nobody was asked for another cap
    assert setting.job().cap_mark == ""
    with pytest.raises(CapChangedError):
        setting.jobs.resume(1, Decimal(3), seen="")
    assert (setting.job().state, setting.job().cap) == ("paused", Decimal(2))

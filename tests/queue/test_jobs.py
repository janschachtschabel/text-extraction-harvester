"""When a job is given up, and what the calls say about a worker."""

from datetime import UTC, datetime, timedelta

import pytest

from harvester.queue.health import Health
from harvester.queue.jobs import Job, JobBook
from harvester.queue.ledger import LOST, UNREADABLE, OpenJob

START = datetime(2026, 12, 24, tzinfo=UTC)
MINUTE = 60


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


@pytest.fixture
def book() -> JobBook:
    book = JobBook()
    book.track(OpenJob(1, "job", {0: "https://example.org/"}), START, at(2))
    return book


@pytest.fixture
def job(book: JobBook) -> Job:
    return book.jobs[1]


@pytest.mark.parametrize(("running", "error"), [(True, LOST), (False, None)])
def test_a_job_without_progress_gets_a_last_look(
    book: JobBook, job: Job, running: bool, error: object
) -> None:
    job.running, job.read_at, job.poll_at = running, at(14 * MINUTE), at(20 * MINUTE)
    assert book.overdue(at(15 * MINUTE - 1), at(0)) is None
    assert job.poll_at == at(20 * MINUTE)

    assert book.overdue(at(15 * MINUTE), at(0)) is None
    assert job.poll_at == at(15 * MINUTE)  # now
    job.poll_at = at(15 * MINUTE + 2)  # that poll is on its way or has failed
    assert book.overdue(at(15 * MINUTE + 1), at(0)) is None
    assert job.poll_at == at(15 * MINUTE + 2)

    job.read_at = at(15 * MINUTE + 3)
    assert book.overdue(at(15 * MINUTE + 3), at(0)) == (1, error)


def test_progress_and_a_hold_move_the_end(book: JobBook, job: Job) -> None:
    book.progress(job, at(60))
    book.hold(timedelta(seconds=600))
    job.read_at = at(60 + 600 + 15 * MINUTE - 1)

    assert book.overdue(at(60 + 600 + 15 * MINUTE - 1), at(0)) is None
    assert book.next_limits(at(100)) == [at(60 + 600 + 15 * MINUTE)]


def test_a_job_that_cannot_be_read(book: JobBook, job: Job) -> None:
    for second in (0, 30, 61):
        book.was_not_read(job, at(second))

    assert book.overdue(at(62), at(50)) is None  # was the worker down at the last call?
    assert book.overdue(at(62), at(62)) == (1, UNREADABLE)
    book.worker_is_back()  # it was
    assert book.overdue(at(62), at(62)) is None


def test_two_failed_calls_are_too_few(book: JobBook, job: Job) -> None:
    for second in (0, 300):
        book.was_not_read(job, at(second))

    assert book.overdue(at(301), at(301)) is None


def test_what_holds_a_slot_is_deleted_first(book: JobBook) -> None:
    book.delete(9, "done", open=False)
    book.close(1)

    assert book.closing == 1
    first = book.next_deletion
    assert first
    assert first.job_id == "job"
    for _ in range(3):
        book.not_deleted(first)
    assert (book.closing, book.all_ids()) == (0, ["done"])


def test_only_a_check_finds_a_worker_down() -> None:
    health = Health(START)
    for _ in range(9):
        health.doubt(at(0), "unreachable")
    assert (health.failures, health.down_since) == (2, None)

    assert health.check_failed(at(5), "unreachable")
    assert (health.down_since, health.give_up_at) == (at(5), at(65))
    assert health.answered(at(10))
    assert not health.answered(at(11))
    assert health.check_failed(at(20), "unauthorized")


def test_a_check_is_spared_while_polls_go_well() -> None:
    health, minute = Health(START), timedelta(seconds=60)
    health.was_checked(at(0))
    assert not health.is_proven(at(60), minute)
    health.was_read(at(50))
    assert health.is_proven(at(60), minute)
    assert not health.is_proven(at(110), minute)

    health.was_read(at(599))
    assert health.is_proven(at(599), minute)
    assert not health.is_proven(at(600), minute)  # what it can do may have changed

    health.was_checked(at(600))
    health.doubt(at(601), "forbidden")
    assert not health.is_proven(at(602), minute)
    assert health.check_at <= at(601)


def test_holds_do_not_add_up() -> None:
    health = Health(START)

    assert health.hold(at(0), 60) == timedelta(seconds=60)
    assert health.hold(at(1), 60) == timedelta(seconds=1)
    assert health.hold(at(2), 10) == timedelta(0)
    assert health.held(at(60))
    assert not health.held(at(61))


def test_five_unreadable_jobs_in_a_row() -> None:
    health = Health(START)
    for _ in range(4):
        assert not health.job_unreadable(START)
    assert not health.job_read()  # a good one between
    for _ in range(4):
        assert not health.job_unreadable(START)
    assert health.batch_at(START) == START
    assert health.job_unreadable(START)
    assert health.distrusted
    assert health.batch_at(START) == START + timedelta(minutes=5)
    health.try_now(START)
    assert health.distrusted
    assert health.batch_at(START) == START
    assert health.job_read()
    assert not health.distrusted
    for _ in range(5):
        health.job_unreadable(START)
    health.is_another()
    assert not health.distrusted

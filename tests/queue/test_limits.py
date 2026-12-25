"""The rates: pages per website and IP group, requests per worker."""

from datetime import UTC, datetime, timedelta

import pytest

from harvester.queue.limits import RateBook, RequestBudget, SiteLimit

START = datetime(2026, 12, 24, tzinfo=UTC)
LIMIT = SiteLimit(pages_per_minute=60, pages_at_once=8)
SITE = ("example.org", "group")


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


@pytest.mark.parametrize(("per_minute", "burst"), [(60, 10), (600, 100), (6, 1), (1, 1), (15, 2.5)])
def test_a_bucket_holds_ten_seconds_worth(per_minute: int, burst: float) -> None:
    limit = SiteLimit(per_minute, 8)
    assert limit.burst == burst
    assert RateBook().tokens(SITE, limit, START) == burst


def test_a_bucket_empties_and_fills() -> None:
    book = RateBook()
    for _ in range(10):
        book.take(SITE, LIMIT, at(0))

    assert book.tokens(SITE, LIMIT, at(0)) == 0
    assert book.next_token(SITE, LIMIT, at(0)) == at(1)
    assert book.tokens(SITE, LIMIT, at(3)) == pytest.approx(3)
    assert book.next_token(SITE, LIMIT, at(3)) == at(3)
    assert book.tokens(SITE, LIMIT, at(500)) == 10
    assert book.tokens(("example.org", "other"), LIMIT, at(0)) == 10
    assert book.last_sent(SITE) == at(0)
    assert book.last_sent(("example.org", "other")) is None


def test_no_minute_has_more_than_the_limit_and_one_bucket() -> None:
    book, sent = RateBook(), []
    for tenth in range(3000):
        moment = at(tenth / 10)
        while book.tokens(SITE, LIMIT, moment) >= 1:
            book.take(SITE, LIMIT, moment)
            sent.append(moment)

    assert len(sent) == pytest.approx(300 + 10, abs=1)
    for first in sent:
        assert sum(first <= one < first + timedelta(seconds=60) for one in sent) <= 70


def test_a_stricter_limit_counts_at_once() -> None:
    book = RateBook()
    book.take(SITE, LIMIT, at(0))

    strict = SiteLimit(6, 1)
    assert book.tokens(SITE, strict, at(0)) == 1
    book.take(SITE, strict, at(0))
    assert book.next_token(SITE, strict, at(0)) == at(10)


def test_the_book_is_rebuilt_from_what_was_sent() -> None:
    before, after = RateBook(), RateBook()
    sent = [(SITE, LIMIT, at(second)) for second in (0, 0, 0, 1, 2, 5, 5, 5, 5, 5, 5, 5)]
    for entry in sent:
        before.take(*entry)

    after.replay(reversed(sent))

    assert after.tokens(SITE, LIMIT, at(6)) == before.tokens(SITE, LIMIT, at(6)) < 5
    assert after.last_sent(SITE) == at(5)


def test_old_buckets_are_dropped() -> None:
    book = RateBook()
    book.take(("old", "group"), LIMIT, at(0))
    book.take(SITE, LIMIT, at(7000))

    book.prune(at(7200))

    assert len(book) == 1


def test_requests_stay_below_seventy_percent() -> None:
    budget = RequestBudget()
    budget.per_minute = 10
    for second in range(7):
        assert budget.free_at(at(second)) == at(second)
        budget.take(at(second))

    assert budget.free_at(at(7)) == at(60)
    assert budget.free_at(at(60)) == at(60)
    budget.take(at(60))
    assert budget.free_at(at(60.5)) == at(61)


@pytest.mark.parametrize(
    ("per_minute", "jobs", "seconds"),
    [(None, 4, 2), (600, 4, 2), (60, 4, 60 * 4 / 21), (10, 1, 60 / 3.5), (1, 1, 120)],
)
def test_polls_slow_down(per_minute: int | None, jobs: int, seconds: float) -> None:
    budget = RequestBudget()
    budget.per_minute = per_minute

    assert budget.poll_seconds(jobs) == pytest.approx(seconds)


def test_without_a_limit_every_request_is_free() -> None:
    budget = RequestBudget()
    for _ in range(1000):
        budget.take(START)

    assert budget.free_at(START) == START


def test_requests_that_are_kept_for_batches() -> None:
    budget = RequestBudget()
    assert budget.free(START) is None
    budget.per_minute = 5
    budget.take(START)
    assert budget.free(START) == 2

    budget.kept = 1
    assert budget.may_take(START)
    budget.kept = 2
    assert not budget.may_take(START)


@pytest.mark.parametrize(("per_minute", "seconds"), [(None, 60), (60, 60), (5, 80), (1, 240)])
def test_checks_leave_requests_for_the_rest(per_minute: int | None, seconds: float) -> None:
    budget = RequestBudget()
    budget.per_minute = per_minute

    assert budget.check_seconds() == pytest.approx(seconds)


def test_a_small_batch_waits_as_long_as_its_requests_take_to_be_allowed_again() -> None:
    budget = RequestBudget()
    assert budget.fill_seconds() == 0  # no limit, nothing to save
    budget.per_minute = 60
    assert budget.fill_seconds() == pytest.approx(60 * 5 / 42)
    budget.per_minute = 5
    assert budget.fill_seconds() == 10  # a few seconds, however little the worker allows


def test_a_bucket_fills_after_the_clock_was_set_back() -> None:
    book = RateBook()
    for _ in range(10):
        book.take(SITE, LIMIT, at(3600))

    assert book.tokens(SITE, LIMIT, at(0)) == 0  # not at once
    assert book.tokens(SITE, LIMIT, at(3)) == pytest.approx(3)

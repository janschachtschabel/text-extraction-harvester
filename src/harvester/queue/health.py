"""What the calls to a worker say about it. No calls, no clock.

Only the check, which asks ``/v1/info``, judges the worker: after three failed calls in a row it is
unreachable, any other failure counts at once. Another call that fails may have its own reason, so
it only brings the next check forward.

One thing a check cannot see: a worker that answers it, but whose jobs all come back unreadable.
After five of them in a row the worker is distrusted. Every five minutes it gets a single page,
until one of its jobs brings a result again.
"""

from datetime import datetime, timedelta
from typing import Final

from harvester.workers.errors import WorkerProblem

CHECK_AGAIN: Final = timedelta(seconds=5)  # after a first failure
FAILURES: Final = 3  # calls in a row until a worker is unreachable
GIVE_UP: Final = timedelta(seconds=60)  # that a worker is down, until the pages go back
INFO_KEEPS: Final = timedelta(minutes=10)  # what the worker said of itself, while polls go well
LIMITED: Final = 60.0  # seconds, when a 429 names no time
UNREADABLE_JOBS: Final = 5  # in a row until a worker is distrusted
TRY_AGAIN: Final = timedelta(minutes=5)  # with one page, while it is distrusted
_FIRST_BACKOFF: Final = 15.0  # seconds without a new batch after one was not taken; doubled
_LONGEST_BACKOFF: Final = 900.0


class Health:
    def __init__(self, now: datetime) -> None:
        self.check_at = now
        self.failures = 0  # calls in a row without an answer
        self.held_until: datetime | None = None  # the worker asked for a pause
        self.down_since: datetime | None = None  # as a check has shown
        self.good_at: datetime | None = None  # the last good answer
        self._refusals = 0  # batches in a row that were not taken
        self._batch_after: datetime | None = None
        self._unreadable = 0  # jobs in a row
        self._trial_at: datetime | None = None  # when a distrusted worker gets its next page
        self._read_at: datetime | None = None  # the last good poll
        self._info_at: datetime | None = None  # the last good check

    @property
    def checked_at(self) -> datetime | None:
        """The last good check; None also after a call that failed."""
        return self._info_at

    @property
    def fine(self) -> bool:
        return not self.failures and self.down_since is None

    @property
    def give_up_at(self) -> datetime | None:
        """When the pages of the jobs go back, because the worker is down."""
        return None if self.down_since is None else self.down_since + GIVE_UP

    def held(self, now: datetime) -> bool:
        return self.held_until is not None and self.held_until > now

    def is_proven(self, now: datetime, every: timedelta) -> bool:
        """Whether good polls have shown already what a check would. A worker that allows few
        requests needs them for the polls."""
        return (
            self.fine
            and self._read_at is not None
            and self._read_at > now - every
            and self._info_at is not None
            and self._info_at > now - INFO_KEEPS
        )

    def is_another(self) -> None:
        """The address or the key has changed."""
        self.failures = self._refusals = 0
        self.held_until = self._info_at = self._batch_after = None
        self.job_read()

    # Its jobs

    @property
    def distrusted(self) -> bool:
        return self._trial_at is not None

    def job_unreadable(self, now: datetime) -> bool:
        """A job was given up because it could not be read; returns whether the worker is
        distrusted now."""
        self._unreadable += 1
        if self.distrusted or self._unreadable >= UNREADABLE_JOBS:
            self._trial_at = now + TRY_AGAIN
        return self.distrusted

    def job_lost(self, now: datetime) -> None:
        """A job ended without a result; for a distrusted worker that was its trial."""
        if self.distrusted:
            self._trial_at = now + TRY_AGAIN

    def job_read(self) -> bool:
        """A job brought a result; returns whether the worker was distrusted before."""
        was_distrusted = self.distrusted
        self._unreadable, self._trial_at = 0, None
        return was_distrusted

    def try_now(self, now: datetime) -> None:
        """Distrust the worker, but let it show at once what it can do."""
        self._trial_at = now

    # Its answers

    def answered(self, now: datetime) -> bool:
        """A good answer; returns whether the worker was down before."""
        was_down = self.down_since is not None
        self.failures, self.down_since, self.good_at = 0, None, now
        return was_down

    def was_read(self, now: datetime) -> None:
        self._read_at = now

    def was_checked(self, now: datetime) -> None:
        self._info_at = now

    def is_down(self, now: datetime) -> None:
        self.down_since = self.down_since or now

    def check_failed(self, now: datetime, problem: WorkerProblem | None) -> bool:
        """Returns whether that settles that the worker is down."""
        if problem == "unreachable":
            self.failures += 1
            if self.failures < FAILURES:
                self.check_at = min(self.check_at, now + CHECK_AGAIN)
                return False
        self.is_down(now)
        return True

    def doubt(self, now: datetime, problem: WorkerProblem) -> None:
        """Another call failed: let a check find out."""
        if self.down_since is not None:
            return
        self._info_at = None  # a real check, whatever the polls say
        if problem == "unreachable":
            self.failures = min(self.failures + 1, FAILURES - 1)
            now += CHECK_AGAIN
        self.check_at = min(self.check_at, now)

    def batch_at(self, now: datetime) -> datetime:
        """When a batch may go out."""
        return max(now, self.held_until or now, self._batch_after or now, self._trial_at or now)

    def batch_taken(self) -> None:
        self._refusals, self._batch_after = 0, None

    def batch_not_taken(self, now: datetime) -> None:
        seconds = min(_FIRST_BACKOFF * 2 ** min(self._refusals, 10), _LONGEST_BACKOFF)
        self._refusals += 1
        self._batch_after = now + timedelta(seconds=seconds)

    def hold(self, now: datetime, seconds: float | None) -> timedelta:
        """The worker asks for a pause; returns by how much that lengthens the present one."""
        before = max(self.held_until or now, now)
        until = now + timedelta(seconds=LIMITED if seconds is None else max(seconds, 1.0))
        self.held_until = self.check_at = max(before, until)
        return self.held_until - before

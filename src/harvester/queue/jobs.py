"""What a loop remembers of the jobs at its worker, and when it gives one up. No calls, no clock.

**A job that cannot be read.** Its calls fail while the worker answers others: a page in it makes
the worker or its answer break. After a minute only this job is given up. Its pages count an
attempt, and the queue sends each of them alone from then on, so the bad one ends by itself.

**A job without progress** is given up after 15 minutes, once a last look has shown nothing new.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from harvester.queue.ledger import LOST, UNREADABLE, OpenJob
from harvester.workers.client import JobPage, PageError, PageResult

STALLED: Final = timedelta(minutes=15)
UNREADABLE_FOR: Final = timedelta(seconds=60)
_FAILED_CALLS: Final = 3  # at least, however few requests the worker allows
_POLL_AGAIN: Final = 10.0  # seconds after a failed poll at most
_MAX_DELETIONS: Final = 200
_DELETE_TRIES: Final = 3


@dataclass
class Job:
    row_id: int
    job_id: str
    pages: dict[int, str]  # without a result yet: index and address
    poll_at: datetime
    progress_at: datetime
    running: bool = False
    offset: int | None = None  # where the last poll had to stop
    ended: bool = False  # already at the first part of the present poll
    read_at: datetime | None = None  # the end of the last good poll
    last_look: bool = False  # it is polled once more before it is given up
    not_kept: bool = False  # it had a result that could not be stored, since the disk was full
    failures: int = 0  # polls in a row
    failing_since: datetime | None = None
    failed_at: datetime | None = None


@dataclass
class Deletion:
    """A job that the worker still has to delete. ``open``: it may still take up a slot there."""

    row_id: int
    job_id: str
    open: bool
    tries: int = 0


class JobBook:
    def __init__(self) -> None:
        self.jobs: dict[int, Job] = {}
        self._deletions: deque[Deletion] = deque(maxlen=_MAX_DELETIONS)

    def track(self, job: OpenJob, now: datetime, first_poll: datetime) -> None:
        self.jobs[job.row_id] = Job(job.row_id, job.job_id, job.pages, first_poll, now)

    def close(self, row_id: int, *, delete: bool = True, open: bool = True) -> None:
        """The job is over for the queue; ``delete`` it at the worker when there is time."""
        job = self.jobs.pop(row_id, None)
        if job is not None and delete:
            self.delete(row_id, job.job_id, open=open)

    # Polls

    def due(self, now: datetime) -> int:
        return sum(job.poll_at <= now for job in self.jobs.values())

    @property
    def next(self) -> Job | None:
        """The job to poll next."""
        return min(self.jobs.values(), key=lambda one: one.poll_at, default=None)

    @property
    def troubled(self) -> bool:
        return any(job.failures for job in self.jobs.values())

    def was_read(self, job: Job) -> None:
        job.failures, job.failing_since, job.failed_at = 0, None, None

    def was_not_read(self, job: Job, now: datetime) -> None:
        again = min(2.0 * 2 ** min(job.failures, 10), _POLL_AGAIN)
        job.poll_at = max(job.poll_at, now + timedelta(seconds=again))
        job.failures += 1
        job.failing_since = job.failing_since or now
        job.failed_at = now

    def progress(self, job: Job, now: datetime) -> None:
        job.progress_at, job.last_look = now, False

    def hold(self, time: timedelta) -> None:
        """Nobody may ask the worker for so long, and that is no fault of the jobs."""
        for job in self.jobs.values():
            job.progress_at += time

    def worker_is_back(self) -> None:
        """The failures so far were those of the worker."""
        for job in self.jobs.values():
            self.was_read(job)

    # Giving up

    def overdue(
        self, now: datetime, good_at: datetime | None
    ) -> tuple[int, PageError | None] | None:
        """The row of a job to give up now, and the error that its pages get; without one they do
        not count an attempt. ``good_at``: the last good answer of the worker to any call."""
        for job in self.jobs.values():
            if not job.pages:  # cancelled while the harvester was off
                return job.row_id, None
            if (
                job.failing_since is not None
                and job.failed_at is not None
                and job.failures >= _FAILED_CALLS
                and now >= job.failing_since + UNREADABLE_FOR
                and good_at is not None
                and good_at >= job.failed_at
            ):
                return job.row_id, UNREADABLE
            stalled_at = job.progress_at + STALLED
            if now < stalled_at:
                continue
            if job.read_at is not None and job.read_at >= stalled_at:
                # Without a page begun, the worker is only busy with others.
                return job.row_id, LOST if job.running else None
            if not job.last_look:
                job.last_look, job.poll_at = True, min(job.poll_at, now)
        return None

    def next_limits(self, now: datetime) -> list[datetime]:
        """When ``overdue`` may have another answer without a call in between."""
        limits = [job.progress_at + STALLED for job in self.jobs.values()]
        limits += [
            job.failing_since + UNREADABLE_FOR for job in self.jobs.values() if job.failing_since
        ]
        return [one for one in limits if one > now]

    # Deletions

    def delete(self, row_id: int, job_id: str, *, open: bool) -> None:
        self._deletions.append(Deletion(row_id, job_id, open))

    @property
    def closing(self) -> int:
        """The closed jobs that may still take up a slot at the worker."""
        return sum(one.open for one in self._deletions)

    @property
    def next_deletion(self) -> Deletion | None:
        """Those that take up a slot come first."""
        return min(self._deletions, key=lambda one: not one.open, default=None)

    def deleted(self, deletion: Deletion) -> None:
        if deletion in self._deletions:
            self._deletions.remove(deletion)

    def not_deleted(self, deletion: Deletion) -> None:
        """Try again, but not for ever: the worker drops old jobs by itself."""
        deletion.tries += 1
        if deletion.tries >= _DELETE_TRIES:
            self.deleted(deletion)

    def all_ids(self) -> list[str]:
        """Every job that the worker may have."""
        return [
            *(job.job_id for job in self.jobs.values()),
            *(one.job_id for one in self._deletions),
        ]


def new_results(job: Job, page: JobPage) -> tuple[list[tuple[int, PageResult]], int]:
    """The results that are new, and the number of strange items. What does not belong to the job
    is the worker's mistake: it is left out, and the page counts as lost when the job ends."""
    results: list[tuple[int, PageResult]] = []
    strange = 0
    for item in page.items:
        if item.index not in job.pages:
            strange += item.index < 0 or item.index >= page.progress.total
        elif item.url not in (None, job.pages[item.index]):
            strange += 1
        elif item.result is not None:
            results.append((item.index, item.result))
    return results, strange

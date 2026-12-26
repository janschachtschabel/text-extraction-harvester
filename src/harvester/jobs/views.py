"""What a job looks like, whatever its kind. The rows of the kinds stay where they are; this puts
them into the same words."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from harvester.jobs.kinds import JobKind
from harvester.llm.errors import PauseReason
from harvester.llm.jobs import JobView as LlmJobView
from harvester.queue.store import RunView
from harvester.selection.progress import Step
from harvester.selection.service import JudgementReason, JudgementState
from harvester.sources.discovery import DiscoveryStage, DiscoveryView, DiscoveryWait
from harvester.updates.service import OPEN as OPEN_UPDATE
from harvester.updates.service import UpdateView, UpdateWait

type JobState = Literal["waiting", "running", "paused", "finished", "failed", "cancelled"]
# The texts are those of `wait.`; those of an update that has not begun `update_waits.`; and why a
# language model is paused has those of `llm_words`.
type JobWait = DiscoveryWait | UpdateWait | PauseReason
# Where an update is, or a search, or a judgement.
type JobStep = Literal["finding", "judging", "reading", "describing"] | DiscoveryStage | Step


@dataclass(frozen=True)
class Job:
    kind: JobKind
    id: int  # among those of its kind
    source_id: int | None  # None: the source of this reading was removed
    source_name: str  # then as it was called
    state: JobState
    # A search counts the pages that it has found. An update counts as the step does that it is at,
    # and at its end the pages that it was about. The others count what is done with.
    done: int
    total: int | None  # None: nobody knows, or it says nothing
    worker_ids: tuple[int, ...]  # that work for it now; of a search that is over, the one that did
    waits: JobWait | None  # why nothing goes on
    begun_at: datetime
    finished_at: datetime | None  # None: it is not over
    created_by: int | None
    can_pause: bool
    can_resume: bool
    can_stop: bool
    step: JobStep | None = None
    error_code: str | None = None  # why it has failed, by its kind
    run_id: int | None = None  # whose single pages can be shown
    # With errors, the time that is left, and which website has asked for a pause until when. Not
    # of an update whose reading is over.
    run: RunView | None = None
    chosen_workers: tuple[int, ...] | None = None  # that its source allows; None: all


@dataclass(frozen=True)
class JobPage:
    items: Sequence[Job]
    total: int
    page: int  # from 1
    pages: int  # at least 1
    open: int  # how many of the total are not over
    ended_until: datetime | None = None  # when the last of the others has ended

    @property
    def ended(self) -> int:
        return self.total - self.open


@dataclass(frozen=True)
class Source:
    """What a job tells of its source."""

    id: int | None
    name: str
    chosen_workers: tuple[int, ...] | None


@dataclass(frozen=True)
class Judging:
    """A judgement without what it has learned, which can be large."""

    id: int
    source_id: int
    state: JudgementState
    reason: JudgementReason | None
    step: Step
    done: int
    total: int
    waits: bool  # for its turn
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None


def of_search(view: DiscoveryView, source: Source) -> Job:
    is_open = view.state in ("waiting", "running")
    return Job(
        kind="search",
        id=view.id,
        source_id=source.id,
        source_name=source.name,
        state=view.state,
        done=view.found,
        total=None,
        worker_ids=() if view.worker_id is None else (view.worker_id,),
        waits=view.waits,
        begun_at=view.created_at,
        finished_at=view.finished_at,
        created_by=view.created_by,
        can_pause=False,
        can_resume=False,
        can_stop=is_open,
        step=view.stage,
        error_code=view.error_code,
        chosen_workers=source.chosen_workers,
    )


def of_run(view: RunView, source: Source, worker_ids: Sequence[int]) -> Job:
    state: JobState
    if view.state == "active":
        state = "running" if view.waits is None else "waiting"
    else:
        state = view.state
    return Job(
        kind="reading",
        id=view.id,
        source_id=source.id,
        source_name=source.name,
        state=state,
        done=view.total - view.open - view.counts["cancelled"],
        total=view.total,
        worker_ids=tuple(worker_ids),
        waits=view.waits,
        begun_at=view.created_at,
        finished_at=view.finished_at,
        created_by=view.created_by,
        can_pause=view.state == "active",
        can_resume=view.state == "paused",
        can_stop=view.state in ("active", "paused"),
        run_id=view.id,
        run=view,
        chosen_workers=source.chosen_workers,
    )


def of_judgement(view: Judging, source: Source) -> Job:
    state: JobState
    match view.state:
        case "waiting" | "judging":
            state = "waiting" if view.step == "waiting" or view.waits else "running"
        case "done":
            state = "finished"
        case _:
            state = view.state
    return Job(
        kind="choosing",
        id=view.id,
        source_id=source.id,
        source_name=source.name,
        state=state,
        done=view.done,
        total=view.total or None,
        worker_ids=(),
        waits=None,  # ``step`` says it: a search is open, or the pages of others go first
        begun_at=view.created_at,
        finished_at=view.finished_at,
        created_by=view.created_by,
        can_pause=False,
        can_resume=False,
        can_stop=view.state in ("waiting", "judging"),
        step=view.step,
        error_code=view.reason,
        chosen_workers=source.chosen_workers,
    )


def of_llm_job(view: LlmJobView, source: Source, run: RunView | None = None) -> Job:
    """``run``: the reading whose pages it is asked about. Then its pages are the total, since the
    records of the job grow with each of them."""
    done, total = view.records - view.waiting, view.records
    if run is not None:
        done, total = max(run.total - run.open - view.waiting, 0), run.total
    is_filling = view.reason == "filling"
    state: JobState
    match view.state:
        case "active":
            state = "running"
        case "paused":
            state = "waiting" if is_filling else "paused"
        case "stopped":
            state = "cancelled"
        case _:
            state = "finished"
    return Job(
        kind="describing",
        id=view.id,
        source_id=source.id,
        source_name=source.name,
        state=state,
        done=done,
        total=total,
        worker_ids=(),
        waits=view.reason,
        begun_at=view.created_at,
        finished_at=view.finished_at,
        created_by=view.created_by,
        can_pause=view.state == "active",
        # With the same limit it would only stop again; that is raised at the source.
        can_resume=view.state == "paused" and not is_filling and view.reason != "cap",
        can_stop=view.state in ("active", "paused"),
        chosen_workers=source.chosen_workers,
    )


def of_update(view: UpdateView, source: Source, part: Job | None) -> Job:
    """``part``: the job of the step that the update is at."""
    is_open = view.state in OPEN_UPDATE
    done, total = 0, None
    if not is_open:
        figures = view.figures
        done = figures.new + figures.changed + figures.unchanged + figures.failed
    elif part is not None:
        done, total = part.done, part.total
    state: JobState
    match view.state:
        case "waiting":
            state = "waiting"
        case "finding" | "reading" | "describing":
            # A step that is over gives way to the next one in a moment.
            state = part.state if part is not None and part.finished_at is None else "running"
        case "done":
            state = "finished"
        case _:
            state = view.state
    step: JobStep | None = None
    if view.state in ("finding", "reading", "describing"):
        step = "judging" if view.is_judging else view.state
    reads = part is not None and view.state == "reading"
    return Job(
        kind="update",
        id=view.id,
        source_id=source.id,
        source_name=source.name,
        state=state,
        done=done,
        total=total,
        worker_ids=() if part is None else part.worker_ids,
        waits=view.waits if part is None else part.waits,
        begun_at=view.created_at,
        finished_at=view.finished_at,
        created_by=view.created_by,
        # Only the reading: without the language model the update would end and leave it behind.
        can_pause=reads and part is not None and part.can_pause,
        can_resume=reads and part is not None and part.can_resume,
        can_stop=is_open,
        step=step,
        error_code=view.error_code,
        run_id=view.run_id,
        run=None if part is None else part.run,
        chosen_workers=source.chosen_workers,
    )

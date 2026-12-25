"""What users see and steer: runs with their counters, tasks, figures per worker.

All methods use the database and block, so async code calls them in a thread. After a change that
sends or stops pages, call ``Dispatcher.wake()``; without it the change counts a little later.
"""

import math
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Literal, Protocol, cast
from urllib.parse import urlsplit

import structlog
from sqlalchemy import Select, case, delete, exists, func, insert, select, update
from sqlalchemy.orm import Session

from harvester.db import Database, in_address
from harvester.disk import HasRoom
from harvester.queue.models import Run, SitePause, Task
from harvester.sources.errors import SourceBusyError, SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.workers.client import MAX_URL_LENGTH, ExtractOptions, PageResult
from harvester.workers.models import Worker

type RunState = Literal["active", "paused", "finished", "cancelled"]
type TaskState = Literal["queued", "sent", "done", "partial", "failed", "cancelled"]
# Why an active run with waiting pages has none in work.
type WaitReason = Literal[
    "no_worker",  # none is registered or switched on
    # None of those that the source has chosen can do it now, but another one could, or they are
    # all removed or switched off
    "no_chosen_worker",
    "no_contract_worker",  # none that is on has an admin key and unblock mode
    "no_browser_worker",  # the pages need a browser, and none that could do the rest has one
    "no_search_worker",  # none that is on can search the web; only for single calls
    "no_ready_worker",  # all that could do it are limited, faulty or unreachable
    "disk_full",  # nothing is read that could not be kept
    # No page may go out yet, and the first one that may
    "sites_paused",  # waits because its website asked for a pause
    "retry_wait",  # waits for its next attempt
]

TASK_STATES: Final[tuple[TaskState, ...]] = (
    "queued",
    "sent",
    "done",
    "partial",
    "failed",
    "cancelled",
)
PAGE_SIZE: Final = 50
INVALID_URL: Final = "invalid_url"  # such a page fails at once and cannot be tried again
PAGE_GONE: Final = "page_gone"  # the website has said 404 or 410
FINAL_ERRORS: Final = (INVALID_URL, PAGE_GONE)  # another attempt at all pages leaves these out
UNREADABLE_ANSWER: Final = "unreadable_answer"  # a page that waits with it is sent alone
_CHUNK: Final = 5000
_RATE_MINUTES: Final = 10
_LEAST_PAGES: Final = 5  # of a run in this time, before they tell how fast it is
_LEAST_SECONDS: Final = 20
_LAST_TASKS: Final = 200

_log = structlog.get_logger(__name__)


class ResultHandler(Protocol):
    """Stores what was read. It is called in the transaction that finishes a task (state
    ``done``, ``partial`` or ``failed``), at most once for each finish, and its changes are
    committed with it. When a page was lost for good without an answer, ``result`` is a failure
    without data. If it raises, its changes are undone and the page counts as failed. It may
    itself set the task to ``failed``, with a code, when it cannot use what was read."""

    def __call__(self, session: Session, task: Task, result: PageResult) -> None: ...


def ignore_result(session: Session, task: Task, result: PageResult) -> None:
    """The handler that does nothing."""


class RunNotFoundError(Exception):
    """There is no such run."""

    def __init__(self) -> None:
        super().__init__("no such run")


@dataclass(frozen=True)
class RunView:
    id: int
    title: str
    kind: str
    state: RunState
    contract: bool
    pages_per_minute: int
    pages_at_once: int
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None
    source_id: int | None
    counts: dict[TaskState, int]  # every state is there
    errors: dict[str, int]  # the failed pages by error code, most frequent first
    is_cleaned_up: bool  # its pages were removed; only these figures are left
    waits: WaitReason | None
    # With the last two reasons: when the first paused website goes on (after its pause and the
    # wait of its first page), this website, and the first attempt at another.
    paused_until: datetime | None = None
    paused_host: str | None = None
    paused_url: str | None = None  # the page that this website has refused; None: not known
    next_retry_at: datetime | None = None
    minutes_left: int | None = None  # about; None: it is not reading, or nobody can say yet

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def open(self) -> int:
        return self.counts["queued"] + self.counts["sent"]

    @property
    def retryable(self) -> int:
        """The failed pages for which another attempt makes sense."""
        if self.is_cleaned_up:
            return 0
        return self.counts["failed"] - sum(self.errors.get(one, 0) for one in FINAL_ERRORS)


@dataclass(frozen=True)
class _Wait:
    """As in `RunView`."""

    reason: WaitReason | None = None
    paused_until: datetime | None = None
    paused_host: str | None = None
    paused_url: str | None = None
    next_retry_at: datetime | None = None


@dataclass(frozen=True)
class TaskFilter:
    """Which tasks to list; None: any."""

    source_id: int | None = None
    run_id: int | None = None
    worker_id: int | None = None
    state: TaskState | None = None
    error_code: str | None = None
    text: str | None = None  # somewhere in the address


@dataclass(frozen=True)
class TaskView:
    id: int
    run_id: int
    run_title: str
    run_state: RunState
    position: int
    url: str
    host: str
    state: TaskState
    attempts: int
    not_before: datetime | None
    worker_id: int | None
    error_code: str | None  # of the last attempt, also while the page waits for the next one
    error_message: str | None
    upstream_status: int | None
    mode_used: str | None
    sent_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class TaskPage:
    items: Sequence[TaskView]
    total: int
    page: int  # from 1
    pages: int  # at least 1


@dataclass(frozen=True)
class WorkerStats:
    in_work: int = 0
    finished_today: int = 0  # since midnight, UTC
    pages_per_minute: float = 0.0  # over the last 10 minutes
    average_seconds: float | None = None  # from sending to the result, of the last 200 pages
    error_share: float | None = None  # failed ones among the last 200 pages, 0 to 1
    last_error: str | None = None  # the code of the last failure among them
    last_error_at: datetime | None = field(default=None)


def site_of(url: str) -> str | None:
    """The website of an address that a worker can read, else None: its host without ``www.``,
    since one website often has both names, and its rate and its pauses hold for both."""
    if len(url) > MAX_URL_LENGTH or not url.isprintable():
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    bare = host.removeprefix("www.")
    return bare if "." in bare else host  # www.de is a website of its own


def finish_idle_runs(session: Session, run_ids: Collection[int], now: datetime) -> None:
    """End those of the runs that have no page left to read."""
    session.flush()
    rest = exists().where(Task.run_id == Run.id, Task.state.in_(("queued", "sent")))
    ended = session.scalars(
        update(Run)
        .where(Run.id.in_(run_ids), Run.state.in_(("active", "paused")), ~rest)
        .values(state="finished", finished_at=now)
        .returning(Run.id),
        execution_options={"synchronize_session": False},
    ).all()
    for run_id in ended:
        _log.info("run_finished", run_id=run_id)


class QueueStore:
    """Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        now: Callable[[], datetime],
        *,
        has_room: HasRoom = lambda: True,
    ) -> None:
        self._database = database
        self._has_room = has_room
        self._now = now
        # The sources that are being removed or get a new list just now. It changes, and is
        # asked, within a writing transaction. In memory, so that a crash locks nothing.
        self.changing_sources: set[int] = set()

    # Steering

    def refuse_changing(self, session: Session, source_id: int) -> None:
        """Raise `SourceBusyError` while the source is being removed or gets a new list."""
        source = session.execute(
            select(Source.removing_at).where(Source.id == source_id)
        ).one_or_none()
        if source is None:
            raise SourceNotFoundError
        if source.removing_at is not None or source_id in self.changing_sources:
            raise SourceBusyError

    def refuse_second_run(self, session: Session, source_id: int) -> None:
        """The same, and while a run of the source is active or paused."""
        self.refuse_changing(session, source_id)
        running = exists().where(Run.source_id == source_id, Run.state.in_(("active", "paused")))
        if session.scalar(select(running)):
            raise SourceBusyError

    def create_run(
        self,
        title: str,
        urls: Sequence[str],
        options: ExtractOptions,
        *,
        kind: str = "harvest",
        contract: bool = False,
        pages_per_minute: int = 60,
        pages_at_once: int = 8,
        created_by: int | None = None,
        source_id: int | None = None,
        page_ids: Sequence[int | None] | None = None,
        on_created: Callable[[Session, int], None] | None = None,
    ) -> int:
        """Queue ``urls`` in their order, the same one only once. An address that no worker can
        read fails at once with ``invalid_url``. ``contract`` and not the options decides about
        contract mode, so that the caller has to ask for it. ``page_ids``: the page of the source
        for each of the ``urls``. A source has only one run at a time that is not over, else
        `SourceBusyError`. ``on_created`` gets the id of the run in the same transaction."""
        if options.contract and not contract:
            raise ValueError("contract mode has to be asked for with contract=True")
        if pages_per_minute < 1 or pages_at_once < 1:
            raise ValueError("a run needs at least 1 page per minute and 1 at once")
        now = self._now()
        pages: dict[str, int | None] = {}
        for url, page_id in zip(urls, page_ids or [None] * len(urls), strict=True):
            pages.setdefault(url.strip(), page_id)
        rows: list[dict[str, Any]] = []
        for position, (url, page_id) in enumerate(pages.items()):
            host = site_of(url)
            rows.append(
                {
                    "position": position,
                    # Half a character, which JSON can carry, does not go into the database.
                    "url": url.encode("utf-8", "backslashreplace").decode(),
                    "host": host or "",
                    "state": "queued" if host else "failed",
                    "attempts": 0,
                    "error_code": None if host else INVALID_URL,
                    "finished_at": None if host else now,
                    "page_id": page_id,
                }
            )
        if not rows:
            raise ValueError("a run needs at least one page")
        with self._database.write() as session:
            if source_id is not None:
                self.refuse_second_run(session, source_id)
                # The caller has read the source before; the agreement may have ended since.
                contract = contract and _has_agreement(session, source_id)
            run = Run(
                title=title,
                kind=kind,
                state="active",
                options=options.model_copy(update={"contract": contract}).model_dump(mode="json"),
                contract=contract,
                pages_per_minute=pages_per_minute,
                pages_at_once=pages_at_once,
                created_by=created_by,
                created_at=now,
                source_id=source_id,
            )
            session.add(run)
            session.flush()
            for start in range(0, len(rows), _CHUNK):
                chunk = [{"run_id": run.id} | row for row in rows[start : start + _CHUNK]]
                session.connection().execute(insert(Task), chunk)
            finish_idle_runs(session, [run.id], now)
            if on_created is not None:
                on_created(session, run.id)
        _log.info("run_created", run_id=run.id, kind=kind, pages=len(rows), contract=contract)
        return run.id

    def pause(self, run_id: int) -> None:
        """Send nothing more for now; pages in work are finished."""
        self._change_state(run_id, "active", "paused")

    def resume(self, run_id: int) -> None:
        self._change_state(run_id, "paused", "active")

    def _change_state(self, run_id: int, before: RunState, after: RunState) -> None:
        with self._database.write() as session:
            run = _run(session, run_id)
            if run.state != before:
                return
            run.state = after
        _log.info("run_state", run_id=run_id, state=after)

    def cancel(self, run_id: int) -> None:
        """End the run. What is read already stays; results that come later are ignored, and the
        dispatcher deletes the jobs at the workers."""
        now = self._now()
        with self._database.write() as session:
            run = _run(session, run_id)
            if run.state not in ("active", "paused"):
                return
            run.state, run.finished_at = "cancelled", now
            session.execute(
                update(Task)
                .where(Task.run_id == run_id, Task.state.in_(("queued", "sent")))
                # Without the worker: its figures only count what it finished.
                .values(state="cancelled", finished_at=now, worker_id=None)
            )
        _log.info("run_state", run_id=run_id, state="cancelled")

    def retry_failed(
        self, run_id: int, error_code: str | None = None, task_id: int | None = None
    ) -> int:
        """Queue failed pages again, with all attempts: all of the run, those with one error, or
        a single one. A finished run goes on with them, in contract mode only if its source has it
        on now, whatever it was when the run began. Returns their number, which is 0 for a
        cancelled run and for one whose pages were cleaned up. An address that no worker can read
        stays failed, and one that is gone as well, unless it is asked for by itself. A page whose
        answer was unreadable keeps this error, so that it is sent alone. `SourceBusyError` when
        the run is finished and its source is in use by another run or change."""
        with self._database.write() as session:
            run = _run(session, run_id)
            if run.state == "cancelled" or run.counts is not None:
                return 0
            if run.state == "finished" and run.source_id is not None:
                self.refuse_second_run(session, run.source_id)
            wanted = [
                Task.run_id == run_id,
                Task.state == "failed",
                Task.host != "",
            ]
            if error_code is not None:
                wanted.append(Task.error_code == error_code)
            elif task_id is None:
                wanted.append(func.coalesce(Task.error_code, "").not_in(FINAL_ERRORS))
            if task_id is not None:
                wanted.append(Task.id == task_id)
            count = len(
                session.scalars(
                    update(Task)
                    .where(*wanted)
                    .values(
                        state="queued",
                        attempts=0,
                        not_before=None,
                        worker_id=None,
                        job_row_id=None,
                        item_index=None,
                        error_code=case((Task.error_code == UNREADABLE_ANSWER, UNREADABLE_ANSWER)),
                        error_message=None,
                        upstream_status=None,
                        finished_at=None,
                    )
                    .returning(Task.id),
                    execution_options={"synchronize_session": False},
                ).all()
            )
            if count and run.state == "finished":
                run.state, run.finished_at = "active", None
                # Without its source nobody can say any more that there is an agreement.
                source_id = run.source_id
                _set_contract(run, source_id is not None and _has_agreement(session, source_id))
        _log.info("run_retried", run_id=run_id, pages=count)
        return count

    def follow_agreement(self, session: Session, source_id: int, contract: bool) -> None:
        """Contract mode of the source has just been switched on or off: its runs that are not over
        go on like that. When it is off, the pages that a worker has with it are asked for again;
        the dispatcher deletes the jobs there, as after ``cancel``, and ignores their results."""
        open_runs = Run.source_id == source_id, Run.state.in_(("active", "paused"))
        for run in session.scalars(select(Run).where(*open_runs, Run.contract != contract)):
            _set_contract(run, contract)
            if not contract:
                session.execute(
                    update(Task)
                    .where(Task.run_id == run.id, Task.state == "sent")
                    .values(state="queued", worker_id=None, job_row_id=None, item_index=None),
                    execution_options={"synchronize_session": False},
                )
            _log.info("run_contract_changed", run_id=run.id, contract=contract)

    def has_agreement(self, source_id: int) -> bool:
        """Whether contract mode of the source is on at this moment."""
        with self._database.read() as session:
            return _has_agreement(session, source_id)

    def drop_tasks(self, before: datetime) -> bool:
        """Remove some of the tasks of a run that ended ``before``; its figures stay. False: there
        is none any more."""
        with self._database.read() as session:
            run_id = session.scalar(
                select(Run.id)
                .where(Run.state.in_(("finished", "cancelled")), Run.finished_at < before)
                .where(exists().where(Task.run_id == Run.id))
                .order_by(Run.id)
                .limit(1)
            )
        if run_id is None:
            return False
        with self._database.write() as session:
            run = _run(session, run_id)
            if run.finished_at is None or run.finished_at >= before:
                return True  # it has just begun again
            if run.counts is None:
                counts, errors = _figures(session, [run_id])
                run.counts = {
                    "states": cast(dict[str, int], counts[run_id]),
                    "errors": errors[run_id],
                }
                _log.info("run_cleaned_up", run_id=run_id)
            some = select(Task.id).where(Task.run_id == run_id).limit(_CHUNK)
            session.execute(
                delete(Task).where(Task.id.in_(some)),
                execution_options={"synchronize_session": False},
            )
        return True

    # Views

    def runs(
        self,
        *,
        run_id: int | None = None,
        run_ids: Collection[int] | None = None,
        source_id: int | None = None,
        states: Collection[RunState] | None = None,
        limit: int = PAGE_SIZE,
    ) -> list[RunView]:
        """The newest runs, or one, or these."""
        query = select(Run).order_by(Run.id.desc()).limit(limit)
        if run_id is not None:
            query = query.where(Run.id == run_id)
        if run_ids is not None:
            query = query.where(Run.id.in_(run_ids))
        if source_id is not None:
            query = query.where(Run.source_id == source_id)
        if states is not None:
            query = query.where(Run.state.in_(states))
        with self._database.read() as session:
            runs = session.scalars(query).all()
            counts, errors = _figures(session, [run.id for run in runs if run.counts is None])
            for run in runs:
                if run.counts is not None:
                    counts[run.id] = cast(dict[TaskState, int], run.counts["states"])
                    errors[run.id] = run.counts["errors"]
            waits = {
                run.id: self._why_it_waits(session, run)
                for run in runs
                if run.state == "active" and counts[run.id]["queued"] and not counts[run.id]["sent"]
            }
            left = self._minutes_left(session, counts, waits, runs)
            return [
                RunView(
                    id=run.id,
                    title=run.title,
                    kind=run.kind,
                    state=cast(RunState, run.state),
                    contract=run.contract,
                    pages_per_minute=run.pages_per_minute,
                    pages_at_once=run.pages_at_once,
                    created_by=run.created_by,
                    created_at=run.created_at,
                    finished_at=run.finished_at,
                    source_id=run.source_id,
                    is_cleaned_up=run.counts is not None,
                    counts=counts[run.id],
                    errors=errors[run.id],
                    waits=wait.reason,
                    paused_until=wait.paused_until,
                    paused_host=wait.paused_host,
                    paused_url=wait.paused_url,
                    next_retry_at=wait.next_retry_at,
                    minutes_left=left.get(run.id),
                )
                for run in runs
                for wait in [waits.get(run.id, _Wait())]
            ]

    def _minutes_left(
        self,
        session: Session,
        counts: Mapping[int, Mapping[TaskState, int]],
        waits: Mapping[int, _Wait],
        runs: Sequence[Run],
    ) -> dict[int, int]:
        """About how long the runs that are being read still take, as fast as their last pages
        have come."""
        now = self._now()
        asked = [
            run.id
            for run in runs
            if run.state == "active" and waits.get(run.id, _Wait()).reason is None
        ]
        if not asked:
            return {}
        query = (
            select(Task.run_id, func.count(), func.min(Task.sent_at))
            .where(Task.run_id.in_(asked), Task.state.in_(("done", "partial", "failed")))
            .where(Task.finished_at >= now - timedelta(minutes=_RATE_MINUTES))
            .group_by(Task.run_id)
        )
        left = {}
        for run_id, pages, sent_at in session.execute(query):
            rest = counts[run_id]["queued"] + counts[run_id]["sent"]
            seconds = 0.0 if sent_at is None else (now - sent_at).total_seconds()
            if rest and pages >= _LEAST_PAGES and seconds >= _LEAST_SECONDS:
                left[run_id] = math.ceil(rest * seconds / pages / 60)
        return left

    def _why_it_waits(self, session: Session, run: Run) -> _Wait:
        if not self._has_room():
            return _Wait("disk_full")
        now = self._now()
        enabled = session.scalars(select(Worker).where(Worker.enabled)).all()
        if not enabled:
            return _Wait("no_worker")
        chosen = session.scalar(select(Source.worker_ids).where(Source.id == run.source_id))

        def none_is_chosen(workers: Sequence[Worker]) -> bool:
            return chosen is not None and all(one.id not in chosen for one in workers)

        if none_is_chosen(enabled):
            return _Wait("no_chosen_worker")
        # What a worker can do is not known before its first good check.
        able = [
            one
            for one in enabled
            if one.version is None
            or not run.contract
            or (one.role == "admin" and one.features.get("unblock"))
        ]
        if not able:
            return _Wait("no_contract_worker")
        if none_is_chosen(able):
            return _Wait("no_chosen_worker")
        if run.options.get("mode") == "browser":
            able = [one for one in able if one.version is None or one.features.get("browser")]
            if not able:
                return _Wait("no_browser_worker")
            if none_is_chosen(able):
                return _Wait("no_chosen_worker")
        ready = [one for one in able if one.state == "ready"]
        if not ready:
            return _Wait("no_ready_worker")
        if none_is_chosen(ready):
            return _Wait("no_chosen_worker")

        queued = (Task.run_id == run.id, Task.state == "queued")
        in_pause = Task.host.in_(select(SitePause.host).where(SitePause.until > now))
        due = (Task.not_before.is_(None)) | (Task.not_before <= now)
        if session.scalar(select(Task.id).where(*queued, ~in_pause, due).limit(1)) is not None:
            return _Wait()
        # NULL comes first: a page of the site that waits for nothing else.
        first_of_site = (
            select(Task.not_before)
            .where(*queued, Task.host == SitePause.host)
            .order_by(Task.not_before)
            .limit(1)
            .scalar_subquery()
        )
        goes_on = func.max(SitePause.until, func.coalesce(first_of_site, SitePause.until))
        pause = session.execute(
            select(goes_on.label("until"), SitePause.host, SitePause.causes)
            .where(SitePause.until > now, exists().where(*queued, Task.host == SitePause.host))
            .order_by(goes_on, SitePause.host)
            .limit(1)
        ).first()
        retry_at = session.scalar(select(func.min(Task.not_before)).where(*queued, ~in_pause))
        if pause is None:
            return _Wait("retry_wait", next_retry_at=retry_at)
        pause_first = retry_at is None or pause.until <= retry_at
        url = pause.causes[-1] if pause.causes else None
        return _Wait(
            "sites_paused" if pause_first else "retry_wait",
            paused_until=pause.until,
            # As in the address: the row has the name without "www.".
            paused_host=(urlsplit(url).hostname if url else None) or pause.host,
            paused_url=url,
            next_retry_at=retry_at,
        )

    def tasks(self, filter: TaskFilter, page: int = 1, size: int = PAGE_SIZE) -> TaskPage:
        """One page of ``size`` tasks: those of one run in their order, else the newest first. A
        ``page`` beyond the last one is the last."""
        with self._database.read() as session:
            total = session.scalar(_filtered(select(func.count(Task.id)), filter)) or 0
            pages = max((total + size - 1) // size, 1)
            page = min(max(page, 1), pages)
            query = (
                _filtered(select(Task, Run.title, Run.state), filter)
                .join(Run, Run.id == Task.run_id)
                .order_by(Task.id if filter.run_id is not None else Task.id.desc())
                .limit(size)
                .offset((page - 1) * size)
            )
            items = [_task_view(*row) for row in session.execute(query)]
        return TaskPage(items, total, page, pages)

    def counts(self) -> dict[TaskState, int]:
        """All tasks by state."""
        counts: dict[TaskState, int] = dict.fromkeys(TASK_STATES, 0)
        with self._database.read() as session:
            query = select(Task.state, func.count()).group_by(Task.state)
            for state, count in session.execute(query):
                counts[cast(TaskState, state)] = count
        return counts

    def source_ids(self) -> set[int]:
        """The sources that have pages here."""
        query = select(Run.source_id).where(
            Run.source_id.is_not(None), exists().where(Task.run_id == Run.id)
        )
        with self._database.read() as session:
            return {one for one in session.scalars(query) if one is not None}

    def failed_pages(self) -> int:
        """The failed pages that somebody can still do something about: those of a cancelled run
        stay as they are, and those that are gone cannot be read any more."""
        query = (
            select(func.count())
            .select_from(Task)
            .join(Run, Run.id == Task.run_id)
            .outerjoin(Page, Page.id == Task.page_id)
            .where(Task.state == "failed", Run.state != "cancelled", Page.gone_at.is_(None))
        )
        with self._database.read() as session:
            return session.scalar(query) or 0

    def worker_stats(self) -> dict[int, WorkerStats]:
        """The figures of every worker, by its id."""
        now = self._now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with self._database.read() as session:
            in_work: Counter[int | None] = Counter()
            for worker_id, count in session.execute(
                select(Task.worker_id, func.count())
                .where(Task.state == "sent")
                .group_by(Task.worker_id)
            ):
                in_work[worker_id] = count
            return {
                worker_id: _stats(session, worker_id, in_work[worker_id], midnight, now)
                for worker_id in session.scalars(select(Worker.id))
            }


def _run(session: Session, run_id: int) -> Run:
    run = session.get(Run, run_id)
    if run is None:
        raise RunNotFoundError
    return run


def _has_agreement(session: Session, source_id: int) -> bool:
    return bool(session.scalar(select(Source.contract).where(Source.id == source_id)))


def _set_contract(run: Run, contract: bool) -> None:
    run.contract = contract
    run.options = run.options | {"contract": contract}  # what the worker is told


def _figures(
    session: Session, run_ids: Collection[int]
) -> tuple[dict[int, dict[TaskState, int]], dict[int, dict[str, int]]]:
    """``counts`` and ``errors`` of `RunView`, from the tasks of the runs."""
    counts: dict[int, dict[TaskState, int]] = {
        one: dict.fromkeys(TASK_STATES, 0) for one in run_ids
    }
    for one, state, count in session.execute(
        select(Task.run_id, Task.state, func.count())
        .where(Task.run_id.in_(run_ids))
        .group_by(Task.run_id, Task.state)
    ):
        counts[one][cast(TaskState, state)] = count
    errors: dict[int, dict[str, int]] = {one: {} for one in run_ids}
    for one, code, count in session.execute(
        select(Task.run_id, Task.error_code, func.count())
        .where(Task.run_id.in_(run_ids), Task.state == "failed")
        .group_by(Task.run_id, Task.error_code)
        .order_by(func.count().desc(), Task.error_code)
    ):
        errors[one][code or "internal_error"] = count
    return counts, errors


def _filtered[*T](query: Select[*T], filter: TaskFilter) -> Select[*T]:
    if filter.source_id is not None:
        query = query.where(
            Task.run_id.in_(select(Run.id).where(Run.source_id == filter.source_id))
        )
    if filter.run_id is not None:
        query = query.where(Task.run_id == filter.run_id)
    if filter.worker_id is not None:
        query = query.where(Task.worker_id == filter.worker_id)
    if filter.state is not None:
        query = query.where(Task.state == filter.state)
    if filter.error_code is not None:
        query = query.where(Task.error_code == filter.error_code)
    if filter.text:
        query = query.where(in_address(Task.url, filter.text))
    return query


def _task_view(task: Task, run_title: str, run_state: str) -> TaskView:
    return TaskView(
        id=task.id,
        run_id=task.run_id,
        run_title=run_title,
        run_state=cast(RunState, run_state),
        position=task.position,
        url=task.url,
        host=task.host,
        state=cast(TaskState, task.state),
        attempts=task.attempts,
        not_before=task.not_before,
        worker_id=task.worker_id,
        error_code=task.error_code,
        error_message=task.error_message,
        upstream_status=task.upstream_status,
        mode_used=task.mode_used,
        sent_at=task.sent_at,
        finished_at=task.finished_at,
    )


def _stats(
    session: Session, worker_id: int, in_work: int, midnight: datetime, now: datetime
) -> WorkerStats:
    def finished_since(moment: datetime) -> int:
        query = select(func.count()).where(Task.worker_id == worker_id, Task.finished_at >= moment)
        return session.scalar(query) or 0

    last = session.execute(
        select(Task.state, Task.sent_at, Task.finished_at, Task.error_code)
        .where(Task.worker_id == worker_id, Task.finished_at.is_not(None))
        .order_by(Task.finished_at.desc())
        .limit(_LAST_TASKS)
    ).all()
    seconds = [(end - start).total_seconds() for _, start, end, _ in last if start and end]
    failed = [(code, end) for state, _, end, code in last if state == "failed"]
    return WorkerStats(
        in_work=in_work,
        finished_today=finished_since(midnight),
        pages_per_minute=finished_since(now - timedelta(minutes=_RATE_MINUTES)) / _RATE_MINUTES,
        average_seconds=sum(seconds) / len(seconds) if seconds else None,
        error_share=len(failed) / len(last) if last else None,
        last_error=failed[0][0] if failed else None,
        last_error_at=failed[0][1] if failed else None,
    )

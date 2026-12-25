"""The rows of jobs, the same wherever jobs are shown: their own page, the start page, the head and
a tab of a source, and the chat. `_jobs.html` draws them, and in a narrow place each one as a card:

    values["jobs"] = job_table(request, jobs_of(request).list(is_open=True).items, "/")
    {% from "_jobs.html" import job_table with context %}{{ job_table(jobs) }}

The buttons are plain forms for `routes_jobs`, which lead back to ``return_to``. A script sends some
of them by htmx; then the event ``jobs-changed`` has the live parts load again.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, cast

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.jobs.kinds import JobKind
from harvester.jobs.service import JobsService
from harvester.jobs.views import Job, JobState
from harvester.llm.errors import JobNotFoundError
from harvester.llm.jobs import JobService as LlmJobs
from harvester.llm.jobs import JobView
from harvester.selection.service import JudgementReason
from harvester.ui.i18n import CATALOGUES, format_number, translate, translate_count
from harvester.ui.proposal_words import ask_error_text
from harvester.ui.routes_workers import workers_of
from harvester.ui.session import language_of, visitor
from harvester.ui.templating import address_of, error_text, wait_text

type Pill = Literal["pill-good", "pill-warn", "pill-off", ""]

_PILLS: Final[Mapping[JobState, Pill]] = {
    "waiting": "pill-warn",
    "running": "pill-good",
    "paused": "pill-warn",
    "finished": "pill-good",
    "failed": "pill-off",
    "cancelled": "",
}
# What only an admin can do something about, on the page of the workers.
_FOR_WORKERS: Final = frozenset(
    {"no_worker", "no_contract_worker", "no_browser_worker", "no_search_worker", "no_ready_worker"}
)
# What only an admin can solve, on the page of the language models. Everybody sees the same
# sentence (`llm_pause.<reason>`), and then either the way there or whom to tell.
FOR_LLM_ADMINS: Final = frozenset(
    {"no_profile", "no_key", "key_unreadable", "profile_off", "auth", "quota"}
    | {"not_found", "bad_request", "useless"}
)
# These can be begun again without a loss, and cannot pause: nobody is asked before they stop.
_STOPS_AT_ONCE: Final[frozenset[JobKind]] = frozenset({"search", "choosing"})


def jobs_service(request: Request) -> JobsService:
    service: JobsService = request.app.state.jobs
    return service


def known_text(language: Language, key: str, fallback: str) -> str:
    return translate(language, key if key in CATALOGUES[language] else fallback)


def pause_text(language: Language, job: JobView) -> str:
    """Why a job stands still and what to do. A newer reason may have no text yet."""
    reason: str = job.reason or "other"
    if reason == "cap" and not job.calls:
        reason = "cap_small"
    return known_text(language, f"llm_pause.{reason}", "llm_pause.other")


@dataclass(frozen=True)
class Link:
    path: str
    text: str


@dataclass(frozen=True)
class WorkerChoice:
    """Which workers a source allows."""

    source_id: int
    is_all: bool
    workers: Sequence[tuple[int, str, bool]]  # id, name, and whether it is chosen


@dataclass(frozen=True)
class JobRow:
    job: Job
    name: str  # the id of the row, and what the ids in it begin with
    source: str
    kind: str
    pill: Pill
    has_bar: bool
    progress: str  # empty: there is nothing to tell
    failed: int  # pages that could not be read
    note: str  # why it does not go on, or why it has ended
    goes_on: datetime | None  # when it does by itself
    note_link: Link | None  # where somebody can do something about it
    details: str  # the address of what else there is to know; empty: nothing
    workers: str  # at work, or allowed; empty for whoever may not see them
    choice: WorkerChoice | None  # to change them here
    asks: bool  # before it stops
    news: str  # to say once it is finished


@dataclass(frozen=True)
class JobTable:
    rows: Sequence[JobRow]
    return_to: str
    with_source: bool  # not where all of them are of the same one
    with_workers: bool
    with_details: bool  # not where they stand below
    open: int = 0  # of all of them there are, where only the first one is a line, see `job_line`


def worker_choice(
    names: Mapping[int, str], source_id: int, chosen: Collection[int] | None
) -> WorkerChoice | None:
    """None: there is nothing to choose."""
    if len(names) < 2 and chosen is None:
        return None
    workers = [(id, name, chosen is not None and id in chosen) for id, name in names.items()]
    return WorkerChoice(source_id, chosen is None, workers)


def worker_names(request: Request) -> dict[int, str]:
    """Only admins see the workers, so for others there are none."""
    user = visitor(request)
    if user is None or user.role != "admin":
        return {}
    return {one.id: one.name for one in workers_of(request).list_workers()}


def job_table(
    request: Request,
    jobs: Sequence[Job],
    return_to: str,
    *,
    with_source: bool = True,
    with_details: bool = True,
    with_workers: bool = True,
    prefix: str = "job",
    quiet: Collection[JobKind] = (),
) -> JobTable:
    """``prefix``: another one for each table of a page, since the ids of the rows begin with it.
    ``quiet``: kinds of which something else on the page says that they are finished."""
    names = worker_names(request) if with_workers else {}
    return JobTable(
        [_row(request, one, names, prefix, quiet) for one in jobs],
        return_to,
        with_source,
        bool(names),
        with_details,
    )


def _row(
    request: Request, job: Job, names: Mapping[int, str], prefix: str, quiet: Collection[JobKind]
) -> JobRow:
    language = language_of(request)
    kind = translate(language, f"job_kind.{job.kind}")
    is_open = job.finished_at is None
    note, link = _note(request, language, job)
    news = ""
    if job.state == "finished" and job.kind not in quiet:
        news = translate(language, "jobs.finished_news", kind=kind, name=job.source_name)
    choice = None
    if is_open and job.source_id is not None and names and job.kind != "describing":
        choice = worker_choice(names, job.source_id, job.chosen_workers)
    return JobRow(
        job,
        f"{prefix}-{job.kind}-{job.id}",
        job.source_name,
        kind,
        _PILLS[job.state],
        is_open and bool(job.total),
        _progress(language, job),
        0 if job.run is None else job.run.counts["failed"],
        note,
        _goes_on(job),
        link,
        _details(job),
        _workers(language, job, names),
        choice,
        job.kind not in _STOPS_AT_ONCE,
        news,
    )


def _progress(language: Language, job: Job) -> str:
    is_open = job.finished_at is None
    done = format_number(language, job.done)
    total = None if job.total is None else format_number(language, job.total)
    if job.kind == "choosing":
        if not is_open:
            return ""
        if job.step == "groups":
            return translate_count(language, "suggest_step.groups", job.total or 0)
        step = "begins" if job.step in (None, "waiting") else str(job.step)
        if step == "looking" and job.state == "waiting":
            step = "looking_waits"
        return translate(language, f"suggest_step.{step}", done=done, total=total or "0")
    words = []
    if job.kind == "update":
        if not is_open:
            return translate_count(language, "jobs.checked", job.done) if job.done else ""
        if job.step is not None:
            words.append(translate(language, f"job_step.{job.step}"))
    is_search = job.kind == "search" or job.step == "finding"
    if is_search:
        words += [translate_count(language, "search.found", job.done)] if job.done else []
    elif job.kind == "reading" and job.state == "cancelled" and job.run is not None:
        read = format_number(language, job.run.counts["done"] + job.run.counts["partial"])
        words.append(translate(language, "jobs.read_of", done=read, total=total or "0"))
    elif total is not None and job.total:
        text = translate(language, "queue.progress", done=done, total=total)
        words.append(text + _time_left(language, job))
    return " ".join(words)


def _time_left(language: Language, job: Job) -> str:
    minutes = None if job.run is None else job.run.minutes_left
    if minutes is None:
        return ""
    if minutes < 120:
        text = translate_count(language, "queue.left.minutes", minutes)
    else:
        text = translate_count(language, "queue.left.hours", minutes // 60)
    return f", {text}"


def _note(request: Request, language: Language, job: Job) -> tuple[str, Link | None]:
    if job.finished_at is not None:
        return _why_failed(language, job), None
    if job.kind == "describing" or job.step == "describing":
        return _ai_note(request, language, job)
    if job.state == "paused":
        still = job.run is not None and job.run.counts["sent"]
        return translate(language, "queue.paused_rest") if still else "", None
    if job.waits is None:
        return "", None
    if f"update_waits.{job.waits}" in CATALOGUES[language]:
        return translate(language, f"update_waits.{job.waits}"), None
    if job.waits in ("sites_paused", "retry_wait"):
        run = job.run
        host = "" if run is None else run.paused_host or ""
        if run is not None and job.waits == "sites_paused" and run.paused_url:
            url = address_of(run.paused_url).text
            return translate(language, "wait.sites_paused_by", host=host, url=url), None
        return translate(language, f"wait.{job.waits}", host=host), None
    user = visitor(request)
    is_admin = user is not None and user.role == "admin"
    link = None
    if is_admin and job.waits in _FOR_WORKERS:
        link = Link("/workers", translate(language, "queue.to_workers"))
    return wait_text(language, is_admin, str(job.waits)), link


def _goes_on(job: Job) -> datetime | None:
    if job.run is None or job.state != "waiting":
        return None
    times = {"sites_paused": job.run.paused_until, "retry_wait": job.run.next_retry_at}
    return times.get(str(job.waits))


def _why_failed(language: Language, job: Job) -> str:
    if job.state != "failed":
        return ""
    if job.kind == "choosing":
        return ask_error_text(language, cast(JudgementReason, job.error_code or "internal_error"))
    code = job.error_code or "unknown"
    return f"{error_text(language, code, 'what')} {error_text(language, code, 'do')}"


def _ai_note(request: Request, language: Language, job: Job) -> tuple[str, Link | None]:
    """An update has no row for its language model, and does not wait for one that is paused."""
    llm_jobs: LlmJobs = request.app.state.llm_jobs
    if job.waits is None or job.kind != "describing":
        return "", None
    try:
        text = pause_text(language, llm_jobs.get(job.id))
    except JobNotFoundError:
        return "", None
    user = visitor(request)
    if job.waits in FOR_LLM_ADMINS:
        if user is not None and user.role == "admin":
            return text, Link("/llm", translate(language, "llm_offer.to_llm"))
        text = f"{text} {translate(language, 'queue.tell_admin')}"
    if job.waits == "cap":
        path = f"/sources/{job.source_id}/runs#ai"
        return text, Link(path, translate(language, "jobs.raise"))
    return text, None


def _details(job: Job) -> str:
    if job.run is not None:
        return "" if job.run.is_cleaned_up else f"/jobs?run={job.run.id}"
    if job.source_id is None:
        return ""
    base = f"/sources/{job.source_id}"
    if job.kind == "update" and job.finished_at is not None:
        return f"{base}/updates/{job.id}"
    return f"{base}/runs#ai" if job.kind == "describing" else ""


def _workers(language: Language, job: Job, names: Mapping[int, str]) -> str:
    """Those at work; while there are none, those that may."""
    if not names or job.kind == "describing":
        return ""
    at_work = [names[one] for one in job.worker_ids if one in names]
    if at_work or job.finished_at is not None:
        return ", ".join(at_work)
    if job.chosen_workers is None:
        return translate(language, "jobs.all_workers")
    chosen = [names[one] for one in job.chosen_workers if one in names]
    return ", ".join(chosen) or translate(language, "jobs.no_worker_chosen")

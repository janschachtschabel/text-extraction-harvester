"""What runs for the source of a chat, a line for each job: `_chat_jobs.html`. So a user sees how
far it is, and stops it, without leaving the chat."""

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast, get_args

from starlette.exceptions import HTTPException
from starlette.requests import Request

from harvester.accounts.service import Language, UserView
from harvester.jobs.kinds import JobKind
from harvester.jobs.service import JobsService
from harvester.jobs.views import Job
from harvester.llm.errors import CapTooLowError, NoProfileError
from harvester.ui.forms import Form, whole_number
from harvester.ui.i18n import CATALOGUES, format_number, translate, translate_count
from harvester.ui.templating import wait_text

_MOST: Final = 3  # lines


@dataclass(frozen=True)
class JobLine:
    kind: JobKind
    id: int
    name: str
    status: str  # how far it is; empty: nobody knows
    note: str  # why it waits
    done: int
    total: int | None
    is_paused: bool
    can_resume: bool


def jobs_of(request: Request) -> JobsService:
    service: JobsService = request.app.state.jobs
    return service


def job_lines(
    request: Request, language: Language, source_id: int | None, user: UserView
) -> Sequence[JobLine]:
    if source_id is None:
        return ()
    found = jobs_of(request).list(source_id=source_id, is_open=True).items
    return [_line(language, one, is_admin=user.role == "admin") for one in found[:_MOST]]


def job_name(language: Language, kind: JobKind) -> str:
    return translate(language, f"job_name.{kind}")


def job_status(language: Language, job: Job) -> str:
    if job.total is not None:
        done, total = format_number(language, job.done), format_number(language, job.total)
        return translate(language, "chat_job.done", done=done, total=total)
    if job.kind == "search" or job.step == "finding":
        return translate_count(language, "chat_job.found", job.done)
    return ""


def _line(language: Language, job: Job, *, is_admin: bool) -> JobLine:
    status = job_status(language, job)
    if job.state == "paused":
        status = ", ".join(one for one in (status, translate(language, "chat_job.paused")) if one)
    return JobLine(
        kind=job.kind,
        id=job.id,
        name=job_name(language, job.kind),
        status=status,
        note=_note(language, job, is_admin=is_admin),
        done=job.done,
        total=job.total,
        is_paused=job.state == "paused",
        can_resume=job.can_resume,
    )


def _note(language: Language, job: Job, *, is_admin: bool) -> str:
    if job.waits is None:
        return ""
    if job.waits == "sites_paused":
        host = None if job.run is None else job.run.paused_host
        return translate(language, "wait.sites_paused", host=host or "")
    if f"wait.{job.waits}" in CATALOGUES[language]:
        return wait_text(language, is_admin, job.waits)
    for group in ("update_waits", "llm_pause"):
        if f"{group}.{job.waits}" in CATALOGUES[language]:
            return translate(language, f"{group}.{job.waits}")
    return ""


def steer(request: Request, source_id: int | None, form: Form) -> None:
    """Stop a job of this source, or have it go on. 404 for anything else."""
    kind, id, wanted = form["kind"], whole_number(form["id"]), form["do"]
    if id is None or kind not in get_args(JobKind.__value__) or wanted not in ("stop", "resume"):
        raise HTTPException(404)
    jobs, name = jobs_of(request), cast(JobKind, kind)
    job = jobs.get(name, id)
    if job is None or source_id is None or job.source_id != source_id:
        raise HTTPException(404)
    if wanted == "stop":
        jobs.stop(name, id)
        return
    with contextlib.suppress(NoProfileError, CapTooLowError):  # its line says why it waits
        jobs.resume(name, id)

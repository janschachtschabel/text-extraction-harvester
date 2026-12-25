"""The jobs of a source in the words of a card of the chat. What runs has the rows of `job_rows`."""

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.jobs.kinds import JobKind
from harvester.jobs.service import JobsService
from harvester.jobs.views import Job
from harvester.ui.i18n import format_number, translate, translate_count


def jobs_of(request: Request) -> JobsService:
    service: JobsService = request.app.state.jobs
    return service


def job_name(language: Language, kind: JobKind) -> str:
    return translate(language, f"job_name.{kind}")


def job_status(language: Language, job: Job) -> str:
    if job.total is not None:
        done, total = format_number(language, job.done), format_number(language, job.total)
        return translate(language, "chat_job.done", done=done, total=total)
    if job.kind == "search" or job.step == "finding":
        return translate_count(language, "chat_job.found", job.done)
    return ""

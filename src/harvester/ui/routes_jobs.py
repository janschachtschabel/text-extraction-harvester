"""The jobs of all kinds with their buttons, for all users; and the single pages of the readings,
of one job or of all, with filters in the address."""

import dataclasses
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, get_args
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.jobs.kinds import JobKind
from harvester.jobs.views import Job
from harvester.llm.errors import CapTooLowError, NoProfileError
from harvester.queue.store import FINAL_ERRORS, TASK_STATES, TaskFilter
from harvester.sources.errors import SourceBusyError
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm, incomplete, whole_number
from harvester.ui.i18n import translate, translate_count
from harvester.ui.job_rows import job_table, jobs_service, worker_names
from harvester.ui.lists import Place, other_rows, pager_of, place_of
from harvester.ui.routes_workers import queue_of, wake_dispatcher
from harvester.ui.security import is_local_path
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import sources_of
from harvester.ui.templating import error_text, render

router = APIRouter()

_KINDS: Final[tuple[JobKind, ...]] = get_args(JobKind.__value__)
_MAX_TEXT: Final = 200
_MOST_RUNS: Final = 200  # whose errors can be chosen
_CODE: Final = re.compile(r"[a-z0-9_]{1,64}")
# The pages that show jobs, to which a button leads back.
_WITH_JOBS: Final = re.compile(
    r"/|/jobs|/chats/[0-9]+"
    r"|/sources/[0-9]+(/(metadata|results|runs|statistics|settings|start|recompute))?"
)
_NO_RETRY: Final = "no_retry"  # `?note=`: a retry has found no page
JOB_OVER: Final = "job_over"  # `?note=` of any page: a button came too late
_CHANGED: Final = {"hx-trigger": "jobs-changed"}  # the live parts of the page load again


@dataclass(frozen=True)
class Query:
    """What an address asks for: the jobs, or with ``shows_pages`` the single pages. What makes no
    sense there is ignored."""

    filter: TaskFilter
    place: Place
    asks_pages: bool = False

    @property
    def shows_pages(self) -> bool:
        """A source alone narrows the jobs."""
        rest = dataclasses.replace(self.filter, source_id=None)
        return self.asks_pages or rest != TaskFilter()

    def path(self, base: str = "/jobs", *, page: int | None = None) -> str:
        """An address that asks for the same, by default with this page number."""
        page = self.place.page if page is None else page
        values = {
            "view": "pages" if self.asks_pages else None,
            "source": self.filter.source_id,
            "run": self.filter.run_id,
            "worker": self.filter.worker_id,
            "state": self.filter.state,
            "error": self.filter.error_code,
            "text": self.filter.text,
            "page": page if page > 1 else None,
        }
        query = urlencode({name: value for name, value in values.items() if value is not None})
        return f"{base}?{query}" if query else base


def _query(request: Request, user: UserView) -> Query:
    values = request.query_params
    state = next((one for one in TASK_STATES if one == values.get("state")), None)
    code = values.get("error", "")
    return Query(
        TaskFilter(
            source_id=whole_number(values.get("source", "")),
            run_id=whole_number(values.get("run", "")),
            # Only admins see the workers.
            worker_id=whole_number(values.get("worker", "")) if user.role == "admin" else None,
            state=state,
            error_code=code if _CODE.fullmatch(code) else None,
            text=values.get("text", "").strip()[:_MAX_TEXT] or None,
        ),
        place_of(request, values),
        values.get("view") == "pages",
    )


def _names(request: Request) -> dict[int, str]:
    """Those of the sources, by their ids."""
    return {one.source.id: one.source.name for one in sources_of(request).list_sources()}


# The jobs


def _job_values(request: Request, query: Query) -> dict[str, Any]:
    """The live part with the jobs."""
    source_id, rows = query.filter.source_id, query.place.rows
    found = jobs_service(request).list(source_id=source_id, page=query.place.page, rows=rows)
    query = Query(query.filter, Place(found.page, rows))
    return {
        "found": found,
        # Pages were read, also if their jobs have left the list.
        "has_pages": found.total > 0 or bool(queue_of(request).runs(source_id=source_id, limit=1)),
        "jobs": job_table(request, found.items, query.path(), with_source=source_id is None),
        "pager": pager_of(found, rows, lambda page: query.path(page=page), card="jobs"),
        "query": query,
        "return_to": query.path(),
        "live_path": query.path("/jobs/live"),
    }


def _run_values(request: Request, query: Query) -> dict[str, Any]:
    """The live part with the one job whose pages stand below it."""
    run_id = query.filter.run_id
    job = None if run_id is None else jobs_service(request).get("reading", run_id)
    return {
        "job": job,
        "jobs": job_table(request, [job] if job else [], query.path(), with_details=False),
        "run": None if job is None else job.run,
        "states": TASK_STATES,
        "final_errors": FINAL_ERRORS,
        "return_to": query.path(),
        "live_path": query.path("/jobs/live"),
    }


def _task_values(request: Request, query: Query) -> dict[str, Any]:
    """The live part with the pages."""
    found = queue_of(request).tasks(query.filter, query.place.page, query.place.rows)
    query = dataclasses.replace(query, place=Place(found.page, query.place.rows))
    return {
        "tasks": found,
        "pager": pager_of(
            found, query.place.rows, lambda page: query.path(page=page), card="pages"
        ),
        "worker_names": worker_names(request),
        "query": query,
        "return_to": query.path(),
        "tasks_part": query.path("/jobs/pages"),
    }


def _filter_values(
    request: Request, query: Query, names: Mapping[int, str], job: Job | None
) -> dict[str, Any]:
    """What the pages can be narrowed to. Of one job only what it has."""
    chosen = query.filter
    if job is not None:
        runs = [] if job.run is None else [job.run]
    else:
        runs = queue_of(request).runs(source_id=chosen.source_id, limit=_MOST_RUNS)
    codes = {code for run in runs for code in run.errors}
    if chosen.error_code is not None:
        codes.add(chosen.error_code)
    with_pages = queue_of(request).source_ids() | {chosen.source_id}
    others = dataclasses.replace(chosen, run_id=None)
    clear = Query(TaskFilter(run_id=chosen.run_id), Place(), asks_pages=chosen.run_id is None)
    return {
        "source_names": [(id, name) for id, name in names.items() if id in with_pages],
        "filters_set": sum(value is not None for value in dataclasses.astuple(others)),
        "codes": sorted((error_text(language_of(request), code, "what"), code) for code in codes),
        "all_pages": clear.path(),
        "states": TASK_STATES,
    }


def jobs_page(request: Request, user: UserView, problem: Problem | None = None) -> Response:
    query = _query(request, user)
    names = _names(request)
    note = request.query_params.get("note") == _NO_RETRY
    if not query.shows_pages:
        values = _job_values(request, query)
        source_name = names.get(query.filter.source_id or 0)
        return render(
            request,
            "jobs.html",
            problem=problem,
            nothing_retried=note,
            source_name=source_name,
            **values,
        )
    run = _run_values(request, query)
    tasks = _task_values(request, query)
    filters = _filter_values(request, tasks["query"], names, run["job"])
    return render(
        request, "job_pages.html", problem=problem, nothing_retried=note, **run | filters | tasks
    )


@router.get("/jobs")
def jobs(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if elsewhere := other_rows(request, query.place, query.path()):
        return elsewhere
    return jobs_page(request, user)


@router.get("/jobs/live")
def jobs_live(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    if query.shows_pages:
        return render(request, "_job_run.html", **_run_values(request, query))
    return render(request, "_job_list.html", **_job_values(request, query))


@router.get("/jobs/pages")
def job_pages(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    return render(request, "_job_tasks.html", **_task_values(request, query))


@router.get("/queue")
@router.get("/queue/{part}")
def old_address(request: Request, _user: CurrentUser, part: str = "") -> Response:
    """The jobs had another address, with the same filters. A page that is still open from then
    is loaded again."""
    query = request.scope["query_string"].decode("latin-1")
    path = f"/jobs?{query}" if query else "/jobs"
    if for_live_part(request):
        return Response(status_code=204, headers={"hx-redirect": path})
    return see_other(path)


# Steering


def way_back(form: Form) -> str:
    """The page with the button, with its filters."""
    path = form["next"]
    if is_local_path(path) and _WITH_JOBS.fullmatch(path.partition("?")[0]):
        return path
    return "/jobs"


def with_note(path: str, note: str) -> str:
    return f"{path}{'&' if '?' in path else '?'}note={note}"


def _kind(request: Request) -> JobKind:
    kind = next((one for one in _KINDS if one == request.path_params["kind"]), None)
    if kind is None:
        raise HTTPException(404)
    return kind


def _done(request: Request, form: Form, note: str = "") -> Response:
    path = way_back(form)
    path = with_note(path, note) if note else path
    if not for_live_part(request):
        return see_other(path)
    return Response(status_code=204, headers={"hx-redirect": path} if note else _CHANGED)


def _open_job(request: Request, job_id: int) -> Job | None:
    """None: it is over, or gone with its source, while its button was still shown."""
    job = jobs_service(request).get(_kind(request), job_id)
    return None if job is None or job.finished_at is not None else job


@router.post("/jobs/{kind}/{job_id}/pause")
def pause_job(request: Request, _user: CurrentUser, job_id: SecondId, form: SentForm) -> Response:
    job = _open_job(request, job_id)
    if job is None:
        return _done(request, form, JOB_OVER)
    jobs_service(request).pause(job.kind, job.id)
    return _done(request, form)


@router.post("/jobs/{kind}/{job_id}/resume")
def resume_job(request: Request, user: CurrentUser, job_id: SecondId, form: SentForm) -> Response:
    job = _open_job(request, job_id)
    if job is None:
        return _done(request, form, JOB_OVER)
    language = language_of(request)
    try:
        jobs_service(request).resume(job.kind, job.id)
    except (NoProfileError, CapTooLowError) as error:
        if for_live_part(request):
            return _done(request, form)  # its row says now what is missing
        if isinstance(error, NoProfileError):
            text = translate(language, "llm_pause.no_profile")
            return jobs_page(request, user, Problem(409, text))
        return jobs_page(request, user, Problem(422, translate(language, "llm_pause.cap")))
    return _done(request, form)


@router.post("/jobs/{kind}/{job_id}/stop")
def stop_job(request: Request, _user: CurrentUser, job_id: SecondId, form: SentForm) -> Response:
    """Without ``sure`` it asks, where the form has such a field."""
    job = _open_job(request, job_id)
    if job is None:
        return _done(request, form, JOB_OVER)
    if "sure" in form and form["sure"] != "yes":
        language = language_of(request)
        kind = translate(language, f"job_kind.{job.kind}")
        return render(
            request,
            "confirm.html",
            question=translate(language, "jobs.stop_title", kind=kind, name=job.source_name),
            consequence=translate(language, f"jobs.stop_text.{job.kind}"),
            yes=translate(language, "jobs.stop"),
            action=f"/jobs/{job.kind}/{job.id}/stop",
            return_to=way_back(form),
        )
    jobs_service(request).stop(job.kind, job.id)
    return _done(request, form)


@router.post("/jobs/stop")
def stop_all_jobs(request: Request, _user: CurrentUser, form: SentForm) -> Response:
    """Those of all sources, or with ``source`` of one."""
    service, source_id = jobs_service(request), whole_number(form["source"])
    if form["source"] and source_id is None:
        raise HTTPException(404)
    if form["sure"] != "yes":
        language = language_of(request)
        count = service.list(source_id=source_id, is_open=True).open
        return render(
            request,
            "confirm.html",
            question=translate_count(language, "jobs.stop_all_title", count),
            consequence=translate(language, "jobs.stop_all_text"),
            yes=translate(language, "jobs.stop_all"),
            action="/jobs/stop",
            kept={} if source_id is None else {"source": source_id},
            return_to=way_back(form),
        )
    if source_id is None:
        service.stop_all()
    else:
        service.stop_source(source_id)
    return _done(request, form)


@router.post("/jobs/{kind}/{job_id}/remove")
def remove_job(request: Request, _user: CurrentUser, job_id: SecondId, form: SentForm) -> Response:
    """Out of the list; nothing else goes with it. Without ``sure`` it asks, where the form has such
    a field. One that runs again stays there and shows it; one that is gone already is no news."""
    service, kind = jobs_service(request), _kind(request)
    job = service.get(kind, job_id)
    if job is not None and "sure" in form and form["sure"] != "yes":
        language = language_of(request)
        name = translate(language, f"job_kind.{kind}")
        return render(
            request,
            "confirm.html",
            question=translate(language, "jobs.remove_title", kind=name, name=job.source_name),
            consequence=translate(language, "jobs.remove_text"),
            yes=translate(language, "jobs.remove"),
            action=f"/jobs/{kind}/{job_id}/remove",
            return_to=way_back(form),
        )
    service.hide(kind, job_id)
    return _done(request, form)


@router.post("/jobs/remove")
def remove_ended_jobs(request: Request, _user: CurrentUser, form: SentForm) -> Response:
    """All that had ended ``until`` the page was made, or with ``source`` those of one."""
    service, source_id = jobs_service(request), whole_number(form["source"])
    until = _moment(form["until"])
    if until is None or (form["source"] and source_id is None):
        raise HTTPException(404)
    if form["sure"] != "yes":
        language = language_of(request)
        count = service.ended(until, source_id=source_id)
        kept = {"until": form["until"]} | ({} if source_id is None else {"source": source_id})
        return render(
            request,
            "confirm.html",
            question=translate_count(language, "jobs.remove_ended_title", count),
            consequence=translate(language, "jobs.remove_ended_text"),
            yes=translate(language, "jobs.remove_ended"),
            action="/jobs/remove",
            kept=kept,
            return_to=way_back(form),
        )
    service.hide_ended(until, source_id=source_id)
    return _done(request, form)


def _moment(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return None if moment.tzinfo is None else moment


@router.post("/jobs/reading/{run_id}/retry")
def retry_run(request: Request, user: CurrentUser, run_id: RowId, form: SentForm) -> Response:
    """All failed pages, those with one ``error``, or one ``task``."""
    task_id = whole_number(form["task"])
    if form["task"] and task_id is None:
        return jobs_page(request, user, incomplete(request))
    try:
        count = queue_of(request).retry_failed(run_id, form["error"] or None, task_id)
    except SourceBusyError:
        text = translate(language_of(request), "problem.source_busy")
        return jobs_page(request, user, Problem(409, text))
    wake_dispatcher(request)
    path = way_back(form)
    return see_other(path if count else with_note(path, _NO_RETRY))

"""The queue, for all users: the runs, and the pages of all runs with filters in the address."""

import dataclasses
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.queue.store import (
    FINAL_ERRORS,
    TASK_STATES,
    RunNotFoundError,
    RunView,
    TaskFilter,
)
from harvester.sources.errors import SourceBusyError
from harvester.ui.forms import Problem, RowId, SentForm, incomplete, whole_number
from harvester.ui.i18n import translate
from harvester.ui.lists import Place, other_rows, pager_of, place_of
from harvester.ui.llm_words import open_jobs
from harvester.ui.routes_workers import queue_of, wake_dispatcher, workers_of
from harvester.ui.security import local_or_start
from harvester.ui.session import STOP_POLLING, CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import sources_of
from harvester.ui.templating import error_text, render

router = APIRouter()

_MOST_RUNS: Final = 200  # that are not over
_MOST_ENDED: Final = 20
_OPEN_SHOWN: Final = 5  # the others are folded away
_ENDED_SHOWN: Final = 3  # none while there are more open ones than are shown
# Why a run waits until somebody does something about it.
_NEEDS_HELP: Final = frozenset(
    {
        *("no_worker", "no_chosen_worker", "no_contract_worker", "no_browser_worker"),
        *("no_ready_worker", "disk_full"),
    }
)
_MAX_TEXT: Final = 200
_CODE: Final = re.compile(r"[a-z0-9_]{1,64}")
_WITH_RUNS: Final = re.compile(r"/queue|/sources/[0-9]+/runs")  # the pages that show runs
_NO_RETRY: Final = "no_retry"  # `?note=`: a retry has found no page


@dataclass(frozen=True)
class Query:
    """The filters and the page number in an address. What makes no sense there is ignored."""

    filter: TaskFilter
    place: Place

    def path(self, base: str = "/queue", *, page: int | None = None) -> str:
        """An address with these filters, by default with this page number."""
        page = self.place.page if page is None else page
        values = {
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
    )


def runs_of(
    request: Request, *, source_id: int | None = None
) -> tuple[list[RunView], list[RunView]]:
    """The runs that are not over, and the last ones that are; of one source or of all."""
    store = queue_of(request)
    return (
        store.runs(source_id=source_id, states=("active", "paused"), limit=_MOST_RUNS),
        store.runs(source_id=source_id, states=("finished", "cancelled"), limit=_MOST_ENDED),
    )


def run_cards(open_runs: list[RunView], ended: list[RunView], return_to: str) -> dict[str, Any]:
    """What `_queue_runs.html` shows. The open runs that need somebody come first."""
    open_runs = sorted(
        open_runs, key=lambda one: one.state != "paused" and one.waits not in _NEEDS_HELP
    )
    # Nobody has to open a fold for one run.
    most = len(open_runs) if len(open_runs) <= _OPEN_SHOWN + 1 else _OPEN_SHOWN
    ended_shown = _ENDED_SHOWN if most == len(open_runs) else 0
    return {
        "open_runs": open_runs[:most],
        "more_runs": open_runs[most:],
        "ended_runs": ended[:ended_shown],
        "older_runs": ended[ended_shown:],
        "states": TASK_STATES,
        "final_errors": FINAL_ERRORS,
        "return_to": return_to,
    }


def _run_values(query: Query, open_runs: list[RunView], ended: list[RunView]) -> dict[str, Any]:
    cards = run_cards(open_runs, ended, query.path())
    return cards | {"runs_part": query.path("/queue/runs")}


def _task_values(request: Request, user: UserView, query: Query) -> dict[str, Any]:
    found = queue_of(request).tasks(query.filter, query.place.page, query.place.rows)
    query = Query(query.filter, Place(found.page, query.place.rows))
    names = {}
    if user.role == "admin":
        names = {worker.id: worker.name for worker in workers_of(request).list_workers()}
    return {
        "tasks": found,
        "pager": pager_of(
            found, query.place.rows, lambda page: query.path(page=page), card="pages"
        ),
        "worker_names": names,
        "query": query,
        "return_to": query.path(),
        "tasks_part": query.path("/queue/tasks"),
    }


def _names(request: Request) -> dict[int, str]:
    """Those of the sources, by their ids."""
    return {one.source.id: one.source.name for one in sources_of(request).list_sources()}


def _page_values(
    request: Request, user: UserView, query: Query, names: Mapping[int, str]
) -> dict[str, Any]:
    language, source_id = language_of(request), query.filter.source_id
    open_runs, ended = runs_of(request, source_id=source_id)
    any_run = bool(open_runs or ended or (source_id is not None and any(runs_of(request))))
    all_runs = _runs_to_choose(request, query, [*open_runs, *ended])
    with_pages = queue_of(request).source_ids() | {source_id}
    codes = {code for run in all_runs for code in run.errors}
    if query.filter.error_code is not None:
        codes.add(query.filter.error_code)
    return {
        "any_run": any_run,
        "all_runs": all_runs,  # to choose from
        "source_names": [(id, name) for id, name in names.items() if id in with_pages],
        "filters_set": sum(value is not None for value in dataclasses.astuple(query.filter)),
        "codes": sorted((error_text(language, code, "what"), code) for code in codes),
        **_run_values(query, open_runs, ended),
        **_task_values(request, user, query),
    }


def _runs_to_choose(request: Request, query: Query, runs: list[RunView]) -> list[RunView]:
    chosen = query.filter.run_id
    if chosen is not None and all(run.id != chosen for run in runs):
        return runs + queue_of(request).runs(run_id=chosen)  # an older one
    return runs


def _queue_page(request: Request, user: UserView, problem: Problem | None = None) -> Response:
    query = _query(request, user)
    names = _names(request)
    return render(
        request,
        "queue.html",
        problem=problem,
        open_jobs=open_jobs(request, names),
        nothing_retried=request.query_params.get("note") == _NO_RETRY,
        first_part=query.path("/queue/first"),
        **_page_values(request, user, query, names),
    )


@router.get("/queue")
def queue(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if elsewhere := other_rows(request, query.place, query.path()):
        return elsewhere
    return _queue_page(request, user)


@router.get("/queue/first")
def queue_first(request: Request, user: CurrentUser) -> Response:
    """The live part of an empty queue: with the first run it becomes the whole content."""
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    values = _page_values(request, user, query, _names(request))
    if not values["any_run"]:
        return render(request, "_queue_runs.html", **values)
    return render(request, "_queue_content.html", status_code=STOP_POLLING, **values)


@router.get("/queue/runs")
def queue_runs(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    runs = runs_of(request, source_id=query.filter.source_id)
    return render(request, "_queue_runs.html", **_run_values(query, *runs))


@router.get("/queue/choices")
def queue_choices(request: Request, user: CurrentUser) -> Response:
    """The runs of a source to choose from, when somebody chooses another source."""
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    query = Query(replace(query.filter, run_id=None), query.place)
    open_runs, ended = runs_of(request, source_id=query.filter.source_id)
    return render(request, "_run_choices.html", all_runs=[*open_runs, *ended], query=query)


@router.get("/queue/tasks")
def queue_tasks(request: Request, user: CurrentUser) -> Response:
    query = _query(request, user)
    if not for_live_part(request):
        return see_other(query.path())
    return render(request, "_queue_tasks.html", **_task_values(request, user, query))


# Steering


def _back(form: dict[str, str]) -> str:
    """The queue as it was, with its filters, or the runs of a source."""
    path = local_or_start(form["next"])
    return path if _WITH_RUNS.fullmatch(path.partition("?")[0]) else "/queue"


@router.post("/queue/runs/{run_id}/pause")
def pause_run(request: Request, _user: CurrentUser, run_id: RowId, form: SentForm) -> Response:
    queue_of(request).pause(run_id)
    wake_dispatcher(request)
    return see_other(_back(form))


@router.post("/queue/runs/{run_id}/resume")
def resume_run(request: Request, _user: CurrentUser, run_id: RowId, form: SentForm) -> Response:
    queue_of(request).resume(run_id)
    wake_dispatcher(request)
    return see_other(_back(form))


@router.post("/queue/runs/{run_id}/cancel")
def cancel_run(request: Request, _user: CurrentUser, run_id: RowId, form: SentForm) -> Response:
    store = queue_of(request)
    if form["sure"] != "yes":
        found = store.runs(run_id=run_id)
        if not found:
            raise RunNotFoundError
        language = language_of(request)
        return render(
            request,
            "confirm.html",
            question=translate(language, "queue.cancel_title", title=found[0].title),
            consequence=translate(language, "queue.cancel_text"),
            yes=translate(language, "queue.cancel_yes"),
            action=f"/queue/runs/{run_id}/cancel",
            return_to=_back(form),
        )
    store.cancel(run_id)
    wake_dispatcher(request)
    return see_other(_back(form))


@router.post("/queue/runs/{run_id}/retry")
def retry_run(request: Request, user: CurrentUser, run_id: RowId, form: SentForm) -> Response:
    """All failed pages, those with one ``error``, or one ``task``."""
    task_id = whole_number(form["task"])
    if form["task"] and task_id is None:
        return _queue_page(request, user, incomplete(request))
    try:
        count = queue_of(request).retry_failed(run_id, form["error"] or None, task_id)
    except SourceBusyError:
        text = translate(language_of(request), "problem.source_busy")
        return _queue_page(request, user, Problem(409, text))
    wake_dispatcher(request)
    path = _back(form)
    if not count:
        path += f"{'&' if '?' in path else '?'}note={_NO_RETRY}"
    return see_other(path)

"""What the pages say about updates: the steps of one, the list of them, and the schedule."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, cast

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.llm.errors import JobNotFoundError
from harvester.queue.store import RunView
from harvester.sources.service import SourceView
from harvester.ui.forms import Form, Problem, whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.lists import Place, Sheet, pager_of
from harvester.ui.llm_words import jobs_of
from harvester.ui.routes_workers import queue_of
from harvester.ui.session import language_of, settings_of
from harvester.ui.source_page import discoveries_of, updates_of
from harvester.ui.templating import error_text, limit_text, usd_text
from harvester.ui.update_report import Report, report_of
from harvester.updates.schedule import Every, Schedule, ScheduleInputError
from harvester.updates.service import OPEN, UpdateView

_MOST_LOOKED_AT: Final = 1000  # updates, to know the last one of each source
# How often a schedule can come in a month, at most.
_A_MONTH: Final[Mapping[str, int]] = {"daily": 31, "weekly": 5, "monthly": 1}
_USUAL: Final = {"at": "06:00", "weekday": "0", "monthday": "1"}
_FIELDS: Final = {"at_invalid": "at"}  # `ScheduleInputError.problem` to the field of the form


def updates_by_source(request: Request) -> tuple[dict[int, UpdateView], dict[int, UpdateView]]:
    """The open update of each source, and the last one that is over, as far as the newest ones
    of all sources tell."""
    service = updates_of(request)
    open_, over = (
        {one.source_id: one for one in reversed(service.list(is_open=state, limit=_MOST_LOOKED_AT))}
        for state in (True, False)
    )
    return open_, over


# One update with its steps


@dataclass(frozen=True)
class Step:
    """Texts `update_step.<key>`; ``text`` says what it has found so far."""

    key: str
    text: str
    link: str = ""


@dataclass(frozen=True)
class UpdateCard:
    report: Report
    steps: Sequence[Step]


def update_card(request: Request, source: SourceView, view: UpdateView) -> UpdateCard:
    language = language_of(request)
    steps = [] if source.kind == "list" else [Step("find", _found(request, language, view))]
    run = None
    if view.run_id is not None:
        run = next(iter(queue_of(request).runs(run_id=view.run_id)), None)
    link = "" if run is None or run.is_cleaned_up else f"/queue?run={run.id}#pages"
    steps.append(Step("read", _read(language, view, run), link))
    if view.llm_job_id is not None or source.llm_enabled:
        steps.append(Step("describe", _described(request, language, view)))
    return UpdateCard(report_of(language, view), steps)


def _not_yet(language: Language, view: UpdateView) -> str:
    return translate(language, "update_step.later" if view.state in OPEN else "update_step.none")


def _found(request: Request, language: Language, view: UpdateView) -> str:
    found = None
    if view.discovery_id is not None:
        found = discoveries_of(request).get(view.discovery_id)
    if found is None:
        return _not_yet(language, view)
    if found.state == "failed":
        return error_text(language, found.error_code or "unknown", "what")
    if found.state != "finished":
        return translate_count(language, "search.found", found.found)
    new = format_number(language, found.added)
    return translate_count(language, "update_step.found", found.found, new=new)


def _read(language: Language, view: UpdateView, run: RunView | None) -> str:
    if run is None:
        # Everything says that it has not changed.
        is_done = view.state == "done"
        return translate(language, "update_step.same") if is_done else _not_yet(language, view)
    read = run.total - run.open if run.open else run.counts["done"] + run.counts["partial"]
    done, total = format_number(language, read), format_number(language, run.total)
    key = "queue.progress" if run.open else "update_step.done"
    return translate(language, key, done=done, total=total)


def _described(request: Request, language: Language, view: UpdateView) -> str:
    try:
        job = None if view.llm_job_id is None else jobs_of(request).get(view.llm_job_id)
    except JobNotFoundError:
        job = None
    if job is None:
        return _not_yet(language, view)
    pages = translate_count(language, "queue.found", job.done)
    if job.cost is None:
        return pages
    return f"{pages}, {usd_text(language, job.cost)}"


def update_values(request: Request, source: SourceView, place: Place) -> dict[str, Any]:
    """The newest update with its steps, and one page of those before it."""
    service, language = updates_of(request), language_of(request)
    others = max(service.count(source.id) - 1, 0)
    pages = max(-(-others // place.rows), 1)
    page = min(place.page, pages)
    newest = service.list(source.id, limit=1)
    offset = 1 + (page - 1) * place.rows
    earlier = service.list(source.id, limit=place.rows, offset=offset) if others else []
    base = f"/sources/{source.id}/runs"

    def address(number: int) -> str:
        return f"{base}?page={number}" if number > 1 else base

    sheet = Sheet([report_of(language, one) for one in earlier], others, page, pages)
    return {
        "newest": update_card(request, source, newest[0]) if newest else None,
        "earlier": sheet,
        "pager": pager_of(sheet, place.rows, address, card="earlier"),
    }


# The schedule


def schedule_form(source: SourceView) -> Form:
    day = "" if source.schedule_day is None else str(source.schedule_day)
    return Form(
        every=source.schedule,
        at=source.schedule_at or _USUAL["at"],
        weekday=day if source.schedule == "weekly" else _USUAL["weekday"],
        monthday=day if source.schedule == "monthly" else _USUAL["monthday"],
    )


def schedule_of(form: Form) -> Schedule:
    """`ScheduleInputError` for what makes no sense."""
    day = {"weekly": "weekday", "monthly": "monthday"}.get(form["every"])
    return Schedule.checked(
        cast(Every, form["every"]), form["at"] or None, whole_number(form[day]) if day else None
    )


def schedule_problem(language: Language, form: Form, error: ScheduleInputError) -> Problem:
    field = _FIELDS.get(error.problem)
    if error.problem == "day_invalid":
        field = "weekday" if form["every"] == "weekly" else "monthday"
    return Problem(422, translate(language, f"schedule_problem.{error.problem}"), field)


def schedule_values(request: Request, source: SourceView, form: Form) -> dict[str, Any]:
    """When the source would be updated next, and what its language model could cost then."""
    language = language_of(request)
    values: dict[str, Any] = {"next_at": None, "most_cost": "", "each_cost": "", "times": 0}
    values |= {"no_limit": False, "source": source, "zone": settings_of(request).zone.key}
    try:
        schedule = schedule_of(form)
    except ScheduleInputError:
        return values
    values["next_at"] = updates_of(request).next_after(schedule)
    if schedule.every == "never" or not source.llm_enabled:
        return values
    if source.llm_cap is None:
        return values | {"no_limit": True}
    times = _A_MONTH[schedule.every]
    most = (source.llm_cap * times).quantize(Decimal("0.01"))
    return values | {
        "times": times,
        "most_cost": limit_text(language, most),
        "each_cost": limit_text(language, source.llm_cap),
    }

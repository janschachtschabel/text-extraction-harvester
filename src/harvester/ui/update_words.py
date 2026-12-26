"""What the pages say about updates: the steps of one, the list of them, and the schedule."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, cast

from starlette.requests import Request

from harvester.accounts.service import Language, UserView
from harvester.llm.errors import JobNotFoundError
from harvester.queue.store import RunView
from harvester.selection.service import CAP
from harvester.sources.service import Purpose, SourceLlm, SourceView
from harvester.ui.forms import Form, Problem, whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.lists import Place, Sheet, pager_of
from harvester.ui.llm_words import jobs_of, profile_for
from harvester.ui.proposal_cards import caller_of
from harvester.ui.routes_workers import queue_of
from harvester.ui.session import language_of, settings_of
from harvester.ui.source_page import discoveries_of, updates_of
from harvester.ui.templating import error_text, limit_text, usd_text
from harvester.ui.update_report import Report, report_of
from harvester.updates.schedule import Every, Schedule, ScheduleInputError
from harvester.updates.service import OPEN, UpdateView

# How often a schedule can come in a month, at most.
_A_MONTH: Final[Mapping[str, int]] = {"daily": 31, "weekly": 5, "monthly": 1}
_A_YEAR: Final[Mapping[str, int]] = {"yearly": 1}
_USUAL: Final = {"at": "06:00", "weekday": "0", "monthday": "1", "month": "1"}
_FIELDS: Final = {
    "at_invalid": "at",
    "month_invalid": "month",
}  # `ScheduleInputError.problem` to the field of the form


# One update with its steps


@dataclass(frozen=True)
class Step:
    """Texts `update_step.<key>`; ``text`` says what it has found so far."""

    key: str
    text: str
    link: str = ""
    nothing_read: bool = False  # as the website says that nothing has changed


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
    link = "" if run is None or run.is_cleaned_up else f"/jobs?run={run.id}"
    steps.append(
        Step("read", _read(language, view, run), link, run is None and view.state == "done")
    )
    if view.llm_job_id is not None or source.llm_enabled:
        steps.append(Step("describe", _described(request, language, view)))
    return UpdateCard(report_of(language, view), steps)


def _not_yet(language: Language, view: UpdateView) -> str:
    if view.state in OPEN:
        return translate(language, "update_step.later")
    is_done = view.state == "done"
    return translate(language, "update_step.none" if is_done else "update_step.not_reached")


def _found(request: Request, language: Language, view: UpdateView) -> str:
    found = None
    if view.discovery_id is not None:
        found = discoveries_of(request).get(view.discovery_id)
    if found is None:
        return _not_yet(language, view)
    if found.state == "failed":
        return error_text(language, found.error_code or "unknown", "what")
    if view.is_judging:
        return translate(language, "update_step.judging")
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
        monthday=day if source.schedule in ("monthly", "yearly") else _USUAL["monthday"],
        month=str(source.schedule_month or _USUAL["month"]),
    )


def schedule_of(form: Form) -> Schedule:
    """`ScheduleInputError` for what makes no sense."""
    day = "weekday" if form["every"] == "weekly" else "monthday"
    return Schedule.checked(
        cast(Every, form["every"]),
        form["at"] or None,
        whole_number(form[day]),
        whole_number(form["month"]),
    )


def set_schedule(
    request: Request,
    user: UserView,
    source_id: int,
    wanted: Schedule,
    purpose: Purpose | None = None,
) -> None:
    """`UpdateService.set_schedule` with what a form said."""
    updates_of(request).set_schedule(
        *(source_id, wanted.every, wanted.at, wanted.day, user.id),
        month=wanted.month,
        purpose=purpose,
    )


def schedule_problem(language: Language, form: Form, error: ScheduleInputError) -> Problem:
    field = _FIELDS.get(error.problem)
    if error.problem == "day_invalid":
        field = "weekday" if form["every"] == "weekly" else "monthday"
    return Problem(422, translate(language, f"schedule_problem.{error.problem}"), field)


def schedule_values(request: Request, source: SourceView, form: Form) -> dict[str, Any]:
    """When the source would be updated next, and what its language model could cost then."""
    values: dict[str, Any] = {"next_at": None, "schedule_cost": None}
    values |= {"source": source, "zone": settings_of(request).zone.key}
    try:
        schedule = schedule_of(form)
    except ScheduleInputError:
        return values
    values["next_at"] = updates_of(request).next_after(schedule)
    choice = SourceLlm(source.llm_enabled, source.llm_profile_id, source.llm_cap)
    values["schedule_cost"] = schedule_cost(request, source, schedule.every, choice)
    return values


@dataclass(frozen=True)
class ScheduleCost:
    """What the language models could cost on a schedule, for the metadata and for new hits that
    they judge: `_schedule_cost.html`."""

    # Why nobody can say it. "no_prices" and "no_limit" are about the metadata.
    problem: Literal["no_prices", "no_limit", "no_prices_hits"] | None = None
    times: int = 0  # in a month, at most, or in a year
    each: str = ""  # for the metadata; empty: they cost nothing
    hits: str = ""  # for the new hits, in the same way
    most: str = ""  # in this time, all together
    is_yearly: bool = False
    calls: int = 0  # for the new hits of one update, with "no_prices_hits"


def schedule_cost(
    request: Request, source: SourceView, every: str, llm: SourceLlm
) -> ScheduleCost | None:
    """With this choice for the metadata. None: there is no schedule, or nothing that costs."""
    is_yearly = every in _A_YEAR
    if every not in _A_MONTH and not is_yearly:
        return None
    judge = caller_of(request).state()
    has_judge = source.search is not None and source.search.take == "fitting" and judge.ready
    if not llm.enabled and not has_judge:
        return None
    each = hits = Decimal(0)
    if llm.enabled:
        profile = profile_for(request, llm.profile_id)
        if profile is not None and profile.price_input is None:
            return ScheduleCost("no_prices")
        if llm.cap is None:
            return ScheduleCost("no_limit")
        each = llm.cap
    if has_judge:
        if not judge.has_prices:
            return ScheduleCost("no_prices_hits", calls=CAP.calls or 0)
        hits = CAP.usd
    language, times = language_of(request), (_A_YEAR if is_yearly else _A_MONTH)[every]
    most = ((each + hits) * times).quantize(Decimal("0.01"))
    return ScheduleCost(
        times=times,
        each=limit_text(language, each) if each else "",
        hits=limit_text(language, hits) if hits else "",
        most=limit_text(language, most),
        is_yearly=is_yearly,
    )

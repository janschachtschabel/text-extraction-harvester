"""What the language model does for a source: its jobs with their cost, steering them, and asking
it again about all pages or one."""

from typing import Any, Final

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.llm.errors import (
    CapChangedError,
    CapTooLowError,
    JobNotFoundError,
    JobOpenError,
    LlmOffError,
    NoProfileError,
)
from harvester.llm.jobs import JobView, Only
from harvester.metadata.runner import MetadataRunner
from harvester.records.service import RecordNotFoundError
from harvester.sources.errors import AdminNeededError
from harvester.sources.service import MAX_CAP, SourceView
from harvester.ui.forms import Form, Problem, RowId, SecondId, SentForm, incomplete
from harvester.ui.i18n import translate
from harvester.ui.llm_words import (
    USUAL_CAP,
    estimates_of,
    figures_of,
    job_values,
    jobs_of,
    line_values,
    offer_of,
    read_cap,
)
from harvester.ui.metadata_words import ask
from harvester.ui.routes_sources import runs_page
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other, visitor
from harvester.ui.source_page import (
    head_values,
    may_change,
    records_of,
    source_page,
    sources_of,
)
from harvester.ui.templating import cap_text, limit_text, render

router = APIRouter()

_ONLY: Final[dict[str, Only]] = {"missing": "missing", "all": "all"}


def _to_jobs(source_id: int, note: str = "") -> Response:
    return see_other(f"/sources/{source_id}/runs{f'?note={note}' if note else ''}#ai")


@router.get("/sources/{source_id}/ai")
def jobs_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live part with the jobs."""
    if not for_live_part(request):
        return _to_jobs(source_id)
    source = sources_of(request).get(source_id)
    return render(request, "_llm_jobs.html", problem=None, **job_values(request, source))


@router.get("/sources/{source_id}/ai/line")
def line_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """The live line on the page with the results."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/results")
    source = sources_of(request).get(source_id)
    return render(request, "_llm_line.html", **line_values(request, source))


# Steering a job


def _job(request: Request, source_id: int, job_id: int) -> JobView:
    job = jobs_of(request).get(job_id)
    if job.source_id != source_id:
        raise JobNotFoundError
    return job


@router.post("/sources/{source_id}/ai/{job_id}/pause")
def pause_job(request: Request, _user: CurrentUser, source_id: RowId, job_id: SecondId) -> Response:
    jobs_of(request).pause(_job(request, source_id, job_id).id)
    return _to_jobs(source_id)


@router.post("/sources/{source_id}/ai/{job_id}/resume")
def resume_job(
    request: Request, user: CurrentUser, source_id: RowId, job_id: SecondId, form: SentForm
) -> Response:
    """Go on; with a higher cap, if the form has one."""
    source, language = sources_of(request).get(source_id), language_of(request)
    _job(request, source_id, job_id)
    cap = read_cap(form["cap"])
    if cap is not None:
        if not may_change(source, user):
            raise AdminNeededError
        if not 0 < cap <= MAX_CAP:
            text = translate(language, "source_input.llm_cap_invalid")
            return runs_page(request, source_id, Problem(422, text))
    try:
        # An amount counts only for the limit that the user has seen.
        jobs_of(request).resume(job_id, cap, seen=None if cap is None else form["seen"])
    except CapChangedError:
        return runs_page(
            request, source_id, Problem(409, translate(language, "llm_job.cap_changed"))
        )
    except CapTooLowError:
        return runs_page(request, source_id, Problem(422, translate(language, "llm_job.cap_low")))
    except NoProfileError:
        text = translate(language, "llm_pause.no_profile")
        return runs_page(request, source_id, Problem(409, text))
    return _to_jobs(source_id)


@router.post("/sources/{source_id}/ai/{job_id}/stop")
def stop_job(
    request: Request, _user: CurrentUser, source_id: RowId, job_id: SecondId, form: SentForm
) -> Response:
    job = _job(request, source_id, job_id)
    if form["sure"] != "yes":
        language = language_of(request)
        return ask(
            request,
            changed=False,
            question=translate(language, "llm_job.stop_title"),
            consequence=translate(language, "llm_job.stop_text"),
            yes=translate(language, "llm_job.stop"),
            action=f"/sources/{source_id}/ai/{job_id}/stop",
            return_to=f"/sources/{source_id}/runs#ai",
        )
    jobs_of(request).stop(job.id)
    return _to_jobs(source_id)


# Asking again


def _cap_rule(request: Request, source: SourceView, user: UserView | None) -> str:
    """What limits the cap of this user, as a text; empty: nothing does. Whoever may not change the
    source can spend no more in one go than it allows."""
    if user is None or may_change(source, user):
        return ""
    language = language_of(request)
    if source.llm_cap is None:
        return translate(language, "recompute.cap_needed")
    amount = limit_text(language, source.llm_cap)
    return translate(language, "recompute.cap_over", amount=amount)


def _recompute_page(
    request: Request, source_id: int, form: Form | None = None, problem: Problem | None = None
) -> Response:
    values = head_values(request, source_id, "results")
    source: SourceView = values["source"]
    offer = offer_of(request, source, 0)
    estimates: dict[str, Any] = {}
    if source.llm_enabled and offer.state == "ready":
        estimates = {
            only: estimates_of(request).for_records(source_id, only=only) for only in _ONLY.values()
        }
    asking = [name for name, one in estimates.items() if one.calls]
    rule = _cap_rule(request, source, visitor(request))
    usual = source.llm_cap
    if usual is None and (rule or not source.llm_enabled):
        usual = USUAL_CAP
    cap = cap_text(language_of(request), usual)
    values |= {
        "offer": offer,
        "estimates": estimates,
        "asks": bool(asking),
        "cap_rule": rule,
        "stale": records_of(request).stale_count(source_id),
        "form": form or Form(how=asking[0] if asking else "plain", cap=cap),
    }
    return source_page(request, "source_recompute.html", values, problem)


@router.get("/sources/{source_id}/recompute")
def recompute_page(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """What to compute again: without the model, only the empty fields, or everything; each with
    what it costs."""
    return _recompute_page(request, source_id)


@router.post("/sources/{source_id}/recompute")
def recompute(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    language, source = language_of(request), sources_of(request).get(source_id)
    how = form["how"] or "plain"
    if how != "plain" and how not in _ONLY:
        return _recompute_page(request, source_id, problem=incomplete(request))
    job: int | None = None
    if how in _ONLY:
        cap = read_cap(form["cap"])
        if cap is not None and not 0 < cap <= MAX_CAP:
            text = translate(language, "source_input.llm_cap_invalid")
            return _recompute_page(request, source_id, form, Problem(422, text, "cap"))
        rule = _cap_rule(request, source, user)
        if rule and (cap is None or (source.llm_cap is not None and cap > source.llm_cap)):
            return _recompute_page(request, source_id, form, Problem(422, rule, "cap"))
        try:
            job = jobs_of(request).recompute(source_id, user.id, cap=cap, only=_ONLY[how])
        except JobOpenError:
            return _to_jobs(source_id, "asked")
        except (LlmOffError, NoProfileError) as error:  # since the form was opened
            is_off = isinstance(error, LlmOffError)
            text = translate(language, "recompute.llm_off" if is_off else "llm_pause.no_profile")
            return _recompute_page(request, source_id, problem=Problem(409, text))
    metadata: MetadataRunner = request.app.state.metadata_runner
    metadata.recompute(source_id)
    return (
        see_other(f"/sources/{source_id}/results#records") if job is None else _to_jobs(source_id)
    )


@router.post("/sources/{source_id}/results/{record_id}/ask")
def ask_again(
    request: Request, user: CurrentUser, source_id: RowId, record_id: SecondId
) -> Response:
    """Have one page read by the model. Where it would only say the same again, the page of the
    result says so."""
    record, source = records_of(request).get(record_id), sources_of(request).get(source_id)
    if record.source_id != source_id:
        raise RecordNotFoundError
    path, note = f"/sources/{source_id}/results/{record_id}", ""
    try:
        prospect = figures_of(request).prospect(record_id)
        task = figures_of(request).task(record_id)
        if prospect != "asks":
            note = f"?note={prospect}"
        elif task is None or task.state != "waiting":  # else the second one of two clicks
            cap = source.llm_cap
            if cap is None and not may_change(source, user):
                cap = USUAL_CAP
            jobs_of(request).recompute(source_id, user.id, cap=cap, only="all", record_id=record_id)
    except JobOpenError:
        pass  # another job will come to it
    except LlmOffError:
        note = "?note=llm_off"
    except NoProfileError:
        note = "?note=no_profile"
    return see_other(f"{path}{note}#ask")

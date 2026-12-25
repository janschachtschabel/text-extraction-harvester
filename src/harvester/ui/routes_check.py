"""The check report of a source: a page that shows all of it, and the same as a file."""

import json
from decimal import Decimal
from typing import Any, Final

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.check_report import Seen, check_report
from harvester.db import Database
from harvester.statistics import Statistics
from harvester.ui.forms import Form, Problem, whole_number
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.llm_words import read_cap
from harvester.ui.metadata_words import json_file
from harvester.ui.session import AdminUser, language_of, see_other, settings_of
from harvester.ui.source_page import sources_of
from harvester.ui.templating import render

router = APIRouter()

_PATH: Final = "/statistics/check"
_PATIENCE: Final = 20.0  # seconds; here somebody waits for a file, not for a page with bars
_COUNTED: Final = {  # the fields of the form, and what they are in the report
    "results": "results",
    "wrong_subject": "wrong_subject",
    "wrong_level": "wrong_level",
    "wrong_license": "wrong_license",
    "not_fitting": "chosen_not_fitting",
    "groups_missing": "groups_missing",
}
_CODES: Final = frozenset(
    key.split(".")[1]
    for key in CATALOGUES["en"]
    if key.startswith("error.") and key.endswith(".what")
)


def _seen(request: Request, form: Form) -> Seen | Problem:
    def problem(name: str) -> Problem:
        return Problem(422, translate(language_of(request), "check.no_number"), name)

    values: dict[str, int | Decimal | None] = {}
    for name, key in _COUNTED.items():
        text = form[name].strip()
        values[key] = whole_number(text)
        if text and values[key] is None:
            return problem(name)
    estimate = read_cap(form["estimate"])
    if estimate == 0 and form["estimate"].strip("0,. "):
        return problem("estimate")
    return Seen(**values, estimate_usd=estimate)  # type: ignore[arg-type]


def _report(request: Request, form: Form, seen: Seen) -> tuple[int, dict[str, Any] | None]:
    """The source with its report; None: its pages are still being counted."""
    source_id = whole_number(form["source"])
    if source_id is None:
        raise HTTPException(404)
    sources_of(request).get(source_id)  # a 404 if it is not there
    statistics: Statistics = request.app.state.statistics
    figures = statistics.figures(source_id, patience=_PATIENCE)
    if figures is None:
        return source_id, None
    database: Database = request.app.state.database
    with database.read() as session:
        with_model = form["model"] == "on"
        now = request.app.state.now()
        return source_id, check_report(
            *(session, source_id, figures, _CODES, now), with_model=with_model, seen=seen
        )


def _as_text(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, ensure_ascii=False)


@router.get(_PATH)
def check(request: Request, _admin: AdminUser) -> Response:
    form = Form.of(request.query_params.multi_items())
    is_shown = form["shown"] == "1"
    problem = report = None
    if is_shown:
        seen = _seen(request, form)
        if isinstance(seen, Problem):
            problem = seen
        else:
            _, report = _report(request, form, seen)
    return render(
        request,
        "check.html",
        problem=problem,
        form=form if is_shown else Form.of([*form.items(), ("model", "on")]),
        sources=[
            (str(one.source.id), one.source.name) for one in sources_of(request).list_sources()
        ],
        counted=list(_COUNTED),
        is_counting=is_shown and problem is None and report is None,
        report=None if report is None else _as_text(report),
        file=f"{_PATH}/report.json?{request.url.query}",
    )


@router.get(f"{_PATH}/report.json")
def check_file(request: Request, _admin: AdminUser) -> Response:
    form = Form.of(request.query_params.multi_items())
    back = see_other(f"{_PATH}?{request.url.query}")
    seen = _seen(request, form)
    if isinstance(seen, Problem):
        return back
    source_id, report = _report(request, form, seen)
    if report is None:
        return back
    day = request.app.state.now().astimezone(settings_of(request).zone).date()
    return json_file(_as_text(report).encode(), f"harvester-check-{source_id}-{day}")

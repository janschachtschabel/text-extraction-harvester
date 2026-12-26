"""The numbers of a source, and of all sources together."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.metadata.definition import Label
from harvester.statistics import Figures, MonthFigure, Spread, Statistics
from harvester.ui.forms import RowId
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import head_values, source_page, sources_of
from harvester.ui.templating import day_text, error_text, render, usd_text

router = APIRouter()

_OF_METADATA: Final = frozenset({"spread", "fields"})  # charts
_FIRST: Final = 7  # rows of a table; the others are folded away
_FIRST_FIELDS: Final = 4  # with a line about their values; the others are folded away
_IN_SHORT: Final = 3  # values of a field in one line
_MAX_VALUE: Final = 80  # letters of a value that is in no list


@dataclass(frozen=True)
class Bar:
    """A row: a name, a number, and how long its bar is."""

    name: str
    number: str
    part: int
    whole: int
    more: str = ""  # a line below the name


@dataclass(frozen=True)
class FieldValues:
    """A field with its values: in a line, and as a table."""

    name: str
    short: str
    rows: Sequence[Bar]


@dataclass(frozen=True)
class Chart:
    """A table with bars, or one for each field; its texts are ``statistics.<key>...``."""

    key: str
    rows: Sequence[Bar] = ()
    since: str | None = None  # the day from which on it counts, if that needs a word
    fields: Sequence[FieldValues] = ()

    @property
    def first_fields(self) -> Sequence[FieldValues]:
        return self.fields if len(self.fields) <= _FIRST_FIELDS + 1 else self.fields[:_FIRST_FIELDS]

    @property
    def other_fields(self) -> Sequence[FieldValues]:
        return self.fields[len(self.first_fields) :]

    @property
    def first(self) -> Sequence[Bar]:
        # Nobody has to open a fold for one row.
        return self.rows if len(self.rows) <= _FIRST + 1 else self.rows[:_FIRST]

    @property
    def others(self) -> Sequence[Bar]:
        return self.rows[len(self.first) :]


def _live_values(request: Request, source_id: int | None) -> dict[str, Any]:
    statistics: Statistics = request.app.state.statistics
    figures = statistics.figures(source_id)
    # Nobody wants metadata there, so nobody misses any.
    no_metadata = source_id is not None and not sources_of(request).get(source_id).with_metadata
    path = "/statistics" if source_id is None else f"/sources/{source_id}/statistics"
    charts = _charts(request, figures) if figures is not None else []
    return {
        "figures": figures,
        "charts": [
            chart
            for chart in charts
            if (chart.rows or chart.fields) and not (no_metadata and chart.key in _OF_METADATA)
        ],
        "live_path": f"{path}/live",
        "source_id": source_id,
    }


def _charts(request: Request, figures: Figures) -> list[Chart]:
    language, user = language_of(request), request.state.visitor

    def bars(rows: Sequence[tuple[str, int]]) -> list[Bar]:
        most = max((number for _, number in rows), default=1)
        return [Bar(name, format_number(language, one), one, most) for name, one in rows]

    pages = [
        (translate(language, f"page_state.{state}"), number)
        for state, number in figures.pages.items()
        if number
    ]
    errors = [(error_text(language, code, "what"), number) for code, number in figures.errors]
    days = [(day_text(request, day), number) for day, number in figures.days]
    since = None if figures.since is None else day_text(request, figures.since)
    charts = [
        Chart("pages", bars(pages)),
        Chart("spread", fields=[_values(language, one) for one in figures.spread if one.values]),
        Chart("fields", _fields(language, figures)),
        Chart("errors", bars(errors)),
        Chart("days", bars(days), since),
        Chart("months", _months(language, figures.months)),
    ]
    if user.role == "admin":
        charts.append(Chart("workers", _workers(language, figures), since))
    return charts


def _fields(language: Language, figures: Figures) -> list[Bar]:
    rows = []
    for one in figures.fields:
        origins = ", ".join(
            f"{_percent(language, number, one.of)} {translate(language, f'origin_badge.{origin}')}"
            for origin, number in one.origins.items()
        )
        if one.of < figures.records:
            origins = " · ".join(
                filter(None, (translate_count(language, "statistics.of", one.of), origins))
            )
        name = one.label.get(language) or one.key
        percent = _percent(language, one.filled, one.of)
        rows.append(Bar(name, percent, one.filled, one.of, origins))
    return rows


def _values(language: Language, one: Spread) -> FieldValues:
    """The values with their bars, whose whole is all pages that can have one."""

    def name_of(value: Label | str) -> str:
        if isinstance(value, Label):
            return value.get(language)
        return value if len(value) <= _MAX_VALUE else f"{value[:_MAX_VALUE]}…"

    def share(number: int) -> str:
        percent = _percent(language, min(number, one.of), one.of)
        return percent.replace(" ", "\N{NO-BREAK SPACE}")  # the sign stays with its number

    def both(number: int) -> str:
        return f"{format_number(language, number)} ({share(number)})"

    named = [(name_of(value), number) for value, number in one.values]
    rows = [Bar(name, both(number), number, one.of) for name, number in named]
    if one.others:  # a page can have several of them, so this is no share of the pages
        number = format_number(language, one.others)
        rows.append(Bar(translate(language, "statistics.others"), number, 0, 0))
    if one.empty:
        rows.append(Bar(translate(language, "statistics.empty"), both(one.empty), 0, 0))
    short = [f"{name} {share(number)}" for name, number in named]
    return FieldValues(one.label.get(language) or one.key, ", ".join(short[:_IN_SHORT]), rows)


def _percent(language: Language, part: int, whole: int) -> str:
    """Rounded, but neither all nor nothing unless it is."""
    percent = round(100 * part / whole)
    if part:
        percent = max(percent, 1)
    if part < whole:
        percent = min(percent, 99)
    return translate(language, "statistics.percent", number=percent)


def _months(language: Language, months: Sequence[MonthFigure]) -> list[Bar]:
    most = max((one.cost for one in months), default=0) or 1
    return [
        Bar(
            translate(language, "statistics.month", month=f"{one.month:%m}", year=one.month.year),
            usd_text(language, one.cost),
            round(1000 * one.cost / most),
            1000,
            translate_count(language, "statistics.calls", one.calls)
            + (f" · {translate(language, 'statistics.unpriced')}" if one.unpriced else ""),
        )
        for one in months
    ]


def _workers(language: Language, figures: Figures) -> list[Bar]:
    most = max((one.read for one in figures.workers), default=1) or 1
    return [
        Bar(
            one.name or translate(language, "statistics.removed_worker"),
            format_number(language, one.read),
            one.read,
            most,
            translate_count(language, "statistics.not_read", one.failed) if one.failed else "",
        )
        for one in figures.workers
    ]


@router.get("/statistics")
def statistics(request: Request, _user: CurrentUser) -> Response:
    return render(request, "statistics.html", **_live_values(request, None))


@router.get("/statistics/live")
def statistics_live(request: Request, _user: CurrentUser) -> Response:
    if not for_live_part(request):
        return see_other("/statistics")
    return render(request, "_statistics.html", **_live_values(request, None))


@router.get("/sources/{source_id}/statistics")
def of_source(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    values = head_values(request, source_id, "statistics") | _live_values(request, source_id)
    return source_page(request, "source_statistics.html", values)


@router.get("/sources/{source_id}/statistics/live")
def of_source_live(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    sources_of(request).get(source_id)
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/statistics")
    return render(request, "_statistics.html", **_live_values(request, source_id))

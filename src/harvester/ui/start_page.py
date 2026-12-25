"""What the start page says, in the order in which somebody asks: what needs me, what is running,
what has changed, and what comes next. Each part is short, whatever the number of sources."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.queue.store import RunState
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.llm_words import OpenJobs
from harvester.ui.routes_workers import queue_of
from harvester.ui.session import language_of
from harvester.ui.source_list import ListedSource, listed_sources
from harvester.ui.templating import error_text
from harvester.ui.update_report import Report, report_of

_MOST: Final = 5  # rows of a part
_MOST_RUNS: Final = 1000
_READING: Final[tuple[RunState, ...]] = ("active",)


@dataclass(frozen=True)
class Line:
    name: str
    link: str
    text: str
    is_problem: bool = False  # something is broken, and no mere decision is open


@dataclass(frozen=True)
class Part:
    lines: Sequence[Any]
    more: int = 0


@dataclass(frozen=True)
class Next:
    name: str
    link: str
    at: datetime
    every: str  # texts `schedule.<every>`


def _part(lines: Sequence[Any], total: int | None = None) -> Part:
    return Part(lines[:_MOST], max((len(lines) if total is None else total) - _MOST, 0))


def start_values(request: Request, jobs: OpenJobs) -> dict[str, Any]:
    language, listed = language_of(request), listed_sources(request)
    changed = _changed(language, listed)
    planned = _planned(listed)
    return {
        "source_count": len(listed),
        "needs": _needs(language, listed, jobs),
        "running": _running(request, language, listed),
        "changed": _part([one for one in changed if one.parts]),
        "was_updated": bool(changed),
        "planned": _part(planned),
        "was_read": any(one.card.last_run is not None for one in listed),
    }


def _needs(language: Language, listed: Sequence[ListedSource], jobs: OpenJobs) -> Part:
    reasons = {one.job.source_id: one.reason for _, one in jobs.paused}

    def line(one: ListedSource) -> tuple[int, Line]:
        """With how soon it is to be told. A source has one line, with its most urgent reason."""
        source, base = one.card.source, f"/sources/{one.card.source.id}"
        if source.removing_at is None:
            if one.card.ai_paused:
                text = translate(language, "llm_line.paused")
                text = f"{text} {reasons.get(source.id, '')}".strip()
                return 0, Line(source.name, f"{base}/runs#ai", text, is_problem=True)
            if one.update_failed and one.last_update is not None:
                what = error_text(language, one.last_update.error_code or "unknown", "what")
                text = f"{translate(language, 'start_needs.update_failed')} {what}"
                return 1, Line(source.name, f"{base}/runs", text, is_problem=True)
            if one.undecided:
                text = translate_count(language, "start_needs.undecided", one.undecided)
                return 2, Line(source.name, f"{base}?show=news#pages", text)
        is_broken = one.stage == "removal_broken"
        link = "/sources?state=needs" if is_broken else base
        text = translate(language, f"start_needs.{one.stage}")
        return 3, Line(source.name, link, text, is_problem=is_broken)

    waiting = [one for one in listed if one.needs_somebody]
    waiting.sort(key=lambda one: one.card.active_at, reverse=True)
    lines = [found for _, found in sorted(map(line, waiting), key=lambda one: one[0])]
    return _part(lines)


def _running(request: Request, language: Language, listed: Sequence[ListedSource]) -> Part:
    names = {one.card.source.id: one.card.source.name for one in listed}
    lines = []
    reading = set()
    for run in queue_of(request).runs(states=_READING, limit=_MOST_RUNS):
        done, total = (format_number(language, one) for one in (run.total - run.open, run.total))
        link = f"/queue?run={run.id}"
        if run.source_id is not None:
            reading.add(run.source_id)
            link = f"/sources/{run.source_id}/runs"
        text = translate(language, "queue.progress", done=done, total=total)
        lines.append(Line(names.get(run.source_id or 0, run.title), link, text))
    for one in listed:
        source, view = one.card.source, one.open_update
        if source.id in reading:
            continue
        # What the language model does is told in a sentence of its own.
        if view is not None and view.state != "describing":
            state = f"update_waits.{view.waits}" if view.waits else "update_now.finding"
            text = translate(language, state)
        elif one.stage == "searching":
            text = translate(language, "search.running")
        else:
            continue
        lines.append(Line(source.name, f"/sources/{source.id}/runs", text))
    return _part(lines)


def _changed(language: Language, listed: Sequence[ListedSource]) -> list[Report]:
    """The last report of each source, the newest first."""
    views = [one.last_update for one in listed if one.last_update is not None]
    views.sort(key=lambda one: (one.finished_at or one.created_at, one.id), reverse=True)
    return [report_of(language, one) for one in views]


def _planned(listed: Sequence[ListedSource]) -> list[Next]:
    found = [
        Next(source.name, f"/sources/{source.id}", source.next_update_at, source.schedule)
        for source in (one.card.source for one in listed)
        if source.next_update_at is not None and source.removing_at is None
    ]
    return sorted(found, key=lambda one: one.at)

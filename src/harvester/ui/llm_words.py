"""What the pages of a source say about the language model: what it would cost and where the texts
go, how its jobs stand, and why one has paused."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.llm.answer import NOTES
from harvester.llm.errors import NoProfileError
from harvester.llm.estimate import Estimate, Estimator
from harvester.llm.figures import Draft, LlmFigures, fills
from harvester.llm.jobs import OPEN, JobService, JobView
from harvester.llm.profiles import ProfileView
from harvester.metadata.service import SetView, offered
from harvester.queue.store import RunState
from harvester.sources.service import SourceView
from harvester.ui.i18n import CATALOGUES, format_number, translate, translate_count
from harvester.ui.metadata_words import metadata_of
from harvester.ui.routes_llm import profiles_of
from harvester.ui.routes_workers import queue_of
from harvester.ui.session import language_of, visitor
from harvester.ui.source_page import may_change
from harvester.ui.templating import cap_text

USUAL_CAP: Final = Decimal(5)  # USD, for a source that has none yet
_MOST_NAMES: Final = 5  # sources in one sentence or list
_NOTE_SIGN: Final = " | "  # between two notes, see `values.as_note`

# What only an admin can solve, on the page of the language models. Everybody sees the same
# sentence (`llm_pause.<reason>`), and then either the way there or whom to tell.
_FOR_ADMINS: Final = frozenset(
    {"no_profile", "no_key", "key_unreadable", "profile_off", "auth", "quota"}
    | {"not_found", "bad_request", "useless"}
)


def jobs_of(request: Request) -> JobService:
    service: JobService = request.app.state.llm_jobs
    return service


def figures_of(request: Request) -> LlmFigures:
    figures: LlmFigures = request.app.state.llm_figures
    return figures


def estimates_of(request: Request) -> Estimator:
    estimator: Estimator = request.app.state.llm_estimates
    return estimator


# The cap


def read_cap(text: str) -> Decimal | None:
    """Empty: none. What is no amount becomes 0, which the service refuses."""
    text = text.strip().removesuffix("USD").strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,9}([.,][0-9]{1,6})?", text):
        return Decimal(0)
    return Decimal(text.replace(",", "."))


# Before the start


@dataclass(frozen=True)
class Offer:
    """What the model would do for a source, and what that costs."""

    state: Literal["ready", "no_fields", "no_profile"]
    pages: int = 0
    profile: ProfileView | None = None  # where the texts go
    profiles: Sequence[ProfileView] = ()  # to choose from
    estimate: Estimate | None = None  # None: there are no pages to ask about

    @property
    def cost(self) -> Decimal | None:
        return self.estimate.cost if self.estimate else None

    @property
    def has_prices(self) -> bool:
        return self.profile is not None and self.profile.price_input is not None


def _usable(
    request: Request, profile_id: int | None
) -> tuple[ProfileView | None, list[ProfileView]]:
    """The profile that a source with this choice would use, and all that can be used."""
    usable = [one for one in profiles_of(request).list() if one.enabled and one.has_key]
    for one in usable:
        if one.for_metadata if profile_id is None else one.id == profile_id:
            return one, usable
    return None, usable


def profile_for(request: Request, profile_id: int | None) -> ProfileView | None:
    """The profile that a source with this choice would use."""
    return _usable(request, profile_id)[0]


def offer_for(request: Request, source_id: int, draft: Draft, pages: int) -> Offer:
    """For ``pages`` that are new, with settings that may not be saved yet."""
    definition = metadata_of(request).get_set(draft.set_id).definition
    if not fills(definition, draft.extension):
        return Offer("no_fields", pages)
    profile, usable = _usable(request, draft.profile_id)
    if profile is None:
        return Offer("no_profile", pages, profiles=usable)
    estimate = None
    if pages:
        try:
            estimate = figures_of(request).estimate(source_id, draft, pages)
        except NoProfileError:  # its key cannot be read any more
            return Offer("no_profile", pages, profiles=usable)
    return Offer("ready", pages, profile, usable, estimate)


def set_for_ai(request: Request, *, but: int | None = None) -> SetView | None:
    """The set to name to somebody who wants AI to fill fields: the default for new sources, or
    if it has none for an AI, the first one that has."""
    sets = offered(metadata_of(request).list_sets())
    sets.sort(key=lambda one: not one.is_default)
    return next((one for one in sets if one.id != but and fills(one.definition, None)), None)


def offer_of(request: Request, source: SourceView, pages: int) -> Offer:
    """The same with the settings that the source has."""
    draft = Draft(source.metadata_set_id, source.extension, source.llm_profile_id)
    return offer_for(request, source.id, draft, pages)


# Jobs


def duration_text(language: Language, seconds: float) -> str:
    if seconds < 90:
        return translate_count(language, "duration.seconds", max(round(seconds), 1))
    if seconds < 90 * 60:
        return translate_count(language, "duration.minutes", round(seconds / 60))
    return translate(
        language, "duration.hours", count=format_number(language, round(seconds / 3600, 1), 1)
    )


def pause_text(language: Language, job: JobView) -> str:
    """Why a job stands still and what to do. A newer reason may have no text yet."""
    reason: str = job.reason or "other"
    if reason == "cap" and not job.calls:
        reason = "cap_small"
    return _known(language, f"llm_pause.{reason}", "llm_pause.other")


def failure_text(language: Language, error: str | None) -> str:
    return _known(language, f"llm_record.{error}", "llm_record.other")


def note_text(language: Language, note: str) -> str:
    """A note on an answer, which is stored in German; what is no such note stays as it is."""
    if language == "de":
        return note
    parts = note.split(_NOTE_SIGN)
    for number, part in enumerate(parts):
        for key, german in NOTES.items():
            if part.startswith(f"{german}: "):
                parts[number] = translate(language, f"answer_note.{key}") + part[len(german) :]
    return _NOTE_SIGN.join(parts)


def _known(language: Language, key: str, fallback: str) -> str:
    return translate(language, key if key in CATALOGUES[language] else fallback)


@dataclass(frozen=True)
class JobCard:
    job: JobView
    duration: str
    reason: str  # of a pause
    for_admins: bool  # only they can solve it
    asks_cap: bool  # to go on it needs a higher one
    next_cap: str
    failure: str  # why some have failed, mostly
    filled: float | None  # fields per page
    per_thousand: Decimal | None  # USD

    @property
    def settled(self) -> int:
        return self.job.records - self.job.waiting


def _card(request: Request, job: JobView, *, with_figures: bool = True) -> JobCard:
    language = language_of(request)
    # With the pauses, as its label says.
    until = job.finished_at or request.app.state.now()
    paid = job.cost is not None and job.done and job.cost
    asks_cap = job.state == "paused" and job.reason == "cap"
    return JobCard(
        job,
        duration_text(language, (until - job.created_at).total_seconds()),
        pause_text(language, job) if job.state == "paused" else "",
        str(job.reason) in _FOR_ADMINS,
        asks_cap,
        cap_text(language, (job.cap or Decimal(0)) + USUAL_CAP) if asks_cap else "",
        failure_text(language, job.error) if job.failed else "",
        figures_of(request).filled_per_page(job.id) if with_figures and job.done else None,
        paid * 1000 / job.done if paid else None,
    )


def job_values(request: Request, source: SourceView) -> dict[str, Any]:
    """The jobs of a source for its page: the open ones and the last one in full, the others as
    lines. A job for a single page is a line once it is over."""
    jobs = jobs_of(request).list(source.id)
    last = next((one for one in jobs if one.kind != "record"), None)
    full = [one for one in jobs if one.state in OPEN or one is last]
    user = visitor(request)
    is_working = any(one.state == "active" or one.reason == "filling" for one in full)
    # The first page that is read brings the job.
    reading: tuple[RunState, ...] = ("active",)
    is_reading = source.llm_enabled and queue_of(request).runs(
        source_id=source.id, states=reading, limit=1
    )
    return {
        "source": source,
        "jobs": [_card(request, one) for one in full],
        "older_jobs": [_card(request, one, with_figures=False) for one in jobs if one not in full],
        "jobs_live": is_working or bool(is_reading),
        "may_raise": user is not None and may_change(source, user),
        "llm_on": source.llm_enabled,
    }


def line_values(request: Request, source: SourceView) -> dict[str, Any]:
    """One line about the model on the page with the results."""
    jobs = jobs_of(request).list(source.id)
    job = next((one for one in jobs if one.state in OPEN), None)
    return {
        "source": source,
        "llm_on": source.llm_enabled,
        "llm_job": _card(request, job, with_figures=False) if job else None,
        "llm_working": job is not None and (job.state == "active" or job.reason == "filling"),
    }


@dataclass(frozen=True)
class OpenJobs:
    """The jobs of all sources that are not over, for the start page and the queue."""

    paused: Sequence[tuple[str, JobCard]]  # each with the name of its source
    more_paused: int
    working: Sequence[tuple[str, int]]  # names and ids of sources
    more_working: int


def open_jobs(request: Request, names: Mapping[int, str]) -> OpenJobs:
    jobs = [one for one in jobs_of(request).list() if one.source_id in names]
    paused = [one for one in jobs if one.state == "paused" and one.reason != "filling"]
    working = dict.fromkeys(one.source_id for one in jobs if one not in paused)
    return OpenJobs(
        [
            (names[one.source_id], _card(request, one, with_figures=False))
            for one in paused[:_MOST_NAMES]
        ],
        max(len(paused) - _MOST_NAMES, 0),
        [(names[one], one) for one in list(working)[:_MOST_NAMES]],
        max(len(working) - _MOST_NAMES, 0),
    )

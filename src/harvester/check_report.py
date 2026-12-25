"""What a source has done, in numbers alone, for somebody outside who is to judge the harvester.

    report = check_report(session, 3, figures, codes, now, with_model=True, seen=Seen(results=10))

It never holds an address, a title, a text, a wish, a message, a key or a note, nor a name of a
source, a user, a worker or a file. So whatever comes from the database is either a number, or one
of the words that this version knows; any other word is counted as "other". ``with_model`` adds
the names of the models and the hosts of their endpoints. ``seen`` is what a person has counted.
"""

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, TypeAliasType, get_args
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from harvester.chat.models import Chat
from harvester.llm.answer import NOTES
from harvester.llm.errors import PauseReason, RecordError
from harvester.llm.models import LlmAnswer, LlmJob, LlmProfile, LlmTask, LlmUsage
from harvester.metadata.definition import SetDefinition
from harvester.metadata.models import MetadataSet, is_set_of
from harvester.proposals.kinds import Selection
from harvester.proposals.models import Proposal
from harvester.queue.models import Run, Task
from harvester.records.models import Record
from harvester.selection.models import Judgement
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Source
from harvester.statistics import Figures
from harvester.updates.models import Update
from harvester.updates.report import Figures as UpdateFigures
from harvester.version import VERSION, commit
from harvester.workers.client import WorkerFeatures
from harvester.workers.models import Worker

FORMAT: Final = 1  # rises when a key gets another meaning
OTHER: Final = "other"
_UPDATES: Final = 10  # the newest ones
_NUMBERS: Final = re.compile(r"\d{1,4}(?:\.\d{1,4}){1,3}", re.ASCII)
_TAKES: Final[Mapping[str, bool | None]] = {"take": True, "leave": False, "unsure": None}
_FEATURES: Final = tuple(
    name for name, one in WorkerFeatures.model_fields.items() if one.default is False
)


@dataclass(frozen=True)
class Seen:
    """What a person has counted; None: nothing was entered."""

    results: int | None = None  # that were looked at
    wrong_subject: int | None = None
    wrong_level: int | None = None
    wrong_license: int | None = None
    chosen_not_fitting: int | None = None
    groups_missing: int | None = None
    estimate_usd: Decimal | None = None  # as it was shown before the start


def check_report(
    session: Session,
    source_id: int,
    figures: Figures,
    codes: Collection[str],
    now: datetime,
    *,
    with_model: bool,
    seen: Seen,
) -> dict[str, Any]:
    """Ready for JSON. ``figures``: those of the source; ``codes``: the known reasons why a page
    was not read. `SourceNotFoundError` for a source that is not there."""
    source = session.get(Source, source_id)
    if source is None:
        raise SourceNotFoundError
    report = {
        "format": FORMAT,
        "made_at": now.isoformat(timespec="minutes"),
        **{"version": VERSION, "commit": commit()},
        "source": _source(session, source),
        "workers": _workers(session),
        "pages": _pages(figures, codes),
        "reading": _reading(session, source_id, now),
        "ai": {
            "metadata": _metadata_calls(session, source_id),
            "selection": _usage(session, source_id, "selection"),
            "chat": _usage(session, source_id, "chat"),
        },
        "fields": _fields(session, figures),
        "selection": _selection(session, source_id),
        "updates": _updates(session, source_id),
        "seen_by_a_person": {name: _plain(value) for name, value in asdict(seen).items()},
    }
    if with_model:
        report["models"] = _models(session, source_id)
    return report


def _plain(value: int | Decimal | None) -> int | float | None:
    return float(value) if isinstance(value, Decimal) else value


def _known_words(alias: TypeAliasType) -> frozenset[str]:
    """Those of a `Literal`, also of the ones inside of it."""
    words: set[str] = set()
    for one in get_args(alias.__value__):
        words |= _known_words(one) if isinstance(one, TypeAliasType) else {one}
    return frozenset(words)


_RECORD_ERRORS: Final = _known_words(RecordError)
_PAUSES: Final = _known_words(PauseReason)


def _by_word(rows: Iterable[tuple[str | None, int]], known: Collection[str]) -> dict[str, int]:
    """The most frequent first."""
    found: Counter[str] = Counter()
    for word, number in rows:
        found[word if word in known and word is not None else OTHER] += number
    return dict(found.most_common())


def _minutes(seconds: float) -> float:
    return round(seconds / 60, 1)


def _source(session: Session, source: Source) -> dict[str, Any]:
    template = session.scalar(select(MetadataSet.builtin_key).where(is_set_of(source)))
    return {
        "number": source.id,
        **{"kind": source.kind, "full_extraction": source.contract},
        **{"max_pages": source.max_pages, "pages_per_minute": source.pages_per_minute},
        "metadata_set": template or "own",
        "ai": source.llm_enabled,
        "limit_usd": _plain(source.llm_cap),
        "schedule": source.schedule,
    }


def _workers(session: Session) -> dict[str, Any]:
    """Those that are switched on."""
    rows = session.scalars(select(Worker).where(Worker.enabled)).all()
    return {
        "number": len(rows),
        # As `workers.service.WorkerView.group`.
        "address_groups": len({one.ip_group or one.address or one.id for one in rows}),
        "with_admin_key": sum(one.role == "admin" for one in rows),
        "versions": dict(
            Counter(
                one.version if one.version and _NUMBERS.fullmatch(one.version) else OTHER
                for one in rows
            ).most_common()
        ),
        "features": {
            name: sum(one.features.get(name) is True for one in rows) for name in _FEATURES
        },
    }


def _pages(figures: Figures, codes: Collection[str]) -> dict[str, Any]:
    pages = figures.pages
    return {
        "found": sum(pages.values()),
        "chosen": sum(pages[one] for one in ("success", "partial", "failed", "unread")),
        "read": pages["success"],
        "read_in_part": pages["partial"],
        "failed": pages["failed"],
        "not_read_yet": pages["unread"],
        "held_back_by_ai": pages["kept_back"],
        "not_chosen": pages["unselected"],
        "gone": pages["gone"],
        "failed_by_reason": _by_word(figures.errors, codes),
    }


def _reading(session: Session, source_id: int, now: datetime) -> dict[str, Any]:
    """Of all runs, from the start of each one to its end, pauses included."""
    states: dict[int, dict[str, int]] = {}
    tasks = (
        select(Task.run_id, Task.state, func.count())
        .join(Run, Run.id == Task.run_id)
        .where(Run.source_id == source_id)
        .group_by(Task.run_id, Task.state)
    )
    for run_id, state, number in session.execute(tasks):
        states.setdefault(run_id, {})[state] = number
    runs = session.scalars(select(Run).where(Run.source_id == source_id)).all()
    read = failed = 0
    seconds = 0.0
    for run in runs:
        counts = states.get(run.id) or (run.counts or {}).get("states", {})
        read += counts.get("done", 0) + counts.get("partial", 0)
        failed += counts.get("failed", 0)
        seconds += ((run.finished_at or now) - run.created_at).total_seconds()
    return {
        **{"runs": len(runs), "pages_read": read, "pages_failed": failed},
        "minutes": _minutes(seconds),
        "pages_per_minute": round(60 * read / seconds, 1) if seconds > 0 else None,
    }


def _metadata_calls(session: Session, source_id: int) -> dict[str, Any]:
    jobs = session.scalars(select(LlmJob).where(LlmJob.source_id == source_id)).all()
    errors = (
        select(LlmTask.error, func.count())
        .join(LlmJob, LlmJob.id == LlmTask.job_id)
        .where(LlmJob.source_id == source_id, LlmTask.state == "failed")
        .group_by(LlmTask.error)
    )
    ended = [(one.finished_at - one.created_at).total_seconds() for one in jobs if one.finished_at]
    paused = Counter(one.reason for one in jobs if one.state == "paused")
    return {
        "jobs": len(jobs),
        "pages_answered": sum(one.done for one in jobs),
        "pages_without_a_call": sum(one.skipped for one in jobs),
        "pages_failed": sum(one.failed for one in jobs),
        "calls": sum(one.calls for one in jobs),
        "tokens_input": sum(one.tokens_input for one in jobs),
        "tokens_cached": sum(one.tokens_cached for one in jobs),
        "tokens_output": sum(one.tokens_output for one in jobs),
        "cost_usd": round(float(sum(one.cost or 0 for one in jobs)), 6),
        "some_without_prices": any(one.calls and one.cost is None for one in jobs),
        "minutes": _minutes(sum(ended)),
        "failed_by_reason": _by_word(
            [(one, number) for one, number in session.execute(errors)], _RECORD_ERRORS
        ),
        "paused_by_reason": _by_word(paused.items(), _PAUSES),
        "values_refused_by_reason": _refused(session, source_id),
    }


def _refused(session: Session, source_id: int) -> dict[str, int]:
    """Values of the last answers that did not count: one for each field and reason. Of a note
    only its known beginning is looked at, as the words of the page stand behind it."""
    query = (
        select(LlmAnswer.answer)
        .join(Record, Record.id == LlmAnswer.record_id)
        .where(Record.source_id == source_id)
    )
    found: Counter[str] = Counter()
    for answer in session.scalars(query):
        for said in answer.values():
            note = said.get("note") if isinstance(said, dict) else None
            if note:
                # Several are joined with a bar, see `metadata.values.as_note`.
                parts = str(note).split(" | ")
                found.update(
                    key for key, text in NOTES.items() if any(one.startswith(text) for one in parts)
                )
    return dict(found.most_common())


def _usage(session: Session, source_id: int, purpose: str) -> dict[str, Any]:
    usage = LlmUsage
    # A chat may have begun before its source was there.
    mine = select(Chat.id).where(Chat.source_id == source_id)
    row = session.execute(
        select(
            *(func.count(), func.sum(usage.tokens_input), func.sum(usage.tokens_cached)),
            *(func.sum(usage.tokens_output), func.sum(usage.cost), func.count(usage.cost)),
        ).where(
            usage.purpose == purpose,
            or_(usage.source_id == source_id, usage.chat_id.in_(mine)),
        )
    ).one()
    calls, tokens_input, tokens_cached, tokens_output, cost, priced = row
    return {
        "calls": calls,
        "tokens_input": tokens_input or 0,
        "tokens_cached": tokens_cached or 0,
        "tokens_output": tokens_output or 0,
        "cost_usd": round(float(cost or 0), 6),
        "some_without_prices": priced < calls,
    }


def _fields(session: Session, figures: Figures) -> list[dict[str, Any]]:
    """Only the fields of the templates have names; a field that somebody has made may be called
    after anything."""
    shipped: set[str] = set()
    for raw in session.scalars(
        select(MetadataSet.definition).where(MetadataSet.builtin_key.is_not(None))
    ):
        one = SetDefinition.model_validate(raw)
        shipped.update(field.key for field in one.fields)
        shipped.update(field.key for extension in one.extensions for field in extension.fields)
    rows = []
    for number, field in enumerate(figures.fields, 1):
        rows.append(
            {
                "field": field.key if field.key in shipped else f"own field {number}",
                "filled": field.filled,
                "of": field.of,
                "origins": dict(field.origins),
            }
        )
    return rows


def _selection(session: Session, source_id: int) -> dict[str, Any] | None:
    """The last judgement of the AI, and what a user has changed about it."""
    row = session.execute(
        select(Judgement, Proposal)
        .join(Proposal, Proposal.judgement_id == Judgement.id)
        .where(Judgement.source_id == source_id, Proposal.kind == "selection")
        .order_by(Proposal.id.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    judgement, proposal = row
    lines = Selection.model_validate(proposal.payload).lines
    verdicts: dict[str, dict[str, int]] = {}
    for line in lines:
        one = verdicts.setdefault(line.verdict, {"groups": 0, "pages": 0})
        one["groups"] += 1
        one["pages"] += line.pages
    changed = [one for one in lines if one.proposed is not None and one.choice != one.proposed]
    numbers = {one.number for one in changed}
    singles = [
        single
        for line in lines
        if line.number not in numbers
        for single in line.singles
        if single.take != _TAKES[single.verdict]
    ]
    ended = judgement.finished_at
    return {
        **{"among": judgement.among, "state": proposal.state},
        "minutes": None
        if ended is None
        else _minutes((ended - judgement.created_at).total_seconds()),
        "stopped_at_limit": judgement.progress.get("is_limited") is True,
        "by_verdict": verdicts,
        "groups_changed": len(changed),
        "pages_in_changed_groups": sum(one.pages for one in changed),
        "single_pages_changed": len(singles),
    }


def _updates(session: Session, source_id: int) -> list[dict[str, Any]]:
    """The newest first."""
    names = [one.name for one in fields(UpdateFigures)]
    query = (
        select(Update, LlmJob)
        .outerjoin(LlmJob, LlmJob.id == Update.llm_job_id)
        .where(Update.source_id == source_id)
        .order_by(Update.id.desc())
        .limit(_UPDATES)
    )
    return [
        {
            **{"started_by": update.trigger, "state": update.state, "all_pages": update.read_all},
            **{name: int(update.counts.get(name, 0)) for name in names},
            "ai_calls": 0 if job is None else job.calls,
            "ai_cost_usd": 0 if job is None or job.cost is None else round(float(job.cost), 6),
        }
        for update, job in session.execute(query)
    ]


def _models(session: Session, source_id: int) -> list[dict[str, str | None]]:
    jobs = select(LlmJob.profile_id).where(LlmJob.source_id == source_id)
    calls = select(LlmUsage.profile_id).where(LlmUsage.source_id == source_id)
    query = select(LlmProfile).where(or_(LlmProfile.id.in_(jobs), LlmProfile.id.in_(calls)))
    return [
        {
            "model": one.model,
            "host": urlsplit(one.base_url).hostname,
            "reasoning_effort": one.reasoning_effort,
        }
        for one in session.scalars(query.order_by(LlmProfile.id))
    ]

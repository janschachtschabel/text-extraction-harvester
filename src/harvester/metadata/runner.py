"""Computes the metadata of the records that are due, in a thread of its own.

    runner.start()      # after the migration
    runner.stop()       # what is due stays due for the next start

It takes a portion of one source at a time, in turn, and holds no transaction while it computes.
A result is stored only if the settings of the source and the record are still those it was made
of; else the record stays due. So a result may also come late, and in any order.

The other methods use the database and block, so async code calls them in a thread.
"""

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from threading import Event, Thread
from typing import Any, Final

import structlog
from sqlalchemy import and_, bindparam, case, func, select, update
from sqlalchemy.orm import Session

from harvester import disk
from harvester.db import Database
from harvester.llm.models import LlmAnswer
from harvester.metadata.engine import Computed, compute
from harvester.metadata.models import ManualValue, RecordMetadata, mark_due
from harvester.metadata.page_values import Facts
from harvester.metadata.service import MetadataService, Recipe, Tools
from harvester.previews.models import Preview
from harvester.previews.paths import path_of
from harvester.queue.models import Run
from harvester.records.models import Record
from harvester.records.service import is_stale
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.updates.report import CONTENT, TITLE, Difference, store_differences, value_of

LOOK_EVERY: Final = 1.0  # seconds; a run stores results without a word to this thread
TRY_AGAIN: Final = 60.0  # seconds after an error, such as a locked database
_PORTION: Final = 500  # records between two transactions
_MARKED: Final = 2000  # records in one transaction

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Job:
    record_id: int
    revision: int
    facts: Facts
    manual: Mapping[str, Any]
    set_id: int
    set_version: int
    tools: Tools
    fingerprint: str | None  # None: with an older version of the set than the source has now


class MetadataRunner:
    """Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        metadata: MetadataService,
        now: Callable[[], datetime],
        *,
        has_room: disk.HasRoom = lambda: True,
    ) -> None:
        self._database = database
        self._has_room = has_room
        self.metadata = metadata
        self._now = now
        self._last_source = 0
        self._aside: dict[int, float] = {}  # sources with an error, and when to try them again
        self._wake = Event()
        self._stopping = Event()
        # A daemon, so that it never holds up the end of the process.
        self._thread = Thread(target=self._work, name="metadata", daemon=True)

    # For the server

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    # For the pages

    def wake(self) -> None:
        """Look for records that are due now and not only in a second."""
        self._wake.set()

    def recompute(self, source_id: int) -> int:
        """Have the records that are out of date (`RecordService.stale_count`) computed again;
        returns their number."""
        self._aside.pop(source_id, None)
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            recipe = self.metadata.recipe(session, source)
        stale = is_stale(recipe)
        if recipe.with_words:  # those of before there were rules do not know yet what is missing
            stale |= and_(RecordMetadata.state == "done", RecordMetadata.words.is_(None))
        query = select(RecordMetadata.record_id).join(Record)
        query = query.where(Record.source_id == source_id, stale)
        count = last = 0
        while True:
            with self._database.write() as session:
                # In order: the thread may have computed the first ones with even newer settings.
                some = query.where(RecordMetadata.record_id > last)
                some = some.order_by(RecordMetadata.record_id).limit(_MARKED)
                ids = session.scalars(some).all()
                if not ids:
                    break
                of_these = Record.id.between(ids[0], ids[-1])
                mark_due(session, query.where(of_these))
            count, last = count + len(ids), ids[-1]
            self.wake()
        _log.info("metadata_recompute", source_id=source_id, records=count)
        return count

    # The thread

    def _work(self) -> None:
        was_full = False
        while not self._stopping.is_set():
            self._wake.clear()
            if not self._has_room():
                if not was_full:
                    _log.warning("metadata_disk_full", again_in_seconds=TRY_AGAIN)
                was_full = True
                self._wake.wait(TRY_AGAIN)
                continue
            was_full = False
            pause = LOOK_EVERY
            try:
                while not self._stopping.is_set() and self._compute_some():
                    pass
            except Exception:
                _log.exception("metadata_failed", again_in_seconds=TRY_AGAIN)
                pause = TRY_AGAIN
            if not self._stopping.is_set():
                self._wake.wait(pause)

    def _compute_some(self) -> bool:
        """One portion; False if nothing is due. A source with an error waits, and the others go
        on."""
        with self._database.read() as session:
            source_id = self._next_source(session)
        if source_id is None:
            return False
        self._last_source = source_id
        try:
            self._compute_portion(source_id)
        except Exception:
            _log.exception("metadata_failed", source_id=source_id, again_in_seconds=TRY_AGAIN)
            self._aside[source_id] = time.monotonic() + TRY_AGAIN
        return True

    def _compute_portion(self, source_id: int) -> None:
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                return
            recipe = self.metadata.recipe(session, source)
            jobs = _jobs(session, self.metadata, source_id, recipe)
        results: list[tuple[_Job, Computed | None]] = []
        for job in jobs:
            if self._stopping.is_set():
                break
            results.append((job, _computed(recipe, job)))
        self._store(source_id, recipe, results)

    def _next_source(self, session: Session) -> int | None:
        """The one after the last one, so that a large source does not hold up the others."""
        query = select(func.min(Record.source_id)).select_from(RecordMetadata).join(Record)
        now = time.monotonic()
        # A copy, since `recompute` takes one out in another thread.
        aside = [one for one, until in self._aside.copy().items() if until > now]
        query = query.where(RecordMetadata.state == "due", Record.source_id.not_in(aside))
        found = session.scalar(query.where(Record.source_id > self._last_source))
        return found or session.scalar(query)

    def _store(
        self, source_id: int, recipe: Recipe, results: Sequence[tuple[_Job, Computed | None]]
    ) -> None:
        done = [
            {
                **{"record": job.record_id, "seen": job.revision, "new_set": job.set_id},
                **{"new_version": job.set_version, "new_fingerprint": job.fingerprint},
                "new_values": {key: value.dump() for key, value in computed.values.items()},
                "new_notes": computed.notes,
                "new_words": computed.words,
                "now": self._now(),
            }
            for job, computed in results
            if computed is not None
        ]
        broken = [
            {"record": job.record_id, "seen": job.revision}
            for job, computed in results
            if computed is None
        ]
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None:
                return
            if self.metadata.recipe(session, source).fingerprint != recipe.fingerprint:
                return
            store_differences(session, _differences(session, done), self._now())
            if done:
                session.connection().execute(_DONE, done)
            if broken:
                session.connection().execute(_BROKEN, broken)


_ROW: Final = RecordMetadata.__table__.c
_STILL: Final = (
    update(RecordMetadata)
    .where(_ROW.record_id == bindparam("record"), _ROW.revision == bindparam("seen"))
    .where(_ROW.state == "due")
)
_DONE: Final = _STILL.values(
    state="done",
    set_id=bindparam("new_set"),
    set_version=bindparam("new_version"),
    fingerprint=bindparam("new_fingerprint"),
    values=bindparam("new_values", type_=_ROW["values"].type),
    notes=bindparam("new_notes", type_=_ROW.notes.type),
    words=bindparam("new_words", type_=_ROW.words.type),
    computed_at=bindparam("now", type_=_ROW.computed_at.type),
    changed_at=case(
        (
            _ROW["values"] != bindparam("new_values", type_=_ROW["values"].type),
            bindparam("now", type_=_ROW.computed_at.type),
        ),
        else_=_ROW.changed_at,
    ),
    keeps_version=False,
    cause_run_id=None,
)
# It keeps what it had, and without a fingerprint it counts as out of date.
_BROKEN: Final = _STILL.values(
    state="done", fingerprint=None, keeps_version=False, cause_run_id=None
)


def _differences(session: Session, done: Sequence[Mapping[str, Any]]) -> list[Difference]:
    """What the new values change, before they are stored: of the records that a run has read anew
    (`mark_due`), but not of those that this run has read for the first time."""
    row = RecordMetadata
    before = {
        one.record_id: one
        for one in session.execute(
            select(row.record_id, row.revision, row.cause_run_id, row.fingerprint, row.values)
            .join(Record, Record.id == row.record_id)
            .join(Run, Run.id == row.cause_run_id)
            .where(row.record_id.in_([one["record"] for one in done]))
            .where(row.state == "due", row.computed_at.is_not(None))
            .where(Record.first_read_at < Run.created_at)
        )
    }
    asked = _asked_before(session, before)
    found = []
    for one in done:
        known = before.get(one["record"])
        if known is None or known.revision != one["seen"]:
            continue
        old, new = known.values, one["new_values"]
        keys = [*old, *(key for key in new if key not in old)]
        if known.fingerprint != one["new_fingerprint"]:
            # What only one of two sets has says nothing about the page.
            keys = [key for key in old if key in new]
        for key in keys:
            sides = _side(old.get(key)), _side(new.get(key))
            # A field with one of these keys would repeat what the reading has noted.
            if value_of(sides[0]) == value_of(sides[1]) or key in (CONTENT, TITLE):
                continue
            is_answer = sides[0] is None and (sides[1] or {}).get("origin") == "llm"
            if is_answer and known.record_id not in asked:
                continue  # nobody knows what it would have said about the page of before
            found.append(Difference(known.record_id, known.cause_run_id, key, *sides))
    return found


def _asked_before(session: Session, record_ids: Collection[int]) -> set[int]:
    """Those of the records about which a language model had answered before the run that has read
    them now."""
    query = (
        select(LlmAnswer.record_id)
        .join(RecordMetadata, RecordMetadata.record_id == LlmAnswer.record_id)
        .join(Run, Run.id == RecordMetadata.cause_run_id)
        .where(LlmAnswer.record_id.in_(record_ids))
        .where(func.coalesce(LlmAnswer.first_at, LlmAnswer.at) < Run.created_at)
    )
    return set(session.scalars(query))


def _side(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """One side of a `Change`, from `Value.dump`."""
    if value is None or value.get("value") is None:
        return None
    return {name: value[name] for name in ("value", "label", "origin") if name in value}


def facts_of(
    session: Session, recipe: Recipe, record_ids: Collection[int]
) -> dict[int, tuple[Facts, dict[str, Any]]]:
    """What is stored of these records of the source that has the ``recipe``, by their ids, each
    with the values that users have set. An answer of the LLM to an older text counts, too, but
    not where it quotes that text: a licence may have gone since."""
    rows = session.execute(
        select(
            *(Record.id, Record.content_hash, Page.url, Page.extra, Record.final_url),
            *(Record.title, Record.language, Record.page_data, Record.selected_values),
            Preview.token,
        )
        .select_from(Record)
        .join(Page)
        .outerjoin(Preview, and_(Preview.record_id == Record.id, Preview.bytes.is_not(None)))
        .where(Record.id.in_(record_ids))
    ).all()
    manual: dict[int, dict[str, Any]] = {row.id: {} for row in rows}
    for one in session.scalars(select(ManualValue).where(ManualValue.record_id.in_(manual))):
        manual[one.record_id][one.key] = one.value
    hashes = {row.id: row.content_hash for row in rows}
    answers: dict[int, dict[str, dict[str, Any]]] = {}
    given = select(
        LlmAnswer.record_id, LlmAnswer.stage, LlmAnswer.content_hash, LlmAnswer.answer
    ).where(LlmAnswer.record_id.in_(record_ids))
    for record_id, stage, content_hash, answer in session.execute(given.order_by(LlmAnswer.stage)):
        if content_hash != hashes.get(record_id):
            answer = {key: one for key, one in answer.items() if not one.get("quote")}
        answers.setdefault(record_id, {})[stage] = answer
    found = {}
    for row in rows:
        imported: dict[str, dict[str, str]] = {}
        for column, key in recipe.import_map.items():
            if cell := (row.extra or {}).get(column):
                imported.setdefault(key, {})[column] = cell
        # A document has no title of its own, but the worker finds one, as it does for the language.
        page_data = dict(row.page_data)
        for name in ("title", "language"):
            page_data[name] = page_data.get(name) or getattr(row, name)
        facts = Facts(
            url=row.url,
            final_url=row.final_url,
            page_data=page_data,
            imported=imported,
            selected={
                key: value for key, value in row.selected_values.items() if key in recipe.selected
            },
            fixed=recipe.fixed_values,
            answers=answers.get(row.id, {}),
            screenshot=path_of(row.token) if row.token else None,
            preview=recipe.preview,
            value_map=recipe.value_map,
        )
        found[row.id] = facts, manual[row.id]
    return found


def _jobs(
    session: Session, metadata: MetadataService, source_id: int, recipe: Recipe
) -> list[_Job]:
    row = RecordMetadata
    rows = session.execute(
        select(row.record_id, row.revision, row.keeps_version, row.set_id, row.set_version)
        .join(Record)
        .where(row.state == "due", Record.source_id == source_id)
        .order_by(row.record_id)
        .limit(_PORTION)
    ).all()
    facts = facts_of(session, recipe, [one.record_id for one in rows])
    jobs = []
    for one in rows:
        now = made = recipe.set_id, recipe.set_version
        if one.keeps_version and one.set_id is not None:
            made = one.set_id, one.set_version
        jobs.append(
            _Job(
                *(one.record_id, one.revision, *facts[one.record_id], *made),
                recipe.tools if made == now else metadata.tools(session, *made),
                recipe.fingerprint if made == now else None,
            )
        )
    return jobs


def _computed(recipe: Recipe, job: _Job) -> Computed | None:
    """None after an error, which must not hold up the other records."""
    tools = job.tools
    try:
        return compute(
            *(tools.definition, recipe.extension, job.facts, job.manual, tools.matchers),
            with_words=recipe.with_words,
        )
    except Exception:
        _log.exception("record_metadata_failed", record_id=job.record_id)
        return None

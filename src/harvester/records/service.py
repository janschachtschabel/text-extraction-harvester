"""What was read: how a result becomes a record, and the records as users see them.

All methods use the database and block, so async code calls them in a thread.
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import (
    ColumnElement,
    and_,
    exists,
    false,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Session

from harvester.db import Database, contains, in_address
from harvester.llm.jobs import add_for_run
from harvester.llm.models import LlmJob, LlmTask
from harvester.metadata.definition import KEY, FieldDef
from harvester.metadata.engine import (
    Value,
    ValueOrigin,
    corrected,
    extension_of,
    role_of,
    settled,
    version_in,
)
from harvester.metadata.errors import FieldNotFoundError, MetadataValueError, ValueProblem
from harvester.metadata.models import ManualValue, MetadataSet, RecordMetadata, mark_due
from harvester.metadata.page_values import own_image
from harvester.metadata.service import MetadataService, Recipe, Tools
from harvester.metadata.values import read_boolean, read_number
from harvester.previews.service import want_preview
from harvester.queue.models import Run, Task
from harvester.queue.store import PAGE_GONE
from harvester.records.models import Record, RecordText
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.updates.models import Change
from harvester.updates.report import (
    CONTENT,
    Difference,
    content_difference,
    store_differences,
)
from harvester.updates.report import TITLE as TITLE_KEY
from harvester.workers.client import PageData, PageResult

type RecordStatus = Literal["new", "changed", "unchanged"]
type RecordState = Literal["success", "partial"]
type PageFields = dict[str, str | list[str] | None]

PAGE_SIZE: Final = 50
# What pages declare about themselves, in the order of the exports. Some come from inner objects.
PAGE_FIELDS: Final = (
    *("title", "description", "keywords", "authors", "language"),
    *("license", "license_url", "license_source", "image"),
    *("published", "modified", "site_name", "canonical_url"),
)
SAME_TEXT: Final = "same_text"  # the error code of a page behind an error page
_MOST_THE_SAME: Final = 3
TITLE: Final = func.coalesce(Record.title, Page.title)  # else the one it was found with


class RecordNotFoundError(Exception):
    """There is no such record."""

    def __init__(self) -> None:
        super().__init__("no such record")


# Storing


def store_result(session: Session, task: Task, result: PageResult) -> None:
    """The ``ResultHandler`` of the queue. A failure leaves the record as it is; that it is old
    then follows from the ``read_state`` of its page. A partial reading that has lost most of the
    text counts as a failure: it is rather a login page or an empty frame than a new text. So does
    a text that some other pages of the run have got instead of their own: it is that of an error
    page, though the website says that all is well. The task says so then, too."""
    page = None if task.page_id is None else session.get(Page, task.page_id)
    if page is None:
        return
    now = task.finished_at
    assert now is not None  # noqa: S101 - the queue has just finished it
    code = result.error_code
    state: str = result.status
    if state == "partial" and _has_lost_most(session, page, result):
        state, code = "failed", code or "content_too_short"
    if state != "failed":
        texts = _texts(session, page, result)
        if _is_error_page(session, task.run_id, *texts):
            state = task.state = "failed"
            code = task.error_code = SAME_TEXT
    if state != "failed":
        _comes_back(session, page, now)
        _store(session, page, task.run_id, result, texts, now)
        # A discovery that has seen the page since may have brought the date of a newer text.
        if task.sent_at is None or page.last_seen_at <= task.sent_at:
            # What looks like an error page is read again, whatever date the website names.
            is_shared = _have_got(session, task.run_id, texts[1])
            page.read_lastmod = None if is_shared else page.lastmod
    elif _says_gone(result):
        code = task.error_code = PAGE_GONE
        if page.gone_at is None:
            page.gone_at, page.gone_by = now, "answer"
    page.read_at, page.read_state, page.error_code = now, state, code


def _says_gone(result: PageResult) -> bool:
    """Whether the website says that there is no such page any more."""
    if result.status != "failed" or result.error_code == "bot_protection":
        return False
    return result.data is not None and result.data.upstream_status in (404, 410)


def _texts(session: Session, page: Page, result: PageResult) -> tuple[str | None, str]:
    """The hashes of the text that the record has, if there is one, and of the new one."""
    content = "" if result.data is None else result.data.content or ""
    query = select(Record.id, Record.text_hash).where(Record.page_id == page.id)
    known = session.execute(query).one_or_none()
    if known is None:
        return None, _text_hash(content)
    before = known.text_hash
    if before is None:  # it was read before there was this column
        old = select(RecordText.content).where(RecordText.record_id == known.id)
        before = _text_hash(session.scalars(old).one())
    return before, _text_hash(content)


def _text_hash(content: str) -> str:
    return hashlib.sha256(" ".join(content.split()).encode("utf-8", "replace")).hexdigest()


def _have_got(session: Session, run_id: int, text: str) -> bool:
    """Whether the run has put this text in the place of another at `_MOST_THE_SAME` pages."""
    some = select(Record.id).where(*_got_it(run_id, text)).limit(_MOST_THE_SAME)
    return len(session.scalars(some).all()) == _MOST_THE_SAME


def _got_it(run_id: int, text: str) -> tuple[ColumnElement[bool], ...]:
    return Record.run_id == run_id, Record.text_hash == text, Record.replaced_hash.is_not(None)


def _is_error_page(session: Session, run_id: int, before: str | None, after: str) -> bool:
    """Whether the run has put this text in the place of `_MOST_THE_SAME` others already, which
    were not all the same: such as "We will be back soon" at every address. Those that have it are
    read again by the next update, whatever date the website names."""
    if before is None or before == after or not _have_got(session, run_id, after):
        return False
    # In two halves, for the index: a run may have very many of them.
    others = (Record.replaced_hash < before, Record.replaced_hash > before)
    got_it = _got_it(run_id, after)
    if not any(session.scalar(select(exists().where(*got_it, one))) for one in others):
        return False
    # Also those that have had it since an update before.
    pages = select(Record.page_id).where(Record.run_id == run_id, Record.text_hash == after)
    session.execute(
        update(Page)
        .where(Page.id.in_(pages), Page.read_lastmod.is_not(None))
        .values(read_lastmod=None),
        execution_options={"synchronize_session": False},
    )
    return True


def _comes_back(session: Session, page: Page, now: datetime) -> None:
    """A page that answers is not gone, unless a user has taken it out of the list."""
    if page.gone_at is not None and page.gone_by != "list":
        page.gone_at, page.gone_by, page.missed = None, None, 0
        page.moved_at = now
        session.flush()


def _has_lost_most(session: Session, page: Page, result: PageResult) -> bool:
    """Whether the result has fewer than half the words of the record."""
    known = session.scalar(select(Record.word_count).where(Record.page_id == page.id))
    return known is not None and result.data is not None and 2 * result.data.word_count < known


def _store(
    session: Session,
    page: Page,
    run_id: int,
    result: PageResult,
    texts: tuple[str | None, str],
    now: datetime,
) -> None:
    """``texts``: as from `_texts`."""
    data = result.data
    if data is None:
        raise ValueError("a page that was read has no data")
    content = data.content or ""
    page_data = data.metadata or {}
    content_hash = _hash(content, data.title, page_data)
    known = session.execute(
        select(
            *(Record.id, Record.content_hash, Record.final_url, Record.title, Record.word_count),
            *(Record.page_data, Record.selected_values, Record.lost),
        ).where(Record.page_id == page.id)
    ).one_or_none()
    options = session.scalars(select(Run.options).where(Run.id == run_id)).one()
    found = data.structured.values if data.structured else {}
    # Also what was not found, since that tells which selectors the page was read with.
    selected = {key: found.get(name) for name, key in options.get("selector_keys", {}).items()}
    # What may differ without a change that counts is stored fresh each time.
    values: dict[str, Any] = {
        "run_id": run_id,
        "state": result.status,
        "final_url": data.final_url,
        "title": data.title,
        "mode_used": data.mode_used,
        "warnings": list(data.warnings),
        "page_data": page_data,
        "own_image": own_image(page_data) is not None,
        "selected_values": selected,
        "lost": _lost(known, selected, data.warnings),
        "last_checked_at": now,
        "text_hash": texts[1],
        "replaced_hash": None if texts[0] == texts[1] else texts[0],
    }
    is_same = known is not None and known.content_hash == content_hash
    if is_same:
        values["status"] = "unchanged"
    else:
        values |= {
            "status": "new" if known is None else "changed",
            "language": data.language,
            "word_count": data.word_count,
            "format": options["format"],
            "content_type": data.content_type,
            "content_hash": content_hash,
            "last_changed_at": now,
        }
    if known is None:
        first = {"page_id": page.id, "source_id": page.source_id, "first_read_at": now}
        record_id = session.scalars(
            insert(Record).values(values | first).returning(Record.id)
        ).one()
        session.execute(insert(RecordText).values(record_id=record_id, content=content))
        session.execute(insert(RecordMetadata).values(record_id=record_id, state="due"))
        want_preview(session, record_id, now)
        add_for_run(session, page.source_id, run_id, record_id, now)
        return
    changes = [update(Record).where(Record.id == known.id).values(values)]
    if not is_same:
        _note_changes(session, known.id, run_id, (known.title, known.word_count), data, now)
        text = update(RecordText).where(RecordText.record_id == known.id)
        changes.append(text.values(content=content))
    for change in changes:
        session.execute(change, execution_options={"synchronize_session": False})
    before = (known.final_url, known.page_data, known.selected_values)
    if not is_same or before != (data.final_url, page_data, selected):
        mark_due(session, select(Record.id).where(Record.id == known.id), run_id=run_id)
    want_preview(session, known.id, now)
    if not is_same:
        add_for_run(session, page.source_id, run_id, known.id, now)


# Why a worker says nothing about the places, though they may be there.
_NOT_LOOKED: Final = frozenset(
    {"selectors_timed_out", "selectors_failed", "selectors_skipped_large_page"}
)


def _lost(known: Any, selected: Mapping[str, Any], warnings: Sequence[str]) -> list[str] | None:
    """`Record.lost` after another reading. ``known``: the row of before, or None."""
    if known is None:
        return None
    before = set(known.lost or ())
    if _NOT_LOOKED.isdisjoint(warnings):
        before |= {key for key, value in known.selected_values.items() if value}
        before = {key for key in before if not selected.get(key)}
    return [key for key in selected if key in before] or None


def _note_changes(
    session: Session,
    record_id: int,
    run_id: int,
    before: tuple[str | None, int],
    data: PageData,
    now: datetime,
) -> None:
    """Into the history, before the new text is stored: ``before`` has the title and the number of
    words until now."""
    title, words = before
    found = []
    old = session.scalars(select(RecordText.content).where(RecordText.record_id == record_id)).one()
    new = data.content or ""
    if old.split() != new.split():
        sides = content_difference(old, words, new, data.word_count)
        found.append(Difference(record_id, run_id, CONTENT, *sides))
    if title != data.title:
        found.append(Difference(record_id, run_id, TITLE_KEY, title, data.title))
    store_differences(session, found, now)


def _hash(content: str, title: str | None, page_data: Mapping[str, Any]) -> str:
    """Of what makes a page another one: its text, whatever its line breaks and spaces, and what
    it says about its title, content, authors and licence."""
    fields = page_fields(page_data)
    names = ("description", "keywords", "authors", "license")
    parts = [" ".join(content.split()), title, *(fields[name] for name in names)]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


# Reading


@dataclass(frozen=True)
class RecordFilter:
    """Which records of a source; None: any."""

    text: str | None = None  # somewhere in the address or the title
    status: RecordStatus | None = None
    state: RecordState | None = None
    missing: str | None = None  # the key of a field without a value
    origin: ValueOrigin | None = None  # of at least one value
    field_value: tuple[str, str] | None = None  # the key of a field, and one of its values
    # A call to the LLM for it is still to come, or the last one has failed.
    llm: Literal["waiting", "failed"] | None = None
    changed_since: datetime | None = None  # its text or its metadata, or it is new since then
    # As this run has found it, also when others have read it since; then ``status`` is that of
    # the run, too.
    run_id: int | None = None


@dataclass(frozen=True)
class Neighbours:
    """The place of a record in a list."""

    total: int
    before: int  # it
    is_in: bool  # the list
    previous: int | None
    next: int | None


@dataclass(frozen=True)
class ManualView:
    """What a user has set; ``value`` None: the field stays empty."""

    value: Any
    by: int | None
    at: datetime


@dataclass(frozen=True)
class FieldView:
    """A field of a record. If ``manual`` is there with a value, but ``value.value`` is None, the
    field has changed since and the user's value does not fit it any more."""

    field: FieldDef
    value: Value | None
    note: str | None  # what stood somewhere and was left out
    manual: ManualView | None


@dataclass(frozen=True)
class MetadataView:
    """The metadata of a record, with the fields of the set as they were computed."""

    set_name: str
    set_version: int
    due: bool  # they will be computed in a moment
    stale: bool  # the source would give others now
    computed_at: datetime | None  # None: never yet, so there are only fields
    fields: Sequence[FieldView]
    kept: Mapping[str, ManualView]  # by key; what users have set for fields that are not there


@dataclass(frozen=True)
class RecordRow:
    """A record in a list."""

    id: int
    page_id: int
    source_id: int
    url: str
    title: str | None
    status: RecordStatus  # compared with the reading before
    state: RecordState
    language: str | None
    word_count: int
    first_read_at: datetime
    last_changed_at: datetime
    last_checked_at: datetime
    outdated: bool  # the last attempt failed, so this is from an earlier one
    error_code: str | None  # of the last attempt


@dataclass(frozen=True)
class RecordView(RecordRow):
    """A record with everything that is known."""

    # Since when the website, or the list, has not had the page any more, and why: as in `Page`.
    gone_at: datetime | None
    gone_by: str | None
    run_id: int | None
    final_url: str | None
    format: str
    content_type: str | None
    mode_used: str | None
    warnings: Sequence[str]
    page: PageFields
    imported: Mapping[str, str]  # the columns of an uploaded file
    content: str
    metadata: MetadataView


@dataclass(frozen=True)
class RecordPage:
    items: Sequence[RecordRow]
    total: int
    page: int  # from 1
    pages: int  # at least 1


@dataclass(frozen=True)
class RecordCounts:
    total: int = 0
    new: int = 0  # the first three add up to the total
    changed: int = 0
    unchanged: int = 0
    partial: int = 0
    outdated: int = 0
    due: int = 0  # whose metadata wait to be computed


_OUTDATED: Final = func.coalesce(Page.read_state == "failed", False)
_ROW: Final[tuple[Any, ...]] = (
    *(Record.id, Record.page_id, Record.source_id, Page.url, TITLE, Record.status, Record.state),
    *(Record.language, Record.word_count),
    *(Record.first_read_at, Record.last_changed_at, Record.last_checked_at),
    *(_OUTDATED, Page.error_code),
)


class RecordService:
    """Safe to use from several threads."""

    def __init__(
        self, database: Database, metadata: MetadataService, now: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._metadata = metadata
        self._now = now

    def records(
        self, source_id: int, filter: RecordFilter, page: int = 1, size: int = PAGE_SIZE
    ) -> RecordPage:
        """``size`` of the records, in the order in which they were first read. A ``page`` beyond
        the last one is the last."""
        wanted = _matching(source_id, filter)
        with self._database.read() as session:
            count = select(func.count()).select_from(Record).join(Page).where(*wanted)
            total = session.scalar(count) or 0
            pages = max((total + size - 1) // size, 1)
            page = min(max(page, 1), pages)
            query = (
                select(*_ROW)
                .join_from(Record, Page)
                .where(*wanted)
                .order_by(Record.id)
                .limit(size)
                .offset((page - 1) * size)
            )
            items = [RecordRow(*row) for row in session.execute(query)]
        return RecordPage(items, total, page, pages)

    def neighbours(self, source_id: int, filter: RecordFilter, record_id: int) -> Neighbours:
        """Where a record stands in the list of `records`. It may have left the list, as when what
        was missing has been corrected; the ones around its place are there all the same."""
        wanted = _matching(source_id, filter)

        def of(what: Any, *more: Any) -> Any:
            return select(what).select_from(Record).join(Page).where(*wanted, *more)

        with self._database.read() as session:
            return Neighbours(
                session.scalar(of(func.count())) or 0,
                session.scalar(of(func.count(), Record.id < record_id)) or 0,
                session.scalar(of(Record.id, Record.id == record_id)) is not None,
                session.scalar(of(func.max(Record.id), Record.id < record_id)),
                session.scalar(of(func.min(Record.id), Record.id > record_id)),
            )

    def get(self, record_id: int) -> RecordView:
        more = (Record, Page.gone_at, Page.gone_by, Page.extra, RecordText.content)
        query = select(*_ROW, *more).join_from(Record, Page)
        query = query.join(RecordText, RecordText.record_id == Record.id)
        with self._database.read() as session:
            found = session.execute(query.where(Record.id == record_id)).one_or_none()
            if found is None:
                raise RecordNotFoundError
            *row, record, gone_at, gone_by, extra, content = found
            metadata = _metadata_view(session, _made(session, self._metadata, record))
        values: dict[str, Any] = dict(zip(RecordRow.__dataclass_fields__, row, strict=True))
        for name in ("run_id", "final_url", "format", "content_type", "mode_used", "warnings"):
            values[name] = getattr(record, name)
        return RecordView(
            **values,
            gone_at=gone_at,
            gone_by=gone_by,
            page=page_fields(record.page_data),
            imported=extra or {},
            content=content,
            metadata=metadata,
        )

    def values(self, record_ids: Collection[int]) -> dict[int, dict[str, Value]]:
        """The metadata of these records, for a list; by the keys of the fields."""
        row = RecordMetadata
        query = select(row.record_id, row.values).where(row.record_id.in_(record_ids))
        with self._database.read() as session:
            return {
                record_id: {key: Value.load(one) for key, one in values.items()}
                for record_id, values in session.execute(query)
            }

    def set_manual(self, record_id: int, key: str, raw: object, by: int) -> None:
        """Correct a value, for good: no computation replaces it. ``raw`` is what `normalize` takes;
        nothing at all leaves the field empty on purpose. The field is that of the set with which
        the record was computed. `FieldNotFoundError`, and `MetadataValueError` if anything of
        ``raw`` does not fit."""
        with self._database.write() as session:
            made = self._made(session, record_id)
            field = next((one for one in made.fields() if one.key == key), None)
            if field is None:
                raise FieldNotFoundError
            value, left = corrected(field, raw, made.tools.matchers, made.take_back(session, key))
            if left:
                raise MetadataValueError(value_problem(field, raw), left)
            before = made.values.get(key)
            made.set(session, key, value, by, self._now())
            if role_of(field) == "license":
                version = version_in(field, raw)
                if version or before is None or before.value != value.value:
                    self._set_version(session, made, version, by)
            made.store(session, key, self._now())

    def clear_manual(self, record_id: int, key: str) -> None:
        """Back to the computed value; the version of a licence goes with the licence. Without a
        manual one nothing happens."""
        with self._database.write() as session:
            made = self._made(session, record_id)
            field = next((one for one in made.fields() if one.key == key), None)
            is_set = session.get(ManualValue, (record_id, key)) is not None
            made.reset(session, key)
            if is_set and field is not None and role_of(field) == "license":
                self._set_version(session, made, None, None)
            made.store(session, key, self._now())

    def _set_version(
        self, session: Session, made: "_Made", version: str | None, by: int | None
    ) -> None:
        """What a user has set as the version belongs to the licence of before."""
        for field in made.fields():
            if role_of(field) == "license_version":
                made.reset(session, field.key)
                computed = made.values.get(field.key)
                value, left = corrected(field, version, made.tools.matchers, computed)
                if version and not left:
                    made.set(session, field.key, value, by, self._now())

    def _made(self, session: Session, record_id: int) -> "_Made":
        record = session.get(Record, record_id)
        if record is None:
            raise RecordNotFoundError
        return _made(session, self._metadata, record)

    def stale_count(self, source_id: int) -> int:
        """The records whose metadata were computed with other settings than the source has now,
        without those that wait to be computed anyway."""
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            wanted = is_stale(self._metadata.recipe(session, source))
            query = select(func.count()).select_from(RecordMetadata).join(Record)
            return session.scalar(query.where(Record.source_id == source_id, wanted)) or 0

    def counts(self, source_id: int) -> RecordCounts:
        counts: Counter[str] = Counter()
        query = (
            select(Record.status, Record.state, _OUTDATED, func.count())
            .join_from(Record, Page)
            .where(Record.source_id == source_id)
            .group_by(Record.status, Record.state, _OUTDATED)
        )
        with self._database.read() as session:
            for status, state, outdated, count in session.execute(query):
                names = ["total", status]
                names += ["partial"] if state == "partial" else []
                names += ["outdated"] if outdated else []
                counts.update(dict.fromkeys(names, count))
            due = select(func.count()).select_from(RecordMetadata).join(Record)
            due = due.where(RecordMetadata.state == "due", Record.source_id == source_id)
            counts["due"] = session.scalar(due) or 0
        return RecordCounts(**counts)


@dataclass(frozen=True)
class _Made:
    """The metadata of a record, and the set they were computed with."""

    row: RecordMetadata
    recipe: Recipe  # of the source now
    tools: Tools
    values: dict[str, Value]
    notes: dict[str, str]

    def fields(self) -> list[FieldDef]:
        """Those that the record has, and any other one with a value, as when the source has
        another extension now."""
        definition = self.tools.definition
        chosen = extension_of(definition, self.recipe.extension, self.values)
        fields = {one.key: one for one in definition.fields_for(chosen)}
        for extension in definition.extensions:
            for one in extension.fields:
                if one.key in self.values:
                    fields.setdefault(one.key, one)
        return list(fields.values())

    def take_back(self, session: Session, key: str) -> Value | None:
        """Remove what a user has set, if there is something; returns the computed value."""
        manual, value = session.get(ManualValue, (self.row.record_id, key)), self.values.get(key)
        if manual is not None:
            if manual.value is not None and value is not None and value.value is None:
                self.notes.pop(key, None)  # it says that the manual value does not fit
            session.delete(manual)
            session.flush()
        return value.computed if value and value.origin == "manual" else value

    def set(self, session: Session, key: str, value: Value, by: int | None, now: datetime) -> None:
        """Without one of a user there, see `take_back`."""
        row = ManualValue(record_id=self.row.record_id, key=key, value=value.value, by=by, at=now)
        session.add(row)
        self.values[key] = value

    def reset(self, session: Session, key: str) -> None:
        value = self.take_back(session, key)
        self.values.pop(key, None)
        if value is not None:
            self.values[key] = value

    def store(self, session: Session, key: str, now: datetime) -> None:
        """Store the values after that of the ``key`` has changed. It counts as a change of the
        record for whoever asks for these."""
        session.flush()
        manual = select(ManualValue.key).where(ManualValue.record_id == self.row.record_id)
        keys = session.scalars(manual).all()
        values = settled(self.fields(), self.values, keys, self.tools.matchers)
        dumped = {name: one.dump() for name, one in values.items()}
        if dumped != self.row.values:
            self.row.values, self.row.changed_at = dumped, now
        self.row.notes = self.notes
        self.row.revision += 1
        if key == self.tools.definition.type_field:
            # The fields of another extension have to be computed, but those of a newer version of
            # the set only when the user wants it.
            self.row.keeps_version = self.row.keeps_version or self.row.state == "done"
            self.row.state = "due"


def _made(session: Session, metadata: MetadataService, record: Record) -> _Made:
    row = session.get_one(RecordMetadata, record.id)
    recipe = metadata.recipe(session, session.get_one(Source, record.source_id))
    tools = recipe.tools
    if row.set_id is not None and row.set_version is not None:  # else never yet, or it is removed
        tools = metadata.tools(session, row.set_id, row.set_version)
    values = {key: Value.load(one) for key, one in row.values.items()}
    return _Made(row, recipe, tools, values, dict(row.notes))


def _metadata_view(session: Session, made: _Made) -> MetadataView:
    row, recipe = made.row, made.recipe
    set_id, version = recipe.set_id, recipe.set_version
    if row.set_id is not None and row.set_version is not None:
        set_id, version = row.set_id, row.set_version
    query = select(ManualValue).where(ManualValue.record_id == row.record_id)
    manual = {
        one.key: ManualView(one.value, one.by, one.at)
        for one in session.scalars(query.order_by(ManualValue.key))
    }
    return MetadataView(
        set_name=session.scalars(select(MetadataSet.name).where(MetadataSet.id == set_id)).one(),
        set_version=version,
        due=row.state == "due",
        stale=row.state == "done" and row.fingerprint != recipe.fingerprint,
        computed_at=row.computed_at,
        fields=[
            FieldView(
                one, made.values.get(one.key), made.notes.get(one.key), manual.pop(one.key, None)
            )
            for one in made.fields()
        ],
        kept=manual,
    )


def value_problem(field: FieldDef, raw: object) -> ValueProblem:
    """Why a value does not fit; the kind of the field says the rest."""
    if field.type == "vocabulary":
        return "not_in_list"
    if field.type not in ("text", "long_text"):
        return "invalid"
    lines = raw if isinstance(raw, list) else str(raw).splitlines() if field.multiple else [raw]
    longest = max(len(str(one).strip()) for one in lines)
    return "too_long" if field.max_length and longest > field.max_length else "wrong_form"


def _matching(source_id: int, filter: RecordFilter) -> list[ColumnElement[bool]]:
    wanted = [Record.source_id == source_id]
    if filter.text:
        wanted.append(or_(in_address(Page.url, filter.text), contains(TITLE, filter.text)))
    if filter.run_id is not None:
        wanted.append(_found_by(filter.run_id, filter.status))
    elif filter.status is not None:
        wanted.append(Record.status == filter.status)
    if filter.changed_since is not None:
        computed = and_(
            RecordMetadata.record_id == Record.id,
            RecordMetadata.changed_at >= filter.changed_since,
        )
        since = Record.last_changed_at >= filter.changed_since
        wanted.append(or_(since, exists().where(computed)))
    if filter.state is not None:
        wanted.append(Record.state == filter.state)
    values = RecordMetadata.values
    if filter.missing is not None:
        wanted.append(~_with(filter.missing, _part(values, filter.missing).is_not(None)))
    if filter.origin is not None:
        one = func.json_each(values).table_valued("value")
        here = func.json_extract(one.c.value, "$.origin") == filter.origin
        has = and_(_holds(filter.origin), exists().select_from(one).where(here))
        wanted.append(exists().where(RecordMetadata.record_id == Record.id, has))
    if filter.field_value is not None:
        wanted.append(_with(filter.field_value[0], _has_value(*filter.field_value)))
    if filter.llm is not None:
        task = exists().where(LlmTask.record_id == Record.id, LlmTask.state == filter.llm)
        if filter.llm == "waiting":  # the tasks of a job that was stopped stay as they are
            is_open = LlmJob.state.in_(("active", "paused"))
            task = task.where(LlmJob.id == LlmTask.job_id, is_open)
        wanted.append(task)
    return wanted


def _found_by(run_id: int, status: RecordStatus | None) -> ColumnElement[bool]:
    """The records that a run has found so. ``status`` of a record is that of its last reading, so
    for an older run its moments decide, and the history: a source has one run at a time."""
    begun, ended = (
        select(moment).where(Run.id == run_id).scalar_subquery()
        for moment in (Run.created_at, Run.finished_at)
    )

    def meanwhile(moment: Any) -> ColumnElement[bool]:
        return and_(moment >= begun, or_(ended.is_(None), moment <= ended))

    noted = exists().where(
        Change.record_id == Record.id, Change.run_id == run_id, Change.key.in_((CONTENT, TITLE_KEY))
    )
    new = meanwhile(Record.first_read_at)
    changed = and_(Record.first_read_at < begun, or_(meanwhile(Record.last_changed_at), noted))
    if status == "new":
        return new
    if status == "changed":
        return changed
    if status == "unchanged":
        return and_(Record.run_id == run_id, Record.status == "unchanged")
    return or_(Record.run_id == run_id, new, changed)


def _has_value(key: str, text: str) -> ColumnElement[bool]:
    """Whether the field has this value or, if it takes several, one that is this. A number and
    yes or no may be written in every way that a field reads."""
    each = func.json_each(RecordMetadata.values, _path(key)).table_valued("value", "type")

    def one(value: object, *types: str) -> ColumnElement[bool]:
        here = exists().select_from(each).where(each.c.type.in_(types))
        if not isinstance(value, bool):
            here = here.where(each.c.value == value)
        return and_(_holds(value), here)

    ways = [one(text, "text")]
    if (number := read_number(text.strip())) is not None:
        ways.append(one(number, "integer", "real"))
    if (answer := read_boolean(text.strip())) is not None:
        ways.append(one(answer, "true" if answer else "false"))
    return or_(*ways)


def is_stale(recipe: Recipe) -> ColumnElement[bool]:
    row = RecordMetadata
    return and_(row.state == "done", row.fingerprint.is_distinct_from(recipe.fingerprint))


def _with(key: str, condition: ColumnElement[bool]) -> ColumnElement[bool]:
    """Records whose metadata have this key and meet the condition. A text that is no key would be
    an error in a path."""
    if not re.fullmatch(KEY, key):
        return false()
    return exists().where(RecordMetadata.record_id == Record.id, _holds(key), condition)


def _holds(value: object) -> ColumnElement[bool]:
    """Whether the value stands anywhere in the values. Much faster than to parse them, so it goes
    first."""
    return func.instr(RecordMetadata.values, json.dumps(value)) > 0


def _path(key: str) -> str:
    return f'$."{key}".value'


def _part(values: Any, key: str) -> ColumnElement[Any]:
    return func.json_extract(values, _path(key))


def page_fields(metadata: Mapping[str, Any]) -> PageFields:
    """The `PAGE_FIELDS` of a worker's page metadata. Nobody has checked these, so a value of
    another kind than expected is left out."""
    declared = metadata.get("license")
    license_: Mapping[str, Any] = declared if isinstance(declared, dict) else {}
    images = metadata.get("images")
    urls = [_text(one.get("url")) for one in _listed(images) if isinstance(one, dict)]
    inner: PageFields = {
        "keywords": [one for one in _listed(metadata.get("keywords")) if isinstance(one, str)],
        "authors": [one for one in _listed(metadata.get("authors")) if isinstance(one, str)],
        "license": _text(license_.get("id")) or _text(license_.get("label")),
        "license_url": _text(license_.get("url")),
        "license_source": _text(license_.get("source")),
        "image": next(filter(None, urls), None),
    }
    return {
        name: inner[name] if name in inner else _text(metadata.get(name)) for name in PAGE_FIELDS
    }


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _listed(value: object) -> list[Any]:
    return value if isinstance(value, list) else []

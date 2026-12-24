"""What was read: how a result becomes a record, and the records as users see them.

All methods use the database and block, so async code calls them in a thread.
"""

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import ColumnElement, func, insert, or_, select, update
from sqlalchemy.orm import Session

from harvester.db import Database, contains
from harvester.queue.models import Run, Task
from harvester.records.models import Record, RecordText
from harvester.sources.models import Page
from harvester.workers.client import PageResult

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
TITLE: Final = func.coalesce(Record.title, Page.title)  # else the one it was found with


class RecordNotFoundError(Exception):
    """There is no such record."""

    def __init__(self) -> None:
        super().__init__("no such record")


# Storing


def store_result(session: Session, task: Task, result: PageResult) -> None:
    """The ``ResultHandler`` of the queue. A failure leaves the record as it is; that it is old
    then follows from the ``read_state`` of its page. A partial reading that has lost most of the
    text counts as a failure: it is rather a login page or an empty frame than a new text."""
    page = None if task.page_id is None else session.get(Page, task.page_id)
    if page is None:
        return
    now = task.finished_at
    assert now is not None  # noqa: S101 - the queue has just finished it
    code = None if result.error is None else result.error.code
    state: str = result.status
    if state == "partial" and _has_lost_most(session, page, result):
        state, code = "failed", code or "content_too_short"
    if state != "failed":
        _store(session, page, task.run_id, result, now)
    page.read_at, page.read_state, page.error_code = now, state, code


def _has_lost_most(session: Session, page: Page, result: PageResult) -> bool:
    """Whether the result has fewer than half the words of the record."""
    known = session.scalar(select(Record.word_count).where(Record.page_id == page.id))
    return known is not None and result.data is not None and 2 * result.data.word_count < known


def _store(session: Session, page: Page, run_id: int, result: PageResult, now: datetime) -> None:
    data = result.data
    if data is None:
        raise ValueError("a page that was read has no data")
    content = data.content or ""
    page_data = data.metadata or {}
    content_hash = _hash(content, data.title, page_data)
    known = session.execute(
        select(Record.id, Record.content_hash).where(Record.page_id == page.id)
    ).one_or_none()
    # What may differ without a change that counts is stored fresh each time.
    values: dict[str, Any] = {
        "run_id": run_id,
        "state": result.status,
        "final_url": data.final_url,
        "title": data.title,
        "mode_used": data.mode_used,
        "warnings": list(data.warnings),
        "page_data": page_data,
        "last_checked_at": now,
    }
    is_same = known is not None and known.content_hash == content_hash
    if is_same:
        values["status"] = "unchanged"
    else:
        options = session.scalars(select(Run.options).where(Run.id == run_id)).one()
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
        return
    changes = [update(Record).where(Record.id == known.id).values(values)]
    if not is_same:
        text = update(RecordText).where(RecordText.record_id == known.id)
        changes.append(text.values(content=content))
    for change in changes:
        session.execute(change, execution_options={"synchronize_session": False})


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

    run_id: int | None
    final_url: str | None
    format: str
    content_type: str | None
    mode_used: str | None
    warnings: Sequence[str]
    page: PageFields
    imported: Mapping[str, str]  # the columns of an uploaded file
    content: str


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


_OUTDATED: Final = func.coalesce(Page.read_state == "failed", False)
_ROW: Final[tuple[Any, ...]] = (
    *(Record.id, Record.page_id, Record.source_id, Page.url, TITLE, Record.status, Record.state),
    *(Record.language, Record.word_count),
    *(Record.first_read_at, Record.last_changed_at, Record.last_checked_at),
    *(_OUTDATED, Page.error_code),
)


class RecordService:
    """Safe to use from several threads."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def records(self, source_id: int, filter: RecordFilter, page: int = 1) -> RecordPage:
        """50 of the records, in the order in which they were first read. A ``page`` beyond the
        last one is the last."""
        wanted = _matching(source_id, filter)
        with self._database.read() as session:
            count = select(func.count()).select_from(Record).join(Page).where(*wanted)
            total = session.scalar(count) or 0
            pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
            page = min(max(page, 1), pages)
            query = (
                select(*_ROW)
                .join_from(Record, Page)
                .where(*wanted)
                .order_by(Record.id)
                .limit(PAGE_SIZE)
                .offset((page - 1) * PAGE_SIZE)
            )
            items = [RecordRow(*row) for row in session.execute(query)]
        return RecordPage(items, total, page, pages)

    def get(self, record_id: int) -> RecordView:
        query = select(*_ROW, Record, Page.extra, RecordText.content).join_from(Record, Page)
        query = query.join(RecordText, RecordText.record_id == Record.id)
        with self._database.read() as session:
            found = session.execute(query.where(Record.id == record_id)).one_or_none()
        if found is None:
            raise RecordNotFoundError
        *row, record, extra, content = found
        values: dict[str, Any] = dict(zip(RecordRow.__dataclass_fields__, row, strict=True))
        for name in ("run_id", "final_url", "format", "content_type", "mode_used", "warnings"):
            values[name] = getattr(record, name)
        return RecordView(
            **values,
            page=page_fields(record.page_data),
            imported=extra or {},
            content=content,
        )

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
        return RecordCounts(**counts)


def _matching(source_id: int, filter: RecordFilter) -> list[ColumnElement[bool]]:
    wanted = [Record.source_id == source_id]
    if filter.text:
        wanted.append(or_(contains(Page.url, filter.text), contains(TITLE, filter.text)))
    if filter.status is not None:
        wanted.append(Record.status == filter.status)
    if filter.state is not None:
        wanted.append(Record.state == filter.state)
    return wanted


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

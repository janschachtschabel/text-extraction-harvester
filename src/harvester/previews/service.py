"""Which records need a screenshot, and the pictures: rows in the database and files beside it.

``want_preview`` belongs to the transaction that stores a record. The runner takes the screenshots
that wait; everything else is for the pages. All of it uses the database or the disk and blocks, so
async code calls it in a thread.

A file is written under another name and renamed when it is whole, and only then its row says that
there is a picture. A row that goes, as with its record, leaves its file for the ``sweep``.
"""

import os
import secrets
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain, zip_longest
from pathlib import Path
from typing import Any, Final

import structlog
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    bindparam,
    case,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from harvester import disk
from harvester.db import Database
from harvester.metadata.models import mark_due
from harvester.previews.models import Preview
from harvester.previews.paths import SCREENSHOTS, TOKEN, file_of, path_of
from harvester.queue.ledger import note_site
from harvester.queue.limits import SiteLimit
from harvester.queue.models import Run, SitePause, Task
from harvester.queue.store import site_of
from harvester.records.models import Record
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import is_given_out
from harvester.workers.client import ScreenshotResult

RETRY_WAITS: Final = (30, 120)  # seconds after the first and the second attempt
FILE_MISSING: Final = "file_missing"
_CHUNK: Final = 500  # records in one transaction

_log = structlog.get_logger(__name__)


class DiskFullError(Exception):
    """There is no room for a picture."""


@dataclass(frozen=True)
class Shot:
    """A page that waits for its screenshot, and how its source has it read."""

    record_id: int
    source_id: int
    url: str
    host: str
    contract: bool
    limit: SiteLimit
    content_hash: str
    attempts: int
    workers: frozenset[int] | None = None  # that the source has chosen; None: all


@dataclass(frozen=True)
class PreviewCounts:
    """The screenshots of a source."""

    pictures: int = 0
    bytes: int = 0
    waiting: int = 0
    failed: int = 0
    error: str | None = None  # why, mostly


@dataclass(frozen=True)
class PreviewFile:
    path: Path
    public: bool  # without a login


# Which records


def _needs_one() -> ColumnElement[bool]:
    """Whether the source wants a screenshot for the record; its first view is that of a page, so
    a document has none."""
    kind = func.coalesce(Record.content_type, "text/html")
    return and_(
        or_(kind.like("text/html%"), kind.like("application/xhtml%")),
        case(
            (Source.preview == "screenshot", True),
            (Source.preview == "page_or_screenshot", ~Record.own_image),
            else_=False,
        ),
    )


def _is_there() -> ColumnElement[bool]:
    """Whether the page still belongs to the source, and others get it."""
    return and_(Page.gone_at.is_(None), is_given_out())


_STATE: Final = (
    select(
        *(Record.source_id, Record.content_hash, _needs_one().label("needs_one")),
        *(Preview.content_hash.label("known"), Preview.bytes, Preview.state),
    )
    .select_from(Record)
    .join(Source, Source.id == Record.source_id)
    .outerjoin(Preview, Preview.record_id == Record.id)
    .where(Record.id == bindparam("record"))
)


def want_preview(session: Session, record_id: int, now: datetime) -> None:
    """After a record was stored: have a screenshot taken if it needs one and has none, or has
    that of another text. The picture of one that is not needed any more goes."""
    found = session.execute(_STATE, {"record": record_id}).one()
    here = Preview.record_id == record_id
    if not found.needs_one:
        if found.known is not None:
            session.execute(update(Preview).where(here).values(_removed(now)))
            if found.bytes is not None:  # the metadata may name it
                mark_due(session, select(Record.id).where(Record.id == record_id))
    elif found.known is None:
        session.execute(
            insert(Preview), [_row(record_id, found.source_id, found.content_hash, now)]
        )
    elif found.known != found.content_hash or found.state == "removed":
        waits = _waits(now) | {"content_hash": found.content_hash}
        session.execute(update(Preview).where(here).values(waits))


def _row(record_id: int, source_id: int, content_hash: str, now: datetime) -> dict[str, Any]:
    return _waits(now) | {
        "record_id": record_id,
        "source_id": source_id,
        "token": secrets.token_hex(16),
        "bytes": None,
        "content_hash": content_hash,
    }


def _waits(now: datetime) -> dict[str, Any]:
    return {"state": "waiting", "attempts": 0, "next_attempt": None, "error": None, "at": now}


def _removed(now: datetime) -> dict[str, Any]:
    return _waits(now) | {"state": "removed", "bytes": None}


class PreviewService:
    """Safe to use from several threads, but ``keep`` and ``sweep`` only from one."""

    def __init__(self, database: Database, data_dir: Path, now: Callable[[], datetime]) -> None:
        self._database = database
        self._folder = data_dir / "previews"
        self._now = now

    def _path(self, token: str) -> Path:
        return file_of(self._folder, token)

    # For the runner

    def waiting(self, after: Mapping[int, int], most: int) -> list[Shot]:
        """Of every source at most so many pages that wait and may be tried now, the sources in
        turn. ``after``: by source, the record behind which to look."""
        now = self._now()
        due = and_(
            Preview.state == "waiting",
            or_(Preview.next_attempt.is_(None), Preview.next_attempt <= now),
        )
        some = exists().where(Preview.source_id == Source.id, due)
        found: list[list[Shot]] = []
        with self._database.read() as session:
            sources = session.scalars(
                select(Source)
                # Those of a source that does not want them any more wait for another choice.
                .where(Source.removing_at.is_(None), Source.preview.in_(SCREENSHOTS), some)
                .order_by(Source.id)
            )
            for source in sources.all():
                limit = SiteLimit(source.pages_per_minute, source.pages_at_once)
                chosen = None if source.worker_ids is None else frozenset(source.worker_ids)
                rows = session.execute(
                    select(
                        *(Preview.record_id, Page.url, Preview.content_hash, Preview.attempts),
                    )
                    .select_from(Preview)
                    .join(Record, Record.id == Preview.record_id)
                    .join(Page, Page.id == Record.page_id)
                    .join(Source, Source.id == Preview.source_id)
                    .where(Preview.source_id == source.id, due, _needs_one(), _is_there())
                    .where(Preview.record_id > after.get(source.id, 0))
                    .order_by(Preview.record_id)
                    .limit(most)
                )
                found.append(
                    [
                        Shot(
                            *(record_id, source.id, url, site_of(url) or "", source.contract),
                            *(limit, content_hash, attempts, chosen),
                        )
                        for record_id, url, content_hash, attempts in rows
                    ]
                )
        return [shot for shot in chain(*zip_longest(*found)) if shot is not None]

    def is_disk_full(self) -> bool:
        return disk.is_full(self._folder.parent)

    def keep(self, shot: Shot, content: bytes) -> None:
        """Store the picture. If the page was read again meanwhile and has changed, it is there
        until the next one. `DiskFullError` leaves everything as it is."""
        here = and_(Preview.record_id == shot.record_id, Preview.state != "removed")
        with self._database.read() as session:
            token = session.scalar(select(Preview.token).where(here))
        if token is None:
            return  # the record is gone, or needs none any more
        path = self._path(token)
        try:
            _write(path, content)
        except OSError as error:
            path.with_suffix(".part").unlink(missing_ok=True)
            if disk.is_full_error(error):
                raise DiskFullError from None
            raise
        done = {"state": "done", "attempts": 0, "next_attempt": None, "error": None}
        with self._database.write() as session:
            row = session.scalars(select(Preview).where(here, Preview.token == token)).one_or_none()
            if row is not None:
                if row.bytes is None:  # else the metadata name it already
                    mark_due(session, select(Record.id).where(Record.id == shot.record_id))
                row.bytes = len(content)
                if row.content_hash == shot.content_hash:
                    for name, value in (done | {"at": self._now()}).items():
                        setattr(row, name, value)
        if row is None:
            path.unlink(missing_ok=True)

    def note_visit(self, shot: Shot, sent_at: datetime, result: ScreenshotResult) -> None:
        """What the website said to the visit counts for the harvest pages, too."""
        if result.status != "failed":
            with self._database.read() as session:
                if session.get(SitePause, shot.host) is None:
                    return  # as nearly always
        with self._database.write() as session:
            note_site(session, shot.host, sent_at, result, self._now(), url=shot.url)

    def fail(self, shot: Shot, code: str, *, again: bool) -> None:
        """The attempt has failed. ``again``: another one may help, of which there are three."""
        now, attempts = self._now(), shot.attempts + 1
        values: dict[str, Any] = {"state": "failed", "next_attempt": None}
        if again and attempts <= len(RETRY_WAITS):
            wait = timedelta(seconds=RETRY_WAITS[attempts - 1])
            values = {"state": "waiting", "next_attempt": now + wait}
        with self._database.write() as session:
            session.execute(
                update(Preview)
                .where(
                    Preview.record_id == shot.record_id,
                    Preview.state == "waiting",
                    Preview.content_hash == shot.content_hash,
                )
                .values(values | {"attempts": attempts, "error": code, "at": now})
            )

    def sweep(self) -> None:
        """Make rows and files agree: files without a row go, also those that were broken off, and
        a row whose file is gone, as after a backup was restored, says so."""
        self._folder.mkdir(mode=0o700, exist_ok=True)
        # The files first: a token is stored before there is a file with it. The size follows, but
        # in the same thread.
        files = {path.stem: path for path in self._folder.glob("*/*.webp")}
        others = [one for one in self._folder.glob("*/*") if one.suffix != ".webp"]
        with self._database.read() as session:
            sizes = {token: size for token, size in session.execute(_SIZES)}
        orphans = [path for token, path in files.items() if sizes.get(token) is None]
        for path in (*orphans, *others):
            path.unlink(missing_ok=True)
        lost = [token for token, size in sizes.items() if size is not None and token not in files]
        for start in range(0, len(lost), _CHUNK):
            self._mark_lost(lost[start : start + _CHUNK])
        if orphans or others or lost:
            _log.info("previews_swept", removed=len(orphans) + len(others), missing=len(lost))

    def _mark_lost(self, tokens: list[str]) -> None:
        these = Preview.token.in_(tokens)
        with self._database.write() as session:
            mark_due(session, select(Preview.record_id).where(these))
            session.execute(update(Preview).where(these).values(bytes=None))
            session.execute(
                update(Preview)
                .where(these, Preview.state == "done")
                .values(state="failed", error=FILE_MISSING, at=self._now())
            )

    # For the pages

    def find(self, token: str) -> PreviewFile | None:
        """The picture with this address."""
        if not TOKEN.fullmatch(token):
            return None
        query = select(Source.preview_public).join(Preview, Preview.source_id == Source.id)
        with self._database.read() as session:
            public = session.scalar(query.where(Preview.token == token, Preview.bytes.is_not(None)))
        path = self._path(token)
        return PreviewFile(path, public) if public is not None and path.is_file() else None

    def is_reading(self) -> bool:
        """Whether pages of a run wait to be read, which go before the screenshots."""
        waits = exists().where(Task.run_id == Run.id, Task.state == "queued")
        with self._database.read() as session:
            return (
                session.scalar(select(Run.id).where(Run.state == "active", waits).limit(1))
                is not None
            )

    def counts(self, source_id: int) -> PreviewCounts:
        """What waits or has failed counts only while the source needs it."""
        pictures = select(func.count(), func.coalesce(func.sum(Preview.bytes), 0)).where(
            Preview.source_id == source_id, Preview.bytes.is_not(None)
        )
        states = (
            _needed(select(Preview.state, func.count()))
            .where(Preview.source_id == source_id, Preview.state.in_(("waiting", "failed")))
            .group_by(Preview.state)
        )
        number = func.count()
        errors = (
            _needed(select(Preview.error))
            .where(Preview.source_id == source_id, Preview.state == "failed")
            .group_by(Preview.error)
            .order_by(number.desc(), Preview.error)
            .limit(1)
        )
        with self._database.read() as session:
            count, size = session.execute(pictures).one()
            by_state = {state: number for state, number in session.execute(states)}
            failed = by_state.get("failed", 0)
            error = session.scalar(errors) if failed else None
            return PreviewCounts(count, size, by_state.get("waiting", 0), failed, error)

    def pictures(self, record_ids: Collection[int]) -> dict[int, str]:
        """The addresses of the screenshots of these records, for a list."""
        query = select(Preview.record_id, Preview.token)
        query = query.where(Preview.record_id.in_(record_ids), Preview.bytes.is_not(None))
        with self._database.read() as session:
            return {record_id: path_of(token) for record_id, token in session.execute(query)}

    def missing(self, source_id: int) -> int:
        """The records that need a screenshot and for which none was ordered, such as those that
        were read before the setting of the source was changed."""
        wanted = _without(source_id).subquery()
        with self._database.read() as session:
            return session.scalar(select(func.count()).select_from(wanted)) or 0

    def renew(self, source_id: int) -> int:
        """Have every screenshot taken that is missing: that failed, whose file is gone, or that
        was never ordered; returns their number. The pictures that are there stay."""
        with self._database.read() as session:
            if session.get(Source, source_id) is None:
                raise SourceNotFoundError
            wanted = session.execute(_without(source_id)).all()
            rows = session.execute(
                _needed(
                    select(Preview.token, Preview.state, Preview.bytes, Preview.next_attempt)
                ).where(Preview.source_id == source_id, Preview.state != "removed")
            ).all()
        lost = [
            row.token
            for row in rows
            if row.bytes is not None and not self._path(row.token).is_file()
        ]
        for start in range(0, len(lost), _CHUNK):
            self._mark_lost(lost[start : start + _CHUNK])
        again = {row.token for row in rows if row.state == "failed" or row.next_attempt}
        tokens = sorted(again.union(lost))
        for start in range(0, len(tokens), _CHUNK):
            these = Preview.token.in_(tokens[start : start + _CHUNK])
            with self._database.write() as session:
                session.execute(update(Preview).where(these).values(_waits(self._now())))
        for start in range(0, len(wanted), _CHUNK):
            chunk = {row.id: row for row in wanted[start : start + _CHUNK]}
            with self._database.write() as session:
                # Meanwhile some may be gone, or have been read again.
                there = _without(source_id).where(Record.id.in_(chunk))
                new = [_row(*one, self._now()) for one in session.execute(there)]
                if new:
                    order = insert(Preview)
                    again_there = {
                        name: value for name, value in order.excluded.items() if name != "token"
                    }
                    session.execute(order.on_conflict_do_update(set_=again_there), new)
        count = len(tokens) + len(wanted)
        _log.info("previews_ordered", source_id=source_id, previews=count)
        return count

    def remove(self, source_id: int) -> int:
        """Remove all screenshots of a source; returns the number of pictures. The next ``sweep``
        removes the files. The addresses are kept for the next pictures of these pages."""
        count = 0
        some = select(Preview.record_id).where(
            Preview.source_id == source_id, Preview.state.in_(("waiting", "done", "failed"))
        )
        while True:
            with self._database.write() as session:
                ids = session.scalars(some.limit(_CHUNK)).all()
                these = and_(Preview.record_id.in_(ids), Preview.bytes.is_not(None))
                count += session.scalar(select(func.count()).select_from(Preview).where(these)) or 0
                mark_due(session, select(Preview.record_id).where(these))
                here = Preview.record_id.in_(ids)
                session.execute(update(Preview).where(here).values(_removed(self._now())))
            if len(ids) < _CHUNK:
                break
        _log.info("previews_removed", source_id=source_id, pictures=count)
        return count


_SIZES: Final = select(Preview.token, Preview.bytes)


def _without(source_id: int) -> Select[int, int, str]:
    """The records of the source that need a screenshot and for which none was ordered."""
    ordered = exists().where(Preview.record_id == Record.id, Preview.state != "removed")
    return (
        select(Record.id, Record.source_id, Record.content_hash)
        .join(Source, Source.id == Record.source_id)
        .join(Page, Page.id == Record.page_id)
        .where(Record.source_id == source_id, ~ordered, _needs_one(), _is_there())
    )


def _needed[*Ts](query: Select[*Ts]) -> Select[*Ts]:
    """Of the previews those that their sources still need."""
    return (
        query.select_from(Preview)
        .join(Record, Record.id == Preview.record_id)
        .join(Page, Page.id == Record.page_id)
        .join(Source, Source.id == Preview.source_id)
        .where(_needs_one(), _is_there())
    )


def _write(path: Path, content: bytes) -> None:
    for folder in (path.parent.parent, path.parent):
        folder.mkdir(mode=0o700, exist_ok=True)
    part = path.with_suffix(".part")
    with part.open("wb") as target:
        target.write(content)
        target.flush()
        os.fsync(target.fileno())
    part.rename(path)

"""Gives the newest data of a source to other programs, at an address that nobody can guess.

An address leads to a file. A thread looks at each link every ten minutes and builds a new file if
the data are others than before, so a request costs next to nothing, however often it comes. It
gets the old file until the new one is whole. Beside each file lies another one that says where
each record stands and when it was changed; so ``changes`` finds the few that are asked for without
the database. A third one has the pages that the first one leaves out, with nothing but their
address and what has become of them: who fetches only changes has to learn that they are gone.

    feeds.start()     # after the migration
    feeds.stop()

The other methods use the database and block, so async code calls them in a thread.
"""

import contextlib
import hashlib
import json
import os
import re
import secrets
import time
from array import array
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, BinaryIO, Final, Literal, cast

import structlog
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from harvester import disk
from harvester.accounts.limits import AttemptLimiter
from harvester.accounts.models import User
from harvester.db import Database
from harvester.exports.service import (
    SETTLED,
    ExportProblem,
    OnRecord,
    RecordFiles,
    StoppedError,
)
from harvester.exports.writers import (
    DOCUMENT_END,
    STATUS_CELL,
    ExportOptions,
    ExportRecord,
    document_start,
    moment_text,
    slug,
)
from harvester.feeds.models import Feed
from harvester.metadata.models import MetadataSet, RecordMetadata, is_set_of
from harvester.records.models import Record
from harvester.sources.errors import AdminNeededError, OneTimeError, SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import is_given_out

type FeedFormat = Literal["json", "jsonl", "csv"]

MAX_FEEDS: Final = 10  # of a source, since each one has a file of its own
PER_MINUTE: Final = 60  # requests for one link
BUILD_EVERY: Final = timedelta(minutes=10)
FIRST_WAIT: Final = 10  # seconds, for who comes before there is a file
LOOK_EVERY: Final = 30.0  # seconds
_KEEP_OLD: Final = 60.0  # seconds, for a request that has just learnt the name of the file
_SHAPE: Final = 2  # rises when the files have to be built again after an update
_TOKEN: Final = re.compile(r"[A-Za-z0-9_-]{43}")
_LONGEST_MOMENT: Final = 40
_STATUS: Final = b'"status": "'  # not in a value, where the quotes would be escaped

_log = structlog.get_logger(__name__)


class FeedNotFoundError(Exception):
    """There is no such link, or it was switched off; nobody learns which."""

    def __init__(self) -> None:
        super().__init__("no such link")


class TooManyFeedsError(Exception):
    """The source has `MAX_FEEDS` links."""


class FeedNotReadyError(Exception):
    """The first file is still to come."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("the first file is not ready")
        self.retry_after = retry_after  # seconds


@dataclass(frozen=True)
class FeedView:
    id: int
    source_id: int
    name: str
    format: FeedFormat
    options: ExportOptions
    created_by: int | None
    created_at: datetime
    last_used_at: datetime | None
    uses: int
    as_of: datetime | None  # None: the first file is still to come
    size: int | None
    rows: int | None
    error_code: ExportProblem | None
    stopped_at: datetime | None  # when the source got contract mode

    @property
    def is_stopped(self) -> bool:
        """Whether it waits for an admin to switch it on again, see `FeedService.resume`."""
        return self.stopped_at is not None


@dataclass(frozen=True)
class Served:
    """A file to send."""

    path: Path
    index: Path
    removed: Path  # the pages that were read but are not in the file
    format: FeedFormat
    separator: str
    file_name: str
    as_of: datetime  # it has all that was stored until then
    etag: str  # without quotes


class FeedService:
    """Safe to use from several threads."""

    def __init__(
        self, database: Database, data_dir: Path, now: Callable[[], datetime], *, domain: str = ""
    ) -> None:
        self._database = database
        self._folder = data_dir / "feeds"
        self._now = now
        self._domain = domain
        self._wake = Event()
        self._stopping = Event()
        self._files = RecordFiles(database, data_dir, self._stopping)
        self._limit = AttemptLimiter(now, limit=PER_MINUTE, window=timedelta(minutes=1))
        self._looked_at: dict[int, datetime] = {}  # by link; only for the thread, as the next one
        self._old: dict[Path, float] = {}  # files that go at this moment
        # A request must not wait for the one writer of the database only to be counted.
        self._uses: dict[int, tuple[int, datetime]] = {}
        self._lock = Lock()  # for `_uses`
        # A daemon, so that it never holds up the end of the process.
        self._thread = Thread(target=self._work, name="feeds", daemon=True)

    # For the server

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def wake(self) -> None:
        """Look for new links, and for files that are not needed any more."""
        self._wake.set()

    # For the pages

    def create(
        self, source_id: int, name: str, format: FeedFormat, options: ExportOptions, by: int
    ) -> tuple[FeedView, str]:
        """A new link and its token, which nobody can read again. For a source with contract mode
        only an admin may make one, since everybody who has the address gets the texts.
        `OneTimeError` for an order: its data stay as they are. Links that it has from before it
        became one give nothing until it is kept up to date again."""
        token = secrets.token_urlsafe(32)
        with self._database.write() as session:
            _changeable(session, source_id, by)
            if session.scalar(select(Source.purpose).where(Source.id == source_id)) == "once":
                raise OneTimeError
            mine = (Feed.source_id == source_id, Feed.revoked_at.is_(None))
            count = session.scalar(select(func.count()).select_from(Feed).where(*mine)) or 0
            if count >= MAX_FEEDS:
                raise TooManyFeedsError
            feed = Feed(
                source_id=source_id,
                name=name.strip(),
                token_hash=_hash(token),
                format=format,
                options=asdict(options),
                created_by=by,
                created_at=self._now(),
            )
            session.add(feed)
        _log.info("feed_created", feed_id=feed.id, source_id=source_id, format=format)
        self.wake()
        return self._view(feed), token

    def list(self, source_id: int) -> list[FeedView]:
        """The links that work or are stopped, the oldest first."""
        query = select(Feed).where(Feed.source_id == source_id, Feed.revoked_at.is_(None))
        with self._database.read() as session:
            return [self._view(feed) for feed in session.scalars(query.order_by(Feed.id))]

    def revoke(self, source_id: int, feed_id: int, by: int) -> None:
        """Switch a link off, for good. Its file goes at once."""
        with self._database.write() as session:
            _changeable(session, source_id, by)
            feed = session.get(Feed, feed_id)
            if feed is None or feed.source_id != source_id or feed.revoked_at is not None:
                raise FeedNotFoundError
            feed.revoked_at, feed.as_of = self._now(), None
        for path in self._folder.glob(f"{feed_id}-*"):
            if path.suffix != ".part":  # the thread removes that itself
                path.unlink(missing_ok=True)
        _log.info("feed_revoked", feed_id=feed_id, source_id=source_id)

    def resume(self, source_id: int, feed_id: int, by: int) -> None:
        """Switch a link on again that has stopped with the contract mode of its source."""
        with self._database.write() as session:
            _changeable(session, source_id, by)
            feed = session.get(Feed, feed_id)
            if feed is None or feed.source_id != source_id or feed.revoked_at is not None:
                raise FeedNotFoundError
            feed.stopped_at, feed.error_code = None, None
        _log.info("feed_resumed", feed_id=feed_id, source_id=source_id)
        self.wake()

    def _view(self, feed: Feed) -> FeedView:
        values = {name: getattr(feed, name) for name in FeedView.__dataclass_fields__}
        with self._lock:
            more, last = self._uses.get(feed.id, (0, None))
        values |= {"options": ExportOptions(**feed.options), "uses": feed.uses + more}
        if feed.stopped_at is not None:
            values |= {"size": None, "rows": None, "error_code": None}
        return FeedView(**values | {"last_used_at": last or feed.last_used_at})

    # For the other programs

    def open(self, token: str) -> Served:
        """The file behind an address. `FeedNotFoundError`; `TooManyAttemptsError` after
        `PER_MINUTE` requests in a minute; `FeedNotReadyError`."""
        if not _TOKEN.fullmatch(token):
            raise FeedNotFoundError
        query = (
            select(Feed, Source.name)
            .join(Source, Source.id == Feed.source_id)
            .where(Feed.token_hash == _hash(token))
            .where(*_WORKS, *_IS_KEPT)
        )
        with self._database.read() as session:
            found = session.execute(query).one_or_none()
        if found is None:
            raise FeedNotFoundError
        feed, source_name = found
        self._limit.check(feed.id)
        path, index, removed = self._paths(feed.id, feed.version, feed.format)
        if feed.as_of is None or not path.is_file():
            waits = int(BUILD_EVERY.total_seconds()) if feed.error_code else FIRST_WAIT
            raise FeedNotReadyError(waits)
        now = self._now()
        with self._lock:
            self._uses[feed.id] = self._uses.get(feed.id, (0, now))[0] + 1, now
        return Served(
            path,
            index,
            removed,
            cast(FeedFormat, feed.format),
            ExportOptions(**feed.options).separator,
            f"{slug(source_name) or 'export'}.{feed.format}",
            feed.as_of,
            f"{feed.id}-{feed.version}-{int(feed.as_of.timestamp())}",
        )

    def _paths(self, feed_id: int, version: int, format: str) -> tuple[Path, Path, Path]:
        path = self._folder / f"{feed_id}-{version}.{format}"
        return path, path.with_suffix(".index"), path.with_suffix(".removed")

    # The thread

    def _work(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            try:
                self._store_uses()
                self._tidy()
                while not self._stopping.is_set() and (feed_id := self._next()) is not None:
                    self._refresh(feed_id)
            except Exception:
                _log.exception("feeds_failed", again_in_seconds=LOOK_EVERY)
            if not self._stopping.is_set():
                self._wake.wait(LOOK_EVERY)
        with contextlib.suppress(SQLAlchemyError):  # only the last numbers of uses
            self._store_uses()

    def _store_uses(self) -> None:
        with self._lock:
            uses = self._uses.copy()
        if not uses:
            return
        with self._database.write() as session:
            for feed_id, (count, last) in uses.items():
                values = {"uses": Feed.uses + count, "last_used_at": last}
                session.execute(update(Feed).where(Feed.id == feed_id).values(values))
        with self._lock:
            for feed_id, (count, _) in uses.items():
                now, last = self._uses.pop(feed_id)
                if now > count:
                    self._uses[feed_id] = now - count, last

    def _tidy(self) -> None:
        """Make rows and files agree. No file is in work meanwhile, since the same thread builds
        them."""
        self._folder.mkdir(mode=0o700, exist_ok=True)
        with self._database.read() as session:
            query = select(Feed).where(*_WORKS)
            feeds = session.scalars(query).all()
        wanted: set[Path] = set()
        there = {feed.id for feed in feeds}
        for feed in feeds:
            paths = self._paths(feed.id, feed.version, feed.format)
            # A restored backup brings rows without a file, or with an older one.
            if all(one.is_file() for one in paths) and paths[0].stat().st_size == feed.size:
                wanted.update(paths)
            elif feed.as_of is not None:
                self._update(feed.id, as_of=None, fingerprint=None)
                self._looked_at.pop(feed.id, None)
        self._looked_at = {one: at for one, at in self._looked_at.items() if one in there}
        moment = time.monotonic()
        self._old = {
            path: until
            for path, until in self._old.items()
            if until > moment and int(path.name.partition("-")[0]) in there
        }
        for path in self._folder.iterdir():
            if path not in wanted and path not in self._old:
                path.unlink(missing_ok=True)

    def _next(self) -> int | None:
        """The link whose turn it is: a new one, or the one that has waited the longest."""
        query = (
            select(Feed.id, Feed.as_of, Feed.error_code)
            .join(Source, Source.id == Feed.source_id)
            .where(*_WORKS, *_IS_KEPT)
            .order_by(Feed.id)
        )
        with self._database.read() as session:
            rows = session.execute(query).all()
        due = []
        for feed_id, as_of, error_code in rows:
            last = self._looked_at.get(feed_id)
            if as_of is None and error_code is None:  # new, or just switched on again
                last = None
            if last is None and as_of is not None:  # after a restart
                last = as_of + SETTLED
            if last is None or last + BUILD_EVERY <= self._now():
                due.append((last is not None, last or self._now(), feed_id))
        return min(due)[2] if due else None

    def _refresh(self, feed_id: int) -> None:
        self._looked_at[feed_id] = now = self._now()
        with self._database.read() as session:
            feed = session.get(Feed, feed_id)
            if feed is None:
                return
            # Before the file: what is stored in between is news the next time.
            fingerprint = _fingerprint(session, feed.source_id, self._domain)
        if fingerprint is None or (feed.fingerprint == fingerprint and feed.error_code is None):
            return
        version = feed.version + 1
        paths = path, index, removed = self._paths(feed_id, version, feed.format)
        part = path.with_suffix(".part")
        try:
            with part.open("wb") as target:
                rows = self._write(feed, target, index, removed, now - SETTLED)
                target.flush()
                os.fsync(target.fileno())
            part.rename(path)
            values: dict[str, Any] = {"version": version, "as_of": now - SETTLED, "rows": rows}
            values |= {"fingerprint": fingerprint, "size": path.stat().st_size, "error_code": None}
        except (StoppedError, SourceNotFoundError):
            _unlink(part, *paths)
            return
        except Exception as error:
            _unlink(part, *paths)  # first, since the database may need the space
            code: ExportProblem = "disk_full" if disk.is_full_error(error) else "internal_error"
            _log.error("feed_failed", feed_id=feed_id, code=code, exc_info=code != "disk_full")
            self._update(feed_id, error_code=code)
            return
        if not self._update(feed_id, **values):  # switched off, or gone with its source
            _unlink(*paths)
            return
        for old in self._paths(feed_id, feed.version, feed.format):
            self._old[old] = time.monotonic() + _KEEP_OLD
        _log.info("feed_built", feed_id=feed_id, rows=rows, size=values["size"])

    def _write(
        self, feed: Feed, target: BinaryIO, index: Path, removed: Path, as_of: datetime
    ) -> int:
        """All three files. The one with the places has three numbers for each record: when it was
        changed and when it was first read, both in microseconds since 1970, and where it begins;
        at the end once more, where the last one ends. First those of the file itself, then those
        of the removed pages, and before all this the length of the first part."""
        options = ExportOptions(**feed.options)
        if self._domain:
            options = replace(options, base_url=f"https://{self._domain}")

        def noting(places: array[int], file: BinaryIO) -> OnRecord:
            def note(record: ExportRecord | None) -> None:
                if record is None:
                    places.extend((0, 0, file.tell()))
                else:
                    assert record.changed_at  # noqa: S101 - always set, as the next one
                    assert record.first_read_at  # noqa: S101
                    moments = _number(record.changed_at), _number(record.first_read_at)
                    places.extend((*moments, file.tell()))

            return note

        here, away = array("q"), array("q")
        with removed.open("wb") as others:
            written = self._files.write(
                *(feed.source_id, feed.format, options, target, as_of, noting(here, target)),
                removed=(others, noting(away, others)),
            )
            others.flush()
            os.fsync(others.fileno())
        with index.open("wb") as places_file:
            for places in (array("q", [len(here)]), here, away):
                places.tofile(places_file)
            places_file.flush()
            os.fsync(places_file.fileno())
        return written.rows

    def _update(self, feed_id: int, **values: Any) -> bool:
        """Whether the link still works."""
        here = (Feed.id == feed_id, *_WORKS)
        with self._database.write() as session:
            query = update(Feed).where(*here).values(values).returning(Feed.id)
            return session.scalar(query) is not None


_WORKS: Final = (Feed.revoked_at.is_(None), Feed.stopped_at.is_(None))
_IS_KEPT: Final = (Source.removing_at.is_(None), Source.purpose == "keep")


def _changeable(session: Session, source_id: int, by: int) -> None:
    source = session.get(Source, source_id)
    if source is None or source.removing_at is not None:
        raise SourceNotFoundError
    if source.contract and session.scalar(select(User.role).where(User.id == by)) != "admin":
        raise AdminNeededError


def _hash(token: str) -> str:
    # Enough for a random token; a slow hash protects passwords, which can be guessed.
    return hashlib.sha256(token.encode()).hexdigest()


def _unlink(*paths: Path) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _fingerprint(session: Session, source_id: int, domain: str) -> str | None:
    """Another one whenever a new file could differ from the last one. None: the source is gone."""
    source = session.get(Source, source_id)
    if source is None:
        return None
    is_selected = is_given_out()
    is_there = is_selected & Page.gone_at.is_(None)
    found = session.execute(
        select(
            *(func.count(), func.max(Record.last_checked_at), func.max(Record.last_changed_at)),
            *(func.max(RecordMetadata.computed_at), func.max(RecordMetadata.changed_at)),
            # Another choice with as many pages has another sum, or nearly always.
            *(func.sum(case((is_selected, Page.id), else_=0)), func.count(Page.gone_at)),
            *(func.sum(case((is_there, Page.id), else_=0)), func.max(Page.gone_at)),
            func.max(Page.moved_at),
            func.max(Page.last_seen_at),  # another list may have brought other columns
        )
        .select_from(Record)
        .join(Page, Page.id == Record.page_id)
        .join(RecordMetadata, RecordMetadata.record_id == Record.id)
        .where(Record.source_id == source_id)
    ).one()
    chosen = session.scalars(select(MetadataSet).where(is_set_of(source))).one()
    parts = [_SHAPE, source.name, source.extension, chosen.id, chosen.edits, domain, *found]
    if not source.with_metadata:
        parts.append("only texts")
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


# Only what has changed


def read_since(text: str, zone: tzinfo = UTC) -> datetime | None:
    """The moment that a day or a moment in ISO 8601 means, in the ``zone`` unless it says something
    else, or one as in ``Last-Modified``, so that a program can send that back; None if it is
    neither."""
    if len(text) > _LONGEST_MOMENT:
        return None
    # A plus sign that was not encoded arrives as a blank.
    text = re.sub(r"(:\d\d[^ ]*) (\d\d:?\d\d)$", r"\1+\2", text)
    try:
        if text.endswith("GMT"):
            moment = parsedate_to_datetime(text)
        else:
            moment = datetime.fromisoformat(text)
        moment = moment if moment.tzinfo else moment.replace(tzinfo=zone)
        moment.astimezone(UTC)  # which the first and the last days may not have
        return moment.astimezone(zone)
    except (ValueError, OverflowError):
        return None


def changes(served: Served, since: datetime) -> Iterator[bytes]:
    """The file with only those records that are new, were changed or have come back since then, and
    then the pages that have gone or were left out. Their status says which of these. The rest of
    them is as in the whole file. `FeedNotFoundError` if the link was switched off just now; after
    that the files are open, so nothing can happen to them."""
    places = array("q")
    with contextlib.ExitStack() as opened:
        try:
            places.frombytes(served.index.read_bytes())
            files = [
                opened.enter_context(path.open("rb")) for path in (served.path, served.removed)
            ]
        except FileNotFoundError:
            raise FeedNotFoundError from None
        length = places[0]
        parts = [
            (file, some, _changed_places(some, since))
            for file, some in zip(
                files, (places[1 : 1 + length], places[1 + length :]), strict=True
            )
        ]
        return _changes(served, since, parts, opened.pop_all())


def _changed_places(places: "array[int]", since: datetime) -> list[int]:
    moment = _number(since)
    return [at for at in range(0, len(places) - 3, 3) if places[at] >= moment]


def _changes(
    served: Served,
    since: datetime,
    parts: "Sequence[tuple[BinaryIO, array[int], Sequence[int]]]",
    opened: contextlib.ExitStack,
) -> Iterator[bytes]:
    moment = _number(since)
    with opened:
        file, places, _ = parts[0]
        is_first = True
        count = sum(len(some) for *_, some in parts)
        yield _start(file.read(places[2]), served.format, since, count)
        for file, places, some in parts:
            for at in some:
                begin, end = places[at + 2], places[at + 5]
                file.seek(begin)
                status = b"new" if places[at + 1] >= moment else b"changed"
                record = file.read(end - begin)
                if served.format == "csv":
                    yield _with_cell(record, served.separator.encode(), status)
                    continue
                between = b"\n" if is_first else b",\n"
                is_first = False
                record = record[record.index(b"{") :]
                yield (between if served.format == "json" else b"") + _with_status(record, status)
        if served.format == "json":
            yield DOCUMENT_END


def _start(start: bytes, format: FeedFormat, since: datetime, count: int) -> bytes:
    """What stands before the first record: for JSON with the other count, for CSV the names of
    the columns, and for JSONL nothing."""
    if format != "json":
        return start
    values = cast(dict[str, Any], json.loads(start + DOCUMENT_END))
    del values["records"]
    return document_start(values | {"since": moment_text(since), "count": count})


def _with_status(record: bytes, status: bytes) -> bytes:
    begin = record.index(_STATUS) + len(_STATUS)
    return _replaced(record, begin, record.index(b'"', begin), status)


def _with_cell(row: bytes, separator: bytes, status: bytes) -> bytes:
    at = 0
    for _ in range(STATUS_CELL):  # the cells before it may have quotes, and in them anything
        if row[at : at + 1] == b'"':
            at = row.index(b'"', at + 1) + 1
            while row[at : at + 1] == b'"':  # two of them are one in the text
                at = row.index(b'"', at + 1) + 1
        at = row.index(separator, at) + 1
    return _replaced(row, at, row.index(separator, at), status)


def _replaced(record: bytes, begin: int, end: int, status: bytes) -> bytes:
    if record[begin:end] in (b"gone", b"deselected"):
        return record
    return record[:begin] + status + record[end:]


def _number(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)

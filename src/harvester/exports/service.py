"""Builds the files that users download, one after the other in a thread of its own.

A file is built under another name, renamed when it is whole, and only then is its row ``ready``.
After a crash the next start therefore finds rows to begin again and files that belong to no row.

    exports.start()     # after the migration
    exports.stop()      # what is in work begins again at the next start

The other methods use the database and block, so async code calls them in a thread.
"""

import os
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any, BinaryIO, Final, Literal

import structlog
from sqlalchemy import ColumnElement, and_, delete, exists, func, literal, or_, select, true, update
from sqlalchemy.orm import Session, aliased

from harvester import disk
from harvester.db import Database
from harvester.exports.models import Export
from harvester.exports.plain import to_plain
from harvester.exports.writers import (
    ExportHead,
    ExportOptions,
    ExportRecord,
    slug,
    write_csv,
    write_json,
    write_jsonl,
    write_text,
    write_zip,
)
from harvester.metadata.definition import FieldDef, SetDefinition
from harvester.metadata.engine import Value, role_of, uris_of
from harvester.metadata.models import (
    MetadataSet,
    MetadataSetVersion,
    RecordMetadata,
    VocabularyRow,
    is_set_of,
)
from harvester.metadata.vocabulary import is_uri
from harvester.previews.models import Preview
from harvester.previews.paths import file_of, is_path
from harvester.queue.models import Run
from harvester.records.models import Record, RecordText
from harvester.records.service import TITLE, page_fields
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import is_given_out

type ExportFormat = Literal["json", "jsonl", "csv", "zip", "text"]
type ExportState = Literal["waiting", "running", "ready", "failed"]
type ExportProblem = Literal["disk_full", "internal_error"]

TIDY_EVERY: Final = 3600.0  # seconds
LONGEST_WAIT: Final = timedelta(minutes=10)  # for metadata that are being computed
LOOK_AGAIN: Final = 1.0  # seconds, while an order waits for them
TRY_AGAIN: Final = 60.0  # seconds after an error outside of an export, such as a locked database
# What was read just before a file was made may have been stored only after it: a writer waits up
# to a minute for its turn. So a file promises to be complete only up to so long before.
SETTLED: Final = timedelta(minutes=2)
_CHUNK: Final = 200  # records in one query; between two of these it looks for a stop
_WRITERS: Final = {
    "json": write_json,
    "jsonl": write_jsonl,
    "csv": write_csv,
    "zip": write_zip,
    "text": write_text,
}

_log = structlog.get_logger(__name__)


class ExportNotFoundError(Exception):
    """There is no such export, or it has no file (yet, or any more)."""

    def __init__(self) -> None:
        super().__init__("no such export")


class StoppedError(Exception):
    """The service stops while a file is in work."""


@dataclass(frozen=True)
class ExportView:
    id: int
    source_id: int
    source_name: str
    format: ExportFormat
    options: ExportOptions
    state: ExportState
    file_name: str | None  # for the user, once it is ready, as are the next two
    size: int | None  # bytes
    rows: int | None
    outdated: int | None  # of the rows, those whose metadata were not computed in time
    was_reading: bool  # the source was still being read when the file was made
    error_code: ExportProblem | None
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None  # then it is deleted, also a failed one


class ExportService:
    """Safe to use from several threads."""

    def __init__(
        self, database: Database, data_dir: Path, now: Callable[[], datetime], keep: timedelta
    ) -> None:
        self._database = database
        self._folder = data_dir / "exports"
        self._now = now
        self._keep = keep
        self._wake = Event()
        self._stopping = Event()
        self._files = RecordFiles(database, data_dir, self._stopping)
        self._some_wait = False
        # A daemon, so that it never holds up the end of the process.
        self._thread = Thread(target=self._work, name="exports", daemon=True)

    # For the server

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        if self.running:
            self._thread.join(timeout=5)

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    # For the pages

    def begin(self, source_id: int, format: ExportFormat, options: ExportOptions, by: int) -> int:
        """Order a file; the state in ``list_exports`` says when it is ready. While metadata
        of the source are being computed the order waits, but not for ever. An equal order that is
        not finished yet is returned instead of a new one, for whoever clicks twice."""
        with self._database.write() as session:
            if session.get(Source, source_id) is None:
                raise SourceNotFoundError
            same = (Export.source_id == source_id, Export.format == format)
            for known in session.scalars(
                select(Export).where(*same, Export.state.in_(("waiting", "running")))
            ):
                if known.options == asdict(options):
                    return known.id
            export = Export(
                source_id=source_id,
                format=format,
                options=asdict(options),
                state="waiting",
                created_by=by,
                created_at=self._now(),
            )
            session.add(export)
        _log.info("export_ordered", export_id=export.id, source_id=source_id, format=format)
        self.wake()
        return export.id

    def list_exports(self, source_id: int | None = None) -> list[ExportView]:
        """The newest first."""
        query = select(Export, Source.name, _WAS_READING).join(Source).order_by(Export.id.desc())
        if source_id is not None:
            query = query.where(Export.source_id == source_id)
        with self._database.read() as session:
            return [_view(*row) for row in session.execute(query)]

    def wait_for(self, export_id: int, seconds: float) -> bool:
        """Whether the file is ready, at most after so long. Most are after a moment, and then
        nobody has to come back for theirs."""
        until = time.monotonic() + seconds
        while True:
            with self._database.read() as session:
                state = session.scalar(select(Export.state).where(Export.id == export_id))
            if state not in ("waiting", "running"):
                return state == "ready"
            if time.monotonic() >= until or self._stopping.wait(0.1):
                return False

    def last_ready(self, source_id: int) -> datetime | None:
        """A moment shortly before the newest file that is there was ordered: what has changed since
        then may be missing in it."""
        query = select(func.max(Export.created_at)).where(
            Export.source_id == source_id, Export.state == "ready"
        )
        with self._database.read() as session:
            last = session.scalar(query)
        return None if last is None else last - SETTLED

    def file(self, export_id: int) -> tuple[Path, str]:
        """The file, and the name under which the user gets it."""
        with self._database.read() as session:
            export = session.get(Export, export_id)
        if (
            export is None
            or export.file_name is None
            or export.expires_at is None
            or export.expires_at <= self._now()
        ):
            raise ExportNotFoundError
        path = self._path(export)
        if not path.is_file():
            raise ExportNotFoundError
        return path, export.file_name

    def remove(self, export_id: int) -> None:
        """Delete an export and its file, in any state."""
        with self._database.read() as session:
            export = session.get(Export, export_id)
        if export is None:
            raise ExportNotFoundError
        # First, since a full disk may have no room for the change of the row. A row without its
        # file goes with the next look.
        self._path(export).unlink(missing_ok=True)
        with self._database.write() as session:
            session.execute(delete(Export).where(Export.id == export_id))
        self._path(export).unlink(missing_ok=True)  # it may have become ready meanwhile
        _log.info("export_removed", export_id=export_id)

    def wake(self) -> None:
        """Look for orders, and for files that are not needed any more."""
        self._wake.set()

    def _path(self, export: Export) -> Path:
        return self._folder / f"{export.id}.{export.format}"

    # The thread

    def _work(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            pause = TIDY_EVERY
            try:
                self._tidy()
                while not self._stopping.is_set() and (export := self._next()) is not None:
                    self._build(export)
                if self._some_wait:
                    pause = LOOK_AGAIN
            except Exception:
                _log.exception("exports_failed", again_in_seconds=TRY_AGAIN)
                pause = TRY_AGAIN
            if not self._stopping.is_set():
                self._wake.wait(pause)

    def _tidy(self) -> None:
        """Make rows and files agree. Nothing is in work meanwhile, since the same thread builds
        the files."""
        self._folder.mkdir(mode=0o700, exist_ok=True)
        with self._database.read() as session:
            for old in session.scalars(select(Export).where(Export.expires_at <= self._now())):
                self._path(old).unlink(missing_ok=True)  # first, as in `remove`
        with self._database.write() as session:
            session.execute(delete(Export).where(Export.expires_at <= self._now()))
            ready = session.scalars(select(Export).where(Export.state == "ready")).all()
            wanted = set()
            for export in ready:
                path = self._path(export)
                # A restored backup brings rows without a file, or with that of another export.
                if path.is_file() and path.stat().st_size == export.size:
                    wanted.add(path)
                else:
                    session.delete(export)
        for path in self._folder.iterdir():
            if path not in wanted and path.is_file():
                path.unlink()
                _log.info("export_file_removed", file=path.name)

    def _next(self) -> Export | None:
        """The oldest order that does not wait for metadata. One that is ``running`` was broken
        off."""
        due = exists().where(
            Record.source_id == Export.source_id,
            RecordMetadata.record_id == Record.id,
            RecordMetadata.state == "due",
        )
        ordered = select(Export).where(Export.state.in_(("waiting", "running")))
        long_ago = Export.created_at <= self._now() - LONGEST_WAIT
        ready = ordered.where(or_(~due, long_ago)).order_by(Export.id).limit(1)
        with self._database.write() as session:
            export = session.scalars(ready).one_or_none()
            if export is not None:
                export.state = "running"
            self._some_wait = export is None and session.scalar(select(ordered.exists())) is True
        return export

    def _build(self, export: Export) -> None:
        part, path = self._folder / f"{export.id}.part", self._path(export)
        try:
            with part.open("wb") as target:
                written = self._files.write(
                    *(export.source_id, export.format, ExportOptions(**export.options)),
                    *(target, self._now()),
                )
                target.flush()
                os.fsync(target.fileno())
            part.rename(path)
            values: dict[str, Any] = asdict(written)
            values |= {"state": "ready", "size": path.stat().st_size}
        except StoppedError:
            part.unlink()
            return
        except Exception as error:
            part.unlink(missing_ok=True)  # first, since the database may need the space
            full = disk.is_full_error(error)
            code: ExportProblem = "disk_full" if full else "internal_error"
            _log.error("export_failed", export_id=export.id, code=code, exc_info=not full)
            values = {"state": "failed", "error_code": code}
        now = self._now()
        with self._database.write() as session:
            known = session.scalar(
                update(Export)
                .where(Export.id == export.id)
                .values(values | {"finished_at": now, "expires_at": now + self._keep})
                .returning(Export.id)
            )
        if known is None:  # removed meanwhile, alone or with its source
            path.unlink(missing_ok=True)
        elif values["state"] == "ready":
            _log.info("export_ready", export_id=export.id, rows=values["rows"], size=values["size"])


@dataclass(frozen=True)
class Written:
    """What has become of a file."""

    rows: int
    outdated: int
    file_name: str  # for the user


type OnRecord = Callable[[ExportRecord | None], object]


class RecordFiles:
    """Writes the records of a source in one of the formats. ``stopping`` ends a file in work with
    `StoppedError`."""

    def __init__(self, database: Database, data_dir: Path, stopping: Event) -> None:
        self._database = database
        self._folder = data_dir
        self._stopping = stopping

    def write(
        self,
        source_id: int,
        format: str,
        options: ExportOptions,
        target: BinaryIO,
        now: datetime,
        on_record: OnRecord | None = None,
        removed: tuple[BinaryIO, OnRecord] | None = None,
    ) -> Written:
        """Write the file from one state of the database, whatever is stored meanwhile.
        ``on_record`` hears of each record before it is written, and of None after the last.
        ``removed``: a second file, like the first one, with all other pages that were read."""
        since = datetime.fromisoformat(options.since) if options.since else None
        is_there = _is_there(options)
        everything = [Page.source_id == source_id]
        wanted = [*everything, is_there]
        if since is not None:
            # Who wants to know what is gone wants to know what was left out, too.
            wanted = [*everything, _changed_since(since)] + ([] if options.gone else [is_there])
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            query = select(Page.id).join(Record).where(*wanted).order_by(Page.id)
            page_ids = session.scalars(query).all()
            due = select(func.count()).select_from(RecordMetadata).join(Record).join(Page)
            outdated = session.scalar(due.where(*wanted, RecordMetadata.state == "due")) or 0
            chosen = session.scalars(select(MetadataSet).where(is_set_of(source))).one()
            fields = _every_field(session, chosen) if source.with_metadata else {}
            if not source.with_metadata:
                options = replace(
                    options, metadata=False, origins=False, evidence=False, uris=False
                )
            head = ExportHead(
                source=source.name,
                run=session.scalar(select(func.max(Run.id)).where(Run.source_id == source.id)),
                exported_at=now,
                set=f"{chosen.name} v{chosen.version}" if options.metadata else None,
                count=len(page_ids),
                fields=_fields(session, wanted, chosen, source.extension) if fields else (),
                columns=_columns(session, wanted),
                names={key: one.label for key, one in fields.items()},
                has_title=options.metadata and _has_title(chosen, source.extension),
                quoted=_quoted(session, wanted) if options.evidence else (),
                since=since,
                with_uris=_with_uris(session, fields.values(), options) if options.uris else (),
            )
            records = self._records(session, page_ids, options, since, fields.values())
            if on_record is not None:
                records = _told(records, on_record)
            _WRITERS[format](records, head, target, options)
            if removed is not None:
                others = select(Page.id).join(Record).where(*everything, ~is_there)
                other_ids = session.scalars(others.order_by(Page.id)).all()
                records = _told(self._records(session, other_ids, options, since, ()), removed[1])
                _WRITERS[format](records, head, removed[0], options)
            is_markdown = Record.format == "markdown"
            has_markdown = not options.plain and session.scalar(
                select(exists().where(Page.id == Record.page_id, *wanted, is_markdown))
            )
        ending = format
        if format == "text":
            ending = "md" if has_markdown else "txt"
        days = f"{now:%Y-%m-%d}"
        if since:  # as the day that the user has named
            days = f"since-{since:%Y-%m-%d}-to-{now.astimezone(since.tzinfo):%Y-%m-%d}"
        name = f"{slug(source.name) or 'export'}-{days}.{ending}"
        return Written(len(page_ids), outdated, name)

    def _records(
        self,
        session: Session,
        page_ids: Sequence[int],
        options: ExportOptions,
        since: datetime | None,
        fields: Collection[FieldDef],
    ) -> Iterator[ExportRecord]:
        content = RecordText.content if options.content else literal("")
        found = RecordMetadata
        sets = {
            one.id: one.name for one in session.execute(select(MetadataSet.id, MetadataSet.name))
        }
        for start in range(0, len(page_ids), _CHUNK):
            if self._stopping.is_set():
                raise StoppedError
            query = (
                select(
                    *(Record, TITLE, Page.url, Page.first_seen_at, Page.gone_at),
                    *(Page.moved_at, is_given_out(), Page.extra, content, found.changed_at),
                    *(found.values, found.set_id, found.set_version, found.notes, Preview.token),
                )
                .join_from(Record, Page)
                .join(found, found.record_id == Record.id)
                .join(RecordText, RecordText.record_id == Record.id)
                .outerjoin(
                    Preview, and_(Preview.record_id == Record.id, Preview.bytes.is_not(None))
                )
                .where(Page.id.in_(page_ids[start : start + _CHUNK]))
                .order_by(Page.id)
                .execution_options(yield_per=20)  # a text can be large
            )
            for row in session.execute(query):
                record, title, url, first_seen_at, gone_at, moved_at, is_selected, *rest = row
                extra, text, changed_at, values, set_id, version, notes, token = rest
                moments = (record.last_changed_at, changed_at, gone_at, moved_at)
                changed_at = max(filter(None, moments))
                if disk.is_full(self._folder):  # a text can be large
                    raise disk.full_error()
                is_left_out = options.only == "selected" and not is_selected
                if is_left_out or (gone_at is not None and not options.gone):
                    # Perhaps for its rights, so nothing of the page itself.
                    yield ExportRecord(
                        url=url,
                        final_url=None,
                        title=None,
                        language=None,
                        content="",
                        word_count=0,
                        metadata_set=None,
                        metadata={},
                        imported={},
                        status="deselected" if gone_at is None else "gone",
                        state=record.state,
                        first_seen=_day(first_seen_at),
                        last_checked=_day(record.last_checked_at),
                        last_changed=_day(record.last_changed_at),
                        content_format=record.format,
                        page=page_fields({}),
                        first_read_at=record.first_read_at,
                        changed_at=changed_at,
                    )
                    continue
                metadata = {
                    key: _with_address(Value.load(one), options.base_url)
                    for key, one in values.items()
                }
                is_plain = options.plain and record.format == "markdown"
                has_preview = token is not None and options.metadata
                yield ExportRecord(
                    url=url,
                    final_url=record.final_url,
                    title=title,
                    status=_status(record, gone_at, since),
                    state=record.state,
                    first_seen=_day(first_seen_at),
                    last_checked=_day(record.last_checked_at),
                    last_changed=_day(record.last_changed_at),
                    content_format="text" if is_plain else record.format,
                    content=to_plain(text) if is_plain else text,
                    language=record.language,
                    word_count=record.word_count,
                    metadata_set=f"{sets[set_id]} v{version}" if set_id in sets else None,
                    metadata=metadata,
                    page=page_fields(record.page_data),
                    imported=extra or {},
                    preview=file_of(self._folder / "previews", token) if has_preview else None,
                    first_read_at=record.first_read_at,
                    changed_at=changed_at,
                    uris=uris_of(fields, metadata, notes) if options.uris else {},
                )


def _is_there(options: ExportOptions) -> ColumnElement[bool]:
    """That a page belongs to a file with everything."""
    wanted: list[ColumnElement[bool]] = [] if options.gone else [Page.gone_at.is_(None)]
    if options.only == "selected":
        wanted.append(is_given_out())
    return and_(true(), *wanted)


def _told(records: Iterator[ExportRecord], on_record: OnRecord) -> Iterator[ExportRecord]:
    for record in records:
        on_record(record)
        yield record
    on_record(None)


def _changed_since(since: datetime) -> ColumnElement[bool]:
    """That the page is new, was changed, went, came back, was left out or selected again, or that
    its metadata were changed."""
    computed = aliased(RecordMetadata)  # the query may have the table itself, too
    return or_(
        Record.last_changed_at >= since,
        Page.gone_at >= since,
        Page.moved_at >= since,
        exists().where(computed.record_id == Record.id, computed.changed_at >= since),
    )


def _status(record: Record, gone_at: datetime | None, since: datetime | None) -> str:
    """As the last reading found it, or in a file with changes: what has happened since then."""
    if gone_at is not None:
        return "gone"
    if since is None:
        return record.status
    return "new" if record.first_read_at >= since else "changed"


def _with_address(value: Value, base_url: str) -> Value:
    """An address on this server as others need it."""

    def whole(one: Any) -> Any:
        return f"{base_url}{one}" if is_path(one) else one

    if isinstance(value.value, list):
        return replace(value, value=[whole(one) for one in value.value])
    return replace(value, value=whole(value.value))


# A run is over once its last page is stored, so none of its pages is missing in a later file.
_WAS_READING: Final = exists().where(
    *(Run.source_id == Export.source_id, Run.created_at < Export.finished_at),
    or_(Run.finished_at.is_(None), Run.finished_at > Export.finished_at),
)


def _view(export: Export, source_name: str, was_reading: bool) -> ExportView:
    values = {
        name: getattr(export, name)
        for name in ExportView.__dataclass_fields__
        if name not in ("source_name", "options", "was_reading")
    }
    options = ExportOptions(**export.options)
    return ExportView(**values, source_name=source_name, was_reading=was_reading, options=options)


def _fields(
    session: Session,
    wanted: Sequence[ColumnElement[bool]],
    chosen: MetadataSet,
    extension: str | None,
) -> list[str]:
    """The keys of the fields that all pages have, and of others with a value, such as those for a
    type of content. In the order of the set, and at the end what only an older version had."""
    definition = SetDefinition.model_validate(chosen.definition)
    entry = func.json_each(RecordMetadata.values).table_valued("key")
    query = select(entry.c.key).distinct().select_from(RecordMetadata).join(Record).join(Page)
    found = set(session.scalars(query.join(entry, true()).where(*wanted)))
    always = {one.key for one in definition.fields_for(extension)}
    every = (*definition.fields, *(one for more in definition.extensions for one in more.fields))
    known = dict.fromkeys(one.key for one in every if one.key in found | always)
    return [*known, *sorted(found - known.keys())]


def _has_title(chosen: MetadataSet, extension: str | None) -> bool:
    definition = SetDefinition.model_validate(chosen.definition)
    return any(one.page_sources[:1] == ("title",) for one in definition.fields_for(extension))


def _quoted(session: Session, wanted: Sequence[ColumnElement[bool]]) -> set[str]:
    """The keys of the fields that have evidence in at least one record."""
    entry = func.json_each(RecordMetadata.values).table_valued("key", "value")
    query = select(entry.c.key).distinct().select_from(RecordMetadata).join(Record).join(Page)
    has_some = func.json_extract(entry.c.value, "$.evidence").is_not(None)
    return set(session.scalars(query.join(entry, true()).where(*wanted, has_some)))


def _every_field(session: Session, chosen: MetadataSet) -> dict[str, FieldDef]:
    """The fields of the set by their keys, and those that only older versions had."""
    older = MetadataSetVersion
    versions = select(older.definition).where(older.set_id == chosen.id).order_by(older.version)
    found: dict[str, FieldDef] = {}
    for one in (*session.scalars(versions), chosen.definition):
        definition = SetDefinition.model_validate(one)
        every = (
            *definition.fields,
            *(one for more in definition.extensions for one in more.fields),
        )
        found |= {field.key: field for field in every}
    return found


def _with_uris(
    session: Session, fields: Iterable[FieldDef], options: ExportOptions
) -> frozenset[str]:
    """The keys of the fields for which a table gets a column with URIs: those with a list that
    has any, and the licence. Where the values themselves are chosen, a URI that is the value
    already needs no other column."""
    fields = list(fields)
    used = {one.vocabulary for one in fields if one.vocabulary}
    lists = select(VocabularyRow.key, VocabularyRow.entries).where(VocabularyRow.key.in_(used))
    are_values = options.vocabulary == "values"
    named = {
        key
        for key, entries in session.execute(lists)
        if any(one.get("uri") or (is_uri(one["value"]) and not are_values) for one in entries)
    }
    return frozenset(
        one.key
        for one in fields
        if one.vocabulary in named or (role_of(one) == "license" and one.type != "url")
    )


def _columns(session: Session, wanted: Sequence[ColumnElement[bool]]) -> list[str]:
    """The columns of the uploaded files, about in the order they have there: a page brings
    only those that are filled for it."""
    cell = func.json_each(Page.extra).table_valued("key", "id")
    query = (
        select(cell.c.key)
        .select_from(Page)
        .join(Record)
        .join(cell, Page.extra.is_not(None))
        .where(*wanted)
        .group_by(cell.c.key)
        .order_by(func.max(cell.c.id), func.min(Page.id))
    )
    return list(session.scalars(query))


def _day(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d}"

"""Exports from the order to the file, with the real thread."""

import csv
import errno
import json
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from conftest import Clock
from harvester.app import create_public_app
from harvester.db import Database
from harvester.exports import service as module
from harvester.exports.service import ExportNotFoundError, ExportService, ExportView
from harvester.exports.writers import ExportOptions
from harvester.metadata.definition import parse_definition
from harvester.metadata.models import RecordMetadata, mark_due
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.previews.models import Preview
from harvester.previews.paths import path_of
from harvester.previews.service import PreviewService
from harvester.queue.models import Run, Task
from harvester.records.models import Record, RecordText
from harvester.records.service import store_result
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.service import (
    FoundPage,
    SourceDraft,
    SourceMetadata,
    SourceService,
    note_fit,
)
from processes import environment, running, wait_for
from queue_tools import bad, good
from sourcing import add_users, insert_records
from speed import WAIT

SITE = "https://example.org/"
type MakeExports = Callable[[], ExportService]


@pytest.fixture(autouse=True)
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests have records without metadata and nobody who computes them."""
    monkeypatch.setattr(module, "LONGEST_WAIT", timedelta(0))


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    add_users(database)
    MetadataService(database, clock).sync_builtin()
    return SourceService(database, clock)


@pytest.fixture
def source_id(database: Database, clock: Clock, sources: SourceService) -> int:
    """The list "Schöne Liste" with the pages 1 to 4, which have records."""
    source_id = sources.create(SourceDraft("list", name="Schöne Liste"), 1)
    pages = [FoundPage(f"{SITE}{n}", "file", extra={"Fach": f"F{n}"}) for n in range(1, 5)]
    sources.replace_list(source_id, pages, 1)
    add_records(database, clock, source_id, range(1, 5))
    return source_id


def add_records(database: Database, clock: Clock, source_id: int, pages: range) -> None:
    now = clock()
    with database.write() as session:
        insert_records(
            session,
            [
                {
                    **{"page_id": page_id, "source_id": source_id, "status": "new"},
                    **{"state": "success", "title": f"Title {page_id}", "word_count": 1},
                    **{"format": "markdown", "content_hash": "-", "content": f"Text {page_id}"},
                    **{"warnings": [], "page_data": {"description": "D"}},
                    **{"first_read_at": now, "last_changed_at": now, "last_checked_at": now},
                }
                for page_id in pages
            ],
        )


@pytest.fixture
def make_exports(database: Database, clock: Clock, tmp_path: Path) -> Iterator[MakeExports]:
    made: list[ExportService] = []

    def make() -> ExportService:
        made.append(ExportService(database, tmp_path, clock, timedelta(days=30)))
        return made[-1]

    yield make
    for exports in made:
        exports.stop()


@pytest.fixture
def exports(make_exports: MakeExports) -> ExportService:
    exports = make_exports()
    exports.start()
    return exports


def until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def finished(exports: ExportService, export_id: int) -> ExportView:
    def view() -> ExportView:
        return next(one for one in exports.list_exports() if one.id == export_id)

    until(lambda: view().state in ("ready", "failed"))
    return view()


def built(exports: ExportService, source_id: int, format: Any = "json", **options: Any) -> Path:
    export_id = exports.begin(source_id, format, ExportOptions(**options), 1)
    assert finished(exports, export_id).state == "ready"
    return exports.file(export_id)[0]


def urls(path: Path) -> list[str]:
    return [one["url"].removeprefix(SITE) for one in json.loads(path.read_bytes())["records"]]


def names(tmp_path: Path) -> list[str]:
    return sorted(path.name for path in (tmp_path / "exports").iterdir())


class _Usage(NamedTuple):
    free: int


def on_every_piece(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Read one record at a time, and call ``action`` before each."""
    monkeypatch.setattr(module, "_CHUNK", 1)

    def usage(_: object) -> _Usage:
        action()
        return _Usage(10**12)

    monkeypatch.setattr(shutil, "disk_usage", usage)


def test_the_disk_is_looked_at_before_every_record(
    source_id: int, exports: ExportService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text can have some megabytes."""
    free = iter([10**12, 10**12, 10**6])
    monkeypatch.setattr(shutil, "disk_usage", lambda _: _Usage(next(free)))

    view = finished(exports, exports.begin(source_id, "json", ExportOptions(), 1))
    assert (view.state, view.error_code) == ("failed", "disk_full")
    assert next(free, None) is None


def test_an_export(
    database: Database, clock: Clock, source_id: int, exports: ExportService
) -> None:
    export_id = exports.begin(source_id, "json", ExportOptions(content=False), 2)
    view = finished(exports, export_id)

    path, name = exports.file(export_id)
    assert name == view.file_name == "schoene-liste-2026-12-24.json"
    assert (view.state, view.rows, view.size) == ("ready", 4, path.stat().st_size)
    assert (view.source_id, view.source_name, view.created_by) == (source_id, "Schöne Liste", 2)
    assert view.options == ExportOptions(content=False)
    assert (view.created_at, view.finished_at) == (clock(), clock())
    assert view.expires_at == clock() + timedelta(days=30)
    document = json.loads(path.read_bytes())
    assert (document["source"], document["run"], document["count"]) == ("Schöne Liste", None, 4)
    first = document["records"][0]
    assert first["url"] == SITE + "1"
    assert first["first_seen"] == first["last_checked"] == first["last_changed"] == "2026-12-24"
    assert first["page"]["description"] == "D"
    assert first["import"] == {"Fach": "F1"}
    assert "content" not in first


def test_every_format(source_id: int, exports: ExportService) -> None:
    lines = built(exports, source_id, "jsonl").read_text("utf-8").splitlines()
    assert [json.loads(line)["content"] for line in lines] == [f"Text {n}" for n in range(1, 5)]
    with built(exports, source_id, "csv", separator=",").open(
        newline="", encoding="utf-8-sig"
    ) as f:
        assert [row["import.Fach"] for row in csv.DictReader(f)] == ["F1", "F2", "F3", "F4"]
    with zipfile.ZipFile(built(exports, source_id, "zip")) as archive:
        assert len(archive.namelist()) == 5


def test_the_metadata(
    database: Database, clock: Clock, sources: SourceService, source_id: int, exports: ExportService
) -> None:
    """With the fields of the source's set, and others that a record still has."""

    def field(key: str, **more: Any) -> dict[str, Any]:
        return {"key": key, "label": {"de": "Feld"}, "type": "text"} | more

    metadata = MetadataService(database, clock)
    metadata.import_vocabulary("k.csv", b"a\nb")
    kind = field("kind", type="vocabulary", vocabulary="k")
    more = [
        {
            "key": one,
            "label": {"de": one},
            "type_value": one,
            "fields": [field(f"of {one}"[3:] * 2)],
        }
        for one in "ab"
    ]
    first = parse_definition(
        {"fields": [field("old"), kind], "type_field": "kind"} | {"extensions": more}
    )
    set_id = metadata.create(first, "Set", "", 1)
    fixed = {"old": "O", "new": "N", "aa": "A", "bb": "B"}
    settings = SourceMetadata(set_id, import_map={"Fach": "kind"}, fixed_values=fixed)
    sources.change_metadata(source_id, settings, 1)
    runner = MetadataRunner(database, metadata, clock)

    document = json.loads(built(exports, source_id).read_bytes())
    assert document["set"] == "Set v1"
    assert (document["records"][0]["metadata_set"], document["records"][0]["metadata"]) == (
        None,
        {},
    )
    runner._compute_some()
    second = first.model_copy(
        update={"fields": (parse_definition({"fields": [field("new")]}).fields[0], first.fields[1])}
    )
    metadata.save(set_id, second, "Set", "", expected_edits=1)
    pages = [FoundPage(f"{SITE}{n}", "file", extra={"Fach": "a"}) for n in range(1, 3)]
    sources.replace_list(source_id, pages, 1)
    runner._compute_some()

    document = json.loads(built(exports, source_id, only="all", gone=True).read_bytes())
    assert document["set"] == "Set v2"
    records = document["records"]
    assert [one["metadata_set"] for one in records] == ["Set v2", "Set v2", "Set v1", "Set v1"]
    assert records[0]["metadata"] == {"new": "N", "kind": "a", "aa": "A"}
    assert records[0]["labels"] == {"kind": "a"}
    assert records[0]["origins"]["kind"] == {"origin": "import", "detail": "Fach"}
    assert records[3]["metadata"] == {"old": "O"}

    def header_of(**options: Any) -> list[str]:
        file = built(exports, source_id, "csv", only="all", gone=True, **options)
        with file.open(newline="", encoding="utf-8-sig") as f:
            return next(csv.reader(f, delimiter=";"))

    header = header_of(headings="keys")
    names = [name.removesuffix("__origin") for name in header if name.endswith("__origin")]
    assert names == ["new", "kind", "aa", "old"]  # `bb` is of a type that no page has
    named = [name for name in header_of(origins=False) if name.startswith("Feld")]
    assert named == ["Feld", "Feld 2", "Feld 3", "Feld 4"]  # also the one that is gone


def test_all_texts_in_one_file(source_id: int, exports: ExportService) -> None:
    for plain, ending, rule in ((False, "md", "---"), (True, "txt", "=" * 72)):
        export_id = exports.begin(source_id, "text", ExportOptions(plain=plain), 1)
        assert finished(exports, export_id).rows == 4
        path, name = exports.file(export_id)
        assert name == f"schoene-liste-2026-12-24.{ending}"
        parts = path.read_text("utf-8").split(f"\n\n{rule}\n\n")
        assert parts[0] == f"{SITE}1\n\nText 1"
        assert len(parts) == 4


def test_plain_texts(database: Database, source_id: int, exports: ExportService) -> None:
    with database.write() as session:
        session.execute(update(RecordText).values(content="# Titel\n\n**fett**"))
    with zipfile.ZipFile(built(exports, source_id, "zip", plain=True)) as archive:
        assert archive.read("texte/0001-title-1.txt").endswith(b"\n\nTitel\n\nfett")
    first = json.loads(built(exports, source_id, plain=True).read_bytes())["records"][0]
    assert (first["content_format"], first["content"]) == ("text", "Titel\n\nfett")


def test_only_the_texts(
    database: Database, clock: Clock, sources: SourceService, source_id: int, exports: ExportService
) -> None:
    """Nobody wants metadata, so no file has an empty place for them."""
    MetadataRunner(database, MetadataService(database, clock), clock)._compute_some()
    sources.want_only_texts(source_id, 1)
    document = json.loads(built(exports, source_id, evidence=True, uris=True).read_bytes())
    assert "set" not in document
    first = document["records"][0]
    assert not {"metadata", "metadata_set", "origins", "evidence", "labels", "uris"} & first.keys()
    assert first["import"] == {"Fach": "F1"}
    for words in ({}, {"column.url": "Adresse", "import": "Liste"}):
        with built(exports, source_id, "csv", words=words).open(
            newline="", encoding="utf-8-sig"
        ) as f:
            header = next(csv.reader(f, delimiter=";"))
        assert not [one for one in header if "metadata" in one or one.startswith("page.")]
        assert "content" in header
    with zipfile.ZipFile(built(exports, source_id, "zip")) as archive:
        assert "index.json" in archive.namelist()
        assert "metadata.json" not in archive.namelist()


def test_a_name_without_letters(
    sources: SourceService, source_id: int, exports: ExportService
) -> None:
    other = sources.create(SourceDraft("list", name="漢字"), 1)
    export_id = exports.begin(other, "csv", ExportOptions(), 1)

    view = finished(exports, export_id)
    assert (view.file_name, view.rows) == ("export-2026-12-24.csv", 0)


def test_which_records(sources: SourceService, source_id: int, exports: ExportService) -> None:
    """Selected is what "read" would read: neither unticked pages nor those that are gone."""
    sources.decide_pages(source_id, [2], take=False)
    sources.replace_list(source_id, [FoundPage(f"{SITE}{n}", "file") for n in (1, 2, 4)], 1)

    assert urls(built(exports, source_id)) == ["1", "4"]
    assert urls(built(exports, source_id, only="all")) == ["1", "2", "4"]
    assert urls(built(exports, source_id, gone=True)) == ["1", "3", "4"]
    assert urls(built(exports, source_id, only="all", gone=True)) == ["1", "2", "3", "4"]


@pytest.mark.parametrize("format", ["json", "jsonl", "csv"])
def test_a_page_with_a_doubt_waits_for_the_user(
    database: Database,
    clock: Clock,
    sources: SourceService,
    source_id: int,
    exports: ExportService,
    format: Any,
) -> None:
    def held(**options: Any) -> list[str]:
        text = built(exports, source_id, format, **options).read_text("utf-8-sig")
        return [n for n in "1234" if f"{SITE}{n}" in text]

    with database.write() as session:
        note_fit(session, source_id, {2: "Ein Termin", 3: ""}, clock())
    assert held() == ["1", "4"]
    assert held(only="all") == ["1", "2", "3", "4"]
    sources.decide_pages(source_id, [2], take=True)
    assert held() == ["1", "2", "4"]


def test_only_what_has_changed(
    database: Database, clock: Clock, sources: SourceService, source_id: int, exports: ExportService
) -> None:
    """The page, its metadata, or that it went; and what has happened is what the status says."""
    runner = MetadataRunner(database, MetadataService(database, clock), clock)
    sources.replace_list(source_id, [FoundPage(f"{SITE}{n}", "file") for n in range(1, 8)], 1)
    add_records(database, clock, source_id, range(5, 7))
    runner._compute_some()
    assert exports.last_ready(source_id) is None
    built(exports, source_id)
    clock.advance(days=2)
    since = clock()
    # What was read just before may have been stored only after it.
    assert exports.last_ready(source_id) == since - timedelta(days=2, minutes=2)

    add_records(database, clock, source_id, range(7, 8))
    with database.write() as session:
        changed = {"last_changed_at": clock(), "status": "unchanged"}  # read again since
        session.execute(update(Record).where(Record.id == 1).values(changed))
        session.execute(update(Record).where(Record.id == 2).values(page_data={"title": "Other"}))
        mark_due(session, select(Record.id))  # but of most the values stay the same
    runner._compute_some()
    sources.replace_list(source_id, [FoundPage(f"{SITE}{n}", "file") for n in (1, 2, 3, 4, 7)], 1)
    sources.decide_pages(source_id, [3, 6], take=False)

    def found(**options: Any) -> dict[str, str]:
        path = built(exports, source_id, content=False, **options)
        document = json.loads(path.read_bytes())
        assert document["count"] == len(document["records"])
        assert document.get("since") == ("2026-12-26T10:30:00Z" if "since" in options else None)
        return {one["url"].removeprefix(SITE): one["status"] for one in document["records"]}

    day = since.isoformat()
    assert found(since=day) == {"1": "changed", "2": "changed", "7": "new"}
    some = {"1": "changed", "2": "changed", "7": "new"}
    left = {"5": "gone", "6": "gone"}
    assert found(since=day, gone=True) == some | left | {"3": "deselected"}
    assert found(since=day, only="all") == some | {"3": "changed"}
    assert found(since=day, only="all", gone=True) == some | left | {"3": "changed"}
    everything = found(gone=True)
    assert everything == {"1": "unchanged", "5": "gone"} | dict.fromkeys("247", "new")
    file_name = exports.list_exports()[3].file_name
    assert file_name == "schoene-liste-since-2026-12-26-to-2026-12-26.json"
    # The days are those of the user who has asked.
    built(exports, source_id, since="2026-12-26T00:00:00+14:00")
    file_name = exports.list_exports()[0].file_name
    assert file_name == "schoene-liste-since-2026-12-26-to-2026-12-27.json"


def test_a_failed_second_reading_keeps_the_record(
    database: Database, clock: Clock, source_id: int, exports: ExportService
) -> None:
    with database.write() as session:
        run = Run(
            **{"title": "R", "kind": "harvest", "state": "active", "contract": False},
            **{"options": {"format": "markdown"}, "pages_per_minute": 1, "pages_at_once": 1},
            **{"created_at": clock(), "source_id": source_id},
        )
        session.add(run)
        session.flush()
        clock.advance(days=1)
        for page_id, result in ((1, good()), (2, bad())):
            task = Task(run_id=run.id, page_id=page_id, finished_at=clock())
            store_result(session, task, result)

    document = json.loads(built(exports, source_id).read_bytes())
    first, second, *_ = document["records"]
    assert document["run"] == 1
    assert (first["status"], first["last_checked"]) == ("changed", "2026-12-25")
    assert (second["content"], second["last_checked"]) == ("Text 2", "2026-12-24")


def test_an_export_while_a_run_writes(
    database: Database,
    clock: Clock,
    source_id: int,
    exports: ExportService,
    sources: SourceService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It has the state of its beginning, and the writer does not wait."""
    pages = [FoundPage(f"{SITE}{n}", "file") for n in range(1, 9)]
    sources.replace_list(source_id, pages, 1)
    left = iter(range(5, 9))

    def write() -> None:
        page_id = next(left)
        add_records(database, clock, source_id, range(page_id, page_id + 1))
        with database.write() as session:
            session.execute(update(RecordText).values(content=f"New {page_id}"))

    on_every_piece(monkeypatch, write)
    document = json.loads(built(exports, source_id).read_bytes())

    assert document["count"] == len(document["records"]) == 4
    assert [one["content"] for one in document["records"]] == [f"Text {n}" for n in range(1, 5)]


def test_the_disk_is_full(
    source_id: int, exports: ExportService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ends before nothing is left, since the database needs some space too."""
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _: _Usage(10**6))
        view = finished(exports, exports.begin(source_id, "zip", ExportOptions(), 1))
        assert (view.state, view.error_code, view.file_name) == ("failed", "disk_full", None)

        def full(*_: object) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        patch.setitem(module._WRITERS, "json", full)
        view = finished(exports, exports.begin(source_id, "json", ExportOptions(), 1))
        assert view.error_code == "disk_full"
    assert names(tmp_path) == []
    with pytest.raises(ExportNotFoundError):
        exports.file(view.id)

    built(exports, source_id)  # the next one is not affected


def test_an_error(
    source_id: int, exports: ExportService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(module._WRITERS, "json", lambda *_: 1 / 0)

    view = finished(exports, exports.begin(source_id, "json", ExportOptions(), 1))

    assert (view.state, view.error_code) == ("failed", "internal_error")
    assert view.expires_at is not None
    assert names(tmp_path) == []


def test_a_restart_begins_again(
    database: Database,
    source_id: int,
    make_exports: MakeExports,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = make_exports()
    with monkeypatch.context() as patch:
        on_every_piece(patch, first._stopping.set)
        broken_off = first.begin(source_id, "json", ExportOptions(), 1)
        waiting = first.begin(source_id, "csv", ExportOptions(), 1)
        first.start()
        until(lambda: not first.running)
    assert names(tmp_path) == []
    assert [one.state for one in first.list_exports()] == ["waiting", "running"]
    (tmp_path / "exports" / f"{broken_off}.part").touch()  # as after a crash

    second = make_exports()
    second.start()

    assert finished(second, broken_off).state == "ready"
    assert finished(second, waiting).state == "ready"
    assert names(tmp_path) == [f"{broken_off}.json", f"{waiting}.csv"]


def test_expired_exports_go(
    clock: Clock, source_id: int, exports: ExportService, tmp_path: Path
) -> None:
    export_id = exports.begin(source_id, "json", ExportOptions(), 1)
    finished(exports, export_id)
    clock.advance(days=30)

    with pytest.raises(ExportNotFoundError):  # at once, not only after the next sweep
        exports.file(export_id)
    exports.wake()
    until(lambda: not exports.list_exports())
    until(lambda: not names(tmp_path))


def test_files_and_rows_belong_together(
    database: Database, source_id: int, make_exports: MakeExports, tmp_path: Path
) -> None:
    """After a crash, or a restore, which brings back the rows of exports but no files."""
    first = make_exports()
    first.start()
    kept, lost, other = (built(first, source_id) for _ in range(3))
    first.stop()
    lost.unlink()
    other.write_bytes(b"of another installation")
    (tmp_path / "exports" / "99.json").touch()

    second = make_exports()
    second.start()

    until(lambda: names(tmp_path) == [kept.name])
    until(lambda: len(second.list_exports()) == 1)


def test_removing_an_export(source_id: int, exports: ExportService, tmp_path: Path) -> None:
    export_id = exports.begin(source_id, "json", ExportOptions(), 1)
    finished(exports, export_id)

    exports.remove(export_id)

    assert names(tmp_path) == []
    assert exports.list_exports() == []
    for call in (exports.file, exports.remove):
        with pytest.raises(ExportNotFoundError):
            call(export_id)


def test_removing_an_export_makes_room_first(
    source_id: int, exports: ExportService, tmp_path: Path, database: Database
) -> None:
    """On a full disk the row may stay, but the file gives room for the next try."""
    export_id = exports.begin(source_id, "json", ExportOptions(), 1)
    finished(exports, export_id)

    with database.engine.connect() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER no_room BEFORE DELETE ON exports BEGIN SELECT RAISE(ABORT, 'full'); END"
        )
        connection.commit()
    with pytest.raises(IntegrityError):
        exports.remove(export_id)

    assert names(tmp_path) == []


def test_removing_an_export_in_work(
    source_id: int, make_exports: MakeExports, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exports = make_exports()
    export_id = exports.begin(source_id, "json", ExportOptions(), 1)
    removed: list[int] = []

    def remove() -> None:
        if not removed:
            removed.append(export_id)
            exports.remove(export_id)

    on_every_piece(monkeypatch, remove)
    exports.start()
    built(exports, source_id, "jsonl")

    assert removed
    assert names(tmp_path) == [f"{export_id + 1}.jsonl"]


def test_the_list(
    clock: Clock, sources: SourceService, source_id: int, exports: ExportService
) -> None:
    other = sources.create(SourceDraft("list", name="Other"), 1)
    first, second, third = (
        exports.begin(one, "json", ExportOptions(content=content), 1)
        for one, content in ((source_id, True), (other, True), (source_id, False))
    )

    assert [one.id for one in exports.list_exports()] == [third, second, first]
    assert [one.id for one in exports.list_exports(source_id)] == [third, first]


def test_an_equal_order_is_not_built_twice(source_id: int, make_exports: MakeExports) -> None:
    exports = make_exports()  # not started, so all orders wait
    first = exports.begin(source_id, "csv", ExportOptions(), 1)

    assert exports.begin(source_id, "csv", ExportOptions(), 2) == first
    others = {
        exports.begin(source_id, "json", ExportOptions(), 1),
        exports.begin(source_id, "csv", ExportOptions(content=False), 1),
    }
    assert len({first, *others}) == 3
    exports.start()
    finished(exports, first)
    assert exports.begin(source_id, "csv", ExportOptions(), 1) not in {first, *others}


def test_a_source_that_does_not_exist(source_id: int, exports: ExportService) -> None:
    with pytest.raises(SourceNotFoundError):
        exports.begin(99, "json", ExportOptions(), 1)


def test_the_files_go_with_the_source(
    database: Database, secrets: SecretBox, clock: Clock, source_id: int, tmp_path: Path
) -> None:
    """As the app wires both services."""
    settings = Settings(data_dir=tmp_path, export_days=2)
    state = create_public_app(settings, database, secrets, now=clock).state
    exports: ExportService = state.exports
    exports.start()
    try:
        path = built(exports, source_id)
        assert exports.list_exports()[0].expires_at == clock() + timedelta(days=2)
        state.sources.remove(source_id, 1)
        until(lambda: not path.exists())
    finally:
        exports.stop()


def test_the_server_runs_it(
    database: Database, source_id: int, make_exports: MakeExports, tmp_path: Path
) -> None:
    exports = make_exports()  # never started here, so only the server can build the file
    export_id = exports.begin(source_id, "json", ExportOptions(), 1)
    env = environment(DATA_DIR=str(tmp_path), EXPORT_DAYS="365")

    with running(env) as process:
        assert finished(exports, export_id).state == "ready"
        # The file can be there before the server listens for the signal.
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        process.terminate()
        assert process.wait(WAIT) == 0


_LARGE = """
import sys
from datetime import timedelta
from pathlib import Path
import harvester.app
from harvester.db import Database, create_db_engine, utcnow
from harvester.exports import service
from harvester.exports.service import ExportService
from harvester.exports.writers import ExportOptions

service.LONGEST_WAIT = timedelta(0)

def peak():
    status = Path("/proc/self/status").read_text()
    return int(status.split("VmHWM:")[1].split()[0]) / 1024

folder = Path(sys.argv[1])
exports = ExportService(Database(create_db_engine(folder / "harvester.db")), folder, utcnow,
                        timedelta(days=1))
exports.list_exports()
before = peak()
for format in ("json", "jsonl", "csv", "zip"):
    exports.begin(1, format, ExportOptions(), 1)
exports.start()
while any(one.state in ("waiting", "running") for one in exports.list_exports()):
    exports._stopping.wait(0.05)
exports.stop()
assert [one.rows for one in exports.list_exports()] == [20_000] * 4, exports.list_exports()
print(peak() - before)
"""


@pytest.mark.xdist_group("measured")
def test_the_memory_for_20_000_records(
    database: Database, clock: Clock, source_id: int, sources: SourceService, tmp_path: Path
) -> None:
    pages = [FoundPage(f"{SITE}{n}", "file") for n in range(1, 20_001)]
    sources.replace_list(source_id, pages, 1)
    add_records(database, clock, source_id, range(5, 20_001))
    with database.write() as session:
        text = "".join(f"word{n} " for n in range(600))[:5000]
        session.execute(update(RecordText).values(content="Title " + text))
    database.engine.dispose()

    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _LARGE, tmp_path],
        capture_output=True,
        text=True,
        timeout=100,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    more = float(done.stdout.splitlines()[-1])
    assert (tmp_path / "exports" / "1.json").stat().st_size > 100_000_000
    assert more < 100, more


def test_it_waits_for_the_metadata(
    database: Database,
    clock: Clock,
    source_id: int,
    exports: ExportService,
    sources: SourceService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "LONGEST_WAIT", timedelta(minutes=10))
    monkeypatch.setattr(module, "LOOK_AGAIN", 0.01)
    waiting = exports.begin(source_id, "json", ExportOptions(), 1)
    other = sources.create(SourceDraft("list", name="Other"), 1)
    assert finished(exports, exports.begin(other, "json", ExportOptions(), 1)).rows == 0
    assert [one.state for one in exports.list_exports(source_id)] == ["waiting"]

    MetadataRunner(database, MetadataService(database, clock), clock)._compute_some()
    view = finished(exports, waiting)
    assert (view.state, view.outdated) == ("ready", 0)
    (first, *_) = json.loads(exports.file(waiting)[0].read_bytes())["records"]
    assert first["metadata_set"] == "WLO Basis v1"

    with database.write() as session:
        session.execute(
            update(RecordMetadata).where(RecordMetadata.record_id < 3).values(state="due")
        )
    waiting = exports.begin(source_id, "json", ExportOptions(), 1)
    clock.advance(minutes=9)
    time.sleep(0.1)
    assert exports.list_exports(source_id)[0].state == "waiting"
    clock.advance(minutes=1)
    view = finished(exports, waiting)
    assert (view.state, view.outdated) == ("ready", 2)


def test_a_preview_has_its_full_address(
    database: Database, clock: Clock, source_id: int, tmp_path: Path, exports: ExportService
) -> None:
    previews = PreviewService(database, tmp_path, clock)
    sources = SourceService(database, clock)
    sources.update(source_id, SourceDraft("list", name="L"), 1)
    previews.renew(source_id)
    shot, *_ = previews.waiting({}, 1)
    previews.keep(shot, b"a picture")
    with database.write() as session:
        tokens = session.scalars(select(Preview.token).order_by(Preview.record_id))
        path = path_of(tokens.all()[0])
        values = {
            "u": {"value": path, "origin": "page"},
            "m": {"value": [path, "https://a.example/"], "origin": "page"},
            "t": {"value": f"see {path}", "origin": "page"},
        }
        session.execute(update(RecordMetadata).values(values=values, state="done"))

    path_to_file = built(exports, source_id, "zip", only="all", base_url="https://h.example")

    with zipfile.ZipFile(path_to_file) as archive:
        first, *_ = json.loads(archive.read("metadata.json"))["records"]
        assert archive.read(first["screenshot_file"]) == b"a picture"
    assert first["metadata"] == {
        "u": f"https://h.example{path}",
        "m": [f"https://h.example{path}", "https://a.example/"],
        "t": f"see {path}",
    }


def test_the_uris(
    database: Database, clock: Clock, sources: SourceService, source_id: int, exports: ExportService
) -> None:
    metadata = MetadataService(database, clock)
    metadata.sync_builtin()
    mapped = b"value;label_de;uri\nr;Rot;https://a.example/r\nb;Blau;\n"
    metadata.import_vocabulary("codes.csv", mapped)
    metadata.import_vocabulary("words.csv", b"A\nB")

    def listed(key: str, list_: str, **more: Any) -> dict[str, Any]:
        return {"key": key, "label": {"de": key}, "type": "vocabulary", "vocabulary": list_} | more

    fields = [
        listed("Fach", "wlo:taxonid", multiple=True),
        listed("Farbe", "codes"),
        listed("Wort", "words"),
        listed("Lizenz", "wlo:commonlicense_key", page_sources=["license"]),
        {"key": "V", "label": {"de": "V"}, "type": "text", "page_sources": ["license_version"]},
    ]
    set_id = metadata.create(parse_definition({"fields": fields}), "Set", "", 1)
    fixed: dict[str, Any] = {"Fach": ["Mathematik", "Physik"], "Farbe": "Rot"}
    fixed |= {"Wort": "A", "Lizenz": "CC BY 4.0"}
    sources.change_metadata(source_id, SourceMetadata(set_id, fixed_values=fixed), 1)
    MetadataRunner(database, metadata, clock)._compute_some()

    subjects = [f"http://w3id.org/openeduhub/vocabs/discipline/{one}" for one in ("380", "460")]
    licence = "https://creativecommons.org/licenses/by/4.0/"
    document = json.loads(built(exports, source_id, uris=True).read_bytes())
    assert document["records"][0]["uris"] == {
        "Fach": subjects,
        "Farbe": "https://a.example/r",
        "Lizenz": licence,
    }

    def row_of(**options: Any) -> dict[str, str]:
        file = built(exports, source_id, "csv", uris=True, origins=False, **options)
        with file.open(newline="", encoding="utf-8-sig") as f:
            return next(csv.DictReader(f, delimiter=";"))

    row = row_of()
    named = [one for one in row if one.endswith("(URI)")]
    assert named == ["Fach (URI)", "Farbe (URI)", "Lizenz (URI)"]
    assert row["Fach (URI)"] == " | ".join(subjects)
    assert row["Lizenz (URI)"] == licence
    # Where the values are the URIs already, a second column would say nothing.
    row = row_of(vocabulary="values", headings="keys")
    assert [one for one in row if one.endswith("__uri")] == ["Farbe__uri", "Lizenz__uri"]
    assert row["Fach"] == " | ".join(subjects)

"""Stable links from the order to the file, with the real thread."""

import csv
import errno
import io
import json
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Final, NamedTuple
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from conftest import Clock
from harvester.accounts.errors import TooManyAttemptsError
from harvester.db import Database
from harvester.exports import service as exports_module
from harvester.exports.writers import ExportOptions
from harvester.feeds.models import Feed
from harvester.feeds.service import (
    MAX_FEEDS,
    FeedFormat,
    FeedNotFoundError,
    FeedNotReadyError,
    FeedService,
    Served,
    TooManyFeedsError,
    changes,
    read_since,
)
from harvester.metadata.models import RecordMetadata
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.records.models import Record, RecordText
from harvester.records.service import RecordService
from harvester.sources.errors import AdminNeededError, OneTimeError, SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import (
    FoundPage,
    SourceDraft,
    SourceMetadata,
    SourceService,
    note_fit,
)
from sourcing import add_users, insert_records
from speed import WAIT, cost_of, in_turns

SITE: Final = "https://example.org/"
ANNA, BEN = 1, 2
type MakeFeeds = Callable[..., FeedService]


@pytest.fixture
def sources(database: Database, clock: Clock) -> SourceService:
    add_users(database)
    MetadataService(database, clock).sync_builtin()
    return SourceService(database, clock)


@pytest.fixture
def source_id(database: Database, clock: Clock, sources: SourceService) -> int:
    """The list "Schöne Liste" with the pages 1 to 4, read a day ago."""
    source_id = sources.create(SourceDraft("list", name="Schöne Liste"), ANNA)
    sources.replace_list(source_id, [FoundPage(f"{SITE}{n}", "file") for n in range(1, 5)], ANNA)
    add_records(database, clock() - timedelta(days=1), source_id, range(1, 5))
    return source_id


def add_records(database: Database, moment: datetime, source_id: int, pages: range) -> None:
    with database.write() as session:
        insert_records(
            session,
            [
                {
                    **{"page_id": page_id, "source_id": source_id, "status": "unchanged"},
                    **{"state": "success", "word_count": 1, "content_hash": "-"},
                    "title": f'Title "status": "x"; {page_id}',
                    **{"format": "markdown", "content": f"Text {page_id}\n\n;Größe"},
                    **{"warnings": [], "page_data": {}},
                    **{name: moment for name in ("first_read_at", "last_changed_at")},
                    "last_checked_at": moment,
                }
                for page_id in pages
            ],
        )


@pytest.fixture
def make_feeds(database: Database, clock: Clock, tmp_path: Path) -> Iterator[MakeFeeds]:
    made: list[FeedService] = []

    def make(**options: Any) -> FeedService:
        made.append(FeedService(database, tmp_path, clock, **options))
        return made[-1]

    yield make
    for feeds in made:
        feeds.stop()


@pytest.fixture
def feeds(make_feeds: MakeFeeds) -> FeedService:
    feeds = make_feeds()
    feeds.start()
    return feeds


def until(condition: Callable[[], object], seconds: float = WAIT) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)  # a link may be opened 60 times a minute, by the clock that stands still


def served(feeds: FeedService, token: str) -> Served:
    """What the link gives, once its first file is there."""
    found: list[Served] = []

    def is_there() -> bool:
        try:
            found.append(feeds.open(token))
        except FeedNotReadyError:
            return False
        return True

    until(is_there)
    return found[0]


def touch(database: Database, page_id: int, **values: Any) -> None:
    with database.write() as session:
        session.execute(update(Record).where(Record.page_id == page_id).values(**values))


def urls(content: bytes) -> list[str]:
    return [one["url"].removeprefix(SITE) for one in json.loads(content)["records"]]


def files(tmp_path: Path) -> list[str]:
    return sorted(path.name for path in (tmp_path / "feeds").iterdir())


def test_a_link(
    database: Database, clock: Clock, feeds: FeedService, source_id: int, tmp_path: Path
) -> None:
    view, token = feeds.create(source_id, " Suche ", "json", ExportOptions(content=False), BEN)

    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)  # 256 bits
    with database.read() as session:
        row = session.scalars(select(Feed)).one()
        assert token not in str(vars(row))
    assert (view.name, view.format, view.created_by, view.uses) == ("Suche", "json", BEN, 0)
    found = served(feeds, token)
    document = json.loads(found.path.read_bytes())
    assert (document["source"], document["count"]) == ("Schöne Liste", 4)
    assert urls(found.path.read_bytes()) == ["1", "2", "3", "4"]
    assert "content" not in document["records"][0]
    assert found.file_name == "schoene-liste.json"
    # Whoever goes on from there loses nothing that was being stored just then.
    assert found.as_of == clock() - exports_module.SETTLED
    assert document["exported_at"] == f"{found.as_of:%Y-%m-%dT%H:%M:%SZ}"
    (view,) = feeds.list(source_id)
    assert (view.uses, view.last_used_at) == (1, clock())
    assert (view.rows, view.size) == (4, found.path.stat().st_size)


def test_unknown_and_revoked_links(
    database: Database, feeds: FeedService, source_id: int, tmp_path: Path
) -> None:
    view, token = feeds.create(source_id, "A", "csv", ExportOptions(), BEN)
    served(feeds, token)
    assert len(files(tmp_path)) == 3  # with the places of the records in it

    feeds.revoke(source_id, view.id, BEN)

    assert files(tmp_path) == []
    assert feeds.list(source_id) == []
    for one in (token, "x" * 43, "", "../x", "x" * 10_000, "ü" * 43):
        with pytest.raises(FeedNotFoundError):
            feeds.open(one)
    with pytest.raises(FeedNotFoundError):
        feeds.revoke(source_id, view.id, BEN)
    with pytest.raises(SourceNotFoundError):
        feeds.revoke(source_id + 1, view.id, BEN)
    with database.read() as session:
        assert session.scalars(select(Feed.revoked_at)).one() is not None


def test_a_contract_source_is_for_admins(
    database: Database, feeds: FeedService, source_id: int
) -> None:
    with database.write() as session:
        session.execute(update(Source).values(contract=True, contract_note="x"))
    with pytest.raises(AdminNeededError):
        feeds.create(source_id, "A", "csv", ExportOptions(), BEN)
    view, _ = feeds.create(source_id, "A", "csv", ExportOptions(), ANNA)
    with pytest.raises(AdminNeededError):
        feeds.revoke(source_id, view.id, BEN)
    feeds.revoke(source_id, view.id, ANNA)


def test_only_some_links_and_only_for_a_source(feeds: FeedService, source_id: int) -> None:
    for _ in range(MAX_FEEDS):
        view, _token = feeds.create(source_id, "A", "csv", ExportOptions(), BEN)
    with pytest.raises(TooManyFeedsError):
        feeds.create(source_id, "A", "csv", ExportOptions(), BEN)
    feeds.revoke(source_id, view.id, BEN)
    feeds.create(source_id, "A", "csv", ExportOptions(), BEN)
    with pytest.raises(SourceNotFoundError):
        feeds.create(99, "A", "csv", ExportOptions(), BEN)


def test_a_source_that_goes_takes_its_links_with_it(
    database: Database, clock: Clock, make_feeds: MakeFeeds, source_id: int, tmp_path: Path
) -> None:
    feeds = make_feeds()
    feeds.start()
    sources = SourceService(database, clock, on_removed=feeds.wake)
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    served(feeds, token)

    with database.write() as session:  # the removal of a large one takes a while
        session.execute(update(Source).values(removing_at=clock()))
    with pytest.raises(FeedNotFoundError):
        feeds.open(token)
    sources.remove(source_id, ANNA)

    until(lambda: files(tmp_path) == [])
    with pytest.raises(FeedNotFoundError):
        feeds.open(token)


def test_the_first_file_is_built_only_once_and_asked_for_again(
    make_feeds: MakeFeeds, source_id: int
) -> None:
    feeds = make_feeds()  # nobody builds yet
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    with pytest.raises(FeedNotReadyError) as raised:
        feeds.open(token)
    assert 1 <= raised.value.retry_after <= 60
    assert feeds.list(source_id)[0].uses == 0
    feeds.start()
    served(feeds, token)


def test_it_is_built_again_at_most_every_ten_minutes_and_only_for_news(
    database: Database, clock: Clock, feeds: FeedService, source_id: int, tmp_path: Path
) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    first = served(feeds, token)

    touch(database, 1, title="New", last_changed_at=clock(), last_checked_at=clock())
    clock.advance(minutes=9)
    feeds.wake()
    time.sleep(0.1)
    assert feeds.open(token).etag == first.etag

    clock.advance(minutes=1)
    feeds.wake()
    until(lambda: feeds.open(token).etag != first.etag)
    second = feeds.open(token)
    assert json.loads(second.path.read_bytes())["records"][0]["title"] == "New"
    assert second.as_of == first.as_of + timedelta(minutes=10)
    assert first.path.is_file()  # a moment longer, for whoever is about to read it

    clock.advance(minutes=30)
    feeds.wake()
    time.sleep(0.1)
    assert feeds.open(token).etag == second.etag  # nothing new


@pytest.mark.parametrize(
    "change",
    [
        update(RecordMetadata).values(computed_at=datetime(2027, 1, 1, tzinfo=UTC)),
        update(Page).where(Page.id == 2).values(decision="rejected"),
        update(Page).where(Page.id == 2).values(gone_at=datetime(2027, 1, 1, tzinfo=UTC)),
        update(Page).where(Page.id == 2).values(moved_at=datetime(2027, 1, 1, tzinfo=UTC)),
        update(Source).values(name="Other"),
    ],
)
def test_what_counts_as_news(
    database: Database, clock: Clock, feeds: FeedService, source_id: int, change: Any
) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    first = served(feeds, token).etag
    with database.write() as session:
        session.execute(change)
    clock.advance(minutes=10)
    feeds.wake()
    until(lambda: feeds.open(token).etag != first)


def test_the_old_file_is_there_while_a_new_one_is_built(
    database: Database,
    clock: Clock,
    feeds: FeedService,
    source_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    first = served(feeds, token)
    building, go_on = threading.Event(), threading.Event()

    class Usage(NamedTuple):
        free: int

    def usage(_: object) -> Usage:
        building.set()
        go_on.wait(WAIT)
        return Usage(10**12)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    touch(database, 1, title="New", last_checked_at=clock())
    clock.advance(minutes=10)
    feeds.wake()
    assert building.wait(WAIT)
    try:
        assert feeds.open(token).etag == first.etag
        assert urls(feeds.open(token).path.read_bytes()) == ["1", "2", "3", "4"]
    finally:
        go_on.set()
    until(lambda: feeds.open(token).etag != first.etag)


def test_a_full_disk_leaves_the_old_file(
    database: Database,
    clock: Clock,
    feeds: FeedService,
    source_id: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    first = served(feeds, token)

    def full(*_: object) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(shutil, "disk_usage", full)
    touch(database, 1, title="New", last_checked_at=clock())
    clock.advance(minutes=10)
    feeds.wake()
    until(lambda: feeds.list(source_id)[0].error_code == "disk_full")
    assert feeds.open(token).etag == first.etag
    assert len(files(tmp_path)) == 3
    monkeypatch.undo()
    clock.advance(minutes=10)
    feeds.wake()
    until(lambda: feeds.list(source_id)[0].error_code is None)
    assert feeds.open(token).etag != first.etag


def test_after_a_restart_and_after_a_restore(
    make_feeds: MakeFeeds, source_id: int, tmp_path: Path
) -> None:
    feeds = make_feeds()
    feeds.start()
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    first = served(feeds, token)
    feeds.stop()
    assert feeds.list(source_id)[0].uses == 1
    (tmp_path / "feeds" / "9-1.json.part").write_text("broken off")

    again = make_feeds()
    assert again.list(source_id)[0].uses == 1  # `stop` has stored it
    again.start()
    until(lambda: len(files(tmp_path)) == 3)
    assert again.open(token).etag == first.etag
    again.stop()

    for path in (tmp_path / "feeds").iterdir():  # a backup has no files
        path.unlink()
    third = make_feeds()
    third.start()
    assert urls(served(third, token).path.read_bytes()) == ["1", "2", "3", "4"]
    assert third.open(token).etag != first.etag


def test_sixty_a_minute(clock: Clock, feeds: FeedService, source_id: int) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    _, other = feeds.create(source_id, "B", "json", ExportOptions(), ANNA)
    served(feeds, token)
    clock.advance(minutes=1)
    for _ in range(60):
        feeds.open(token)
    with pytest.raises(TooManyAttemptsError) as raised:
        feeds.open(token)
    assert raised.value.retry_after == 60
    served(feeds, other)
    clock.advance(minutes=1)
    feeds.open(token)


def test_the_domain_wins_over_the_address_of_the_day(
    make_feeds: MakeFeeds, source_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    write = exports_module.RecordFiles.write

    def spy(self: Any, *args: Any, **more: Any) -> Any:
        seen.append(args[2].base_url)
        return write(self, *args, **more)

    monkeypatch.setattr(exports_module.RecordFiles, "write", spy)
    options = ExportOptions(base_url="http://192.0.2.7:8090")
    feeds = make_feeds(domain="h.example")
    feeds.start()
    served(feeds, feeds.create(source_id, "A", "json", options, ANNA)[1])
    assert seen == ["https://h.example"]


# Only what has changed


@pytest.mark.parametrize(
    ("text", "moment"),
    [
        ("2026-12-01", datetime(2026, 12, 1, tzinfo=UTC)),
        ("2026-12-01T10:30:00Z", datetime(2026, 12, 1, 10, 30, tzinfo=UTC)),
        ("2026-12-01T10:30:00", datetime(2026, 12, 1, 10, 30, tzinfo=UTC)),
        ("2026-12-01T10:30:00+01:00", datetime(2026, 12, 1, 9, 30, tzinfo=UTC)),
        # A plus sign that nobody has encoded arrives as a blank.
        ("2026-12-01T10:30:00 01:00", datetime(2026, 12, 1, 9, 30, tzinfo=UTC)),
        ("2026-12-01 10:30", datetime(2026, 12, 1, 10, 30, tzinfo=UTC)),
        ("Tue, 01 Dec 2026 10:30:00 GMT", datetime(2026, 12, 1, 10, 30, tzinfo=UTC)),
        *(
            (bad, None)
            for bad in ("", "x", "GMT", "2026-13-01", "0001-01-01T00:00+14:00", "1" * 5000)
        ),
    ],
)
def test_the_moments_in_an_address(text: str, moment: datetime | None) -> None:
    assert read_since(text) == moment


def test_a_day_of_a_time_zone() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    day = read_since("2026-12-24", berlin)
    assert day == datetime(2026, 12, 23, 23, tzinfo=UTC)
    assert f"{day:%Y-%m-%d}" == "2026-12-24"
    assert read_since("2026-07-01", berlin) == datetime(2026, 6, 30, 22, tzinfo=UTC)


@pytest.fixture
def changed(database: Database, clock: Clock, source_id: int) -> datetime:
    """Since this moment page 2 has changed, 3 is gone, 5 is new, and of 4 the metadata."""
    since, now = clock(), clock() + timedelta(minutes=1)
    with database.write() as session:
        session.add(
            Page(
                **{"source_id": source_id, "url": f"{SITE}5", "url_key": f"{SITE}5", "node": "x"},
                **{"origin": "file", "decision": "selected", "first_seen_at": now},
                **{"last_seen_at": now},
            )
        )
        session.execute(update(Page).where(Page.id == 3).values(gone_at=now))
    add_records(database, now, source_id, range(5, 6))
    touch(database, 2, last_changed_at=now)
    with database.write() as session:
        session.execute(
            update(RecordMetadata).where(RecordMetadata.record_id == 4).values(changed_at=now)
        )
    clock.advance(minutes=5)
    return since


@pytest.mark.parametrize("format", ["json", "jsonl", "csv"])
def test_changes(feeds: FeedService, source_id: int, changed: datetime, format: Any) -> None:
    _, token = feeds.create(source_id, "A", format, ExportOptions(gone=True), ANNA)
    found = served(feeds, token)

    def records(content: bytes) -> list[dict[str, Any]]:
        if format == "json":
            document = json.loads(content)
            assert document["count"] == len(document["records"])
            return list(document["records"])
        if format == "jsonl":
            return [json.loads(line) for line in content.decode().splitlines()]
        text = io.StringIO(content.decode("utf-8-sig"), newline="")
        return list(csv.DictReader(text, delimiter=";"))

    everything = records(found.path.read_bytes())
    assert [one["status"] for one in everything] == [
        *("unchanged", "unchanged", "gone", "unchanged", "unchanged")
    ]
    some = records(b"".join(changes(found, changed)))
    assert [(one["url"][-1], one["status"]) for one in some] == [
        *(("2", "changed"), ("3", "gone"), ("4", "changed"), ("5", "new"))
    ]
    # Else they are what they are in the whole file.
    assert [one | {"status": ""} for one in some] == [
        one | {"status": ""} for one in everything[1:]
    ]
    assert records(b"".join(changes(found, changed + timedelta(days=1)))) == []
    assert len(records(b"".join(changes(found, changed - timedelta(days=9))))) == 5


def test_changes_say_since_when(feeds: FeedService, source_id: int, changed: datetime) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    found = served(feeds, token)
    document = json.loads(b"".join(changes(found, changed)))
    assert document["since"] == "2026-12-24T10:30:00Z"
    assert urls(b"".join(changes(found, changed))) == ["2", "4", "5", "3"]


type Look = Callable[[], tuple[dict[str, str], dict[str, str]]]


@pytest.fixture
def look(clock: Clock, feeds: FeedService, source_id: int) -> Look:
    """What a program gets that has fetched everything once and then only changes: the status of
    each page in these, and in the whole file."""
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    seen = [served(feeds, token)]

    def statuses(content: bytes) -> dict[str, str]:
        records = json.loads(content)["records"]
        return {one["url"].removeprefix(SITE): one["status"] for one in records}

    def look() -> tuple[dict[str, str], dict[str, str]]:
        clock.advance(minutes=10)
        feeds.wake()
        until(lambda: feeds.open(token).etag != seen[-1].etag)
        seen.append(feeds.open(token))
        clock.advance(minutes=10)
        some = b"".join(changes(seen[-1], seen[-2].as_of))
        return statuses(some), statuses(seen[-1].path.read_bytes())

    return look


def test_the_changes_have_every_page_that_comes_or_goes(
    database: Database, sources: SourceService, source_id: int, look: Look
) -> None:
    def everything(*pages: int) -> dict[str, str]:
        return {str(one): "unchanged" for one in pages}

    sources.decide_pages(source_id, [2], take=False)
    assert look() == ({"2": "deselected"}, everything(1, 3, 4))
    sources.decide_pages(source_id, [2], take=True)
    assert look() == ({"2": "changed"}, everything(1, 2, 3, 4))
    sources.decide_node(source_id, "example.org/", "", take=False)
    assert look() == (dict.fromkeys("1234", "deselected"), {})
    sources.decide_node(source_id, "example.org/", "", take=True)
    assert look() == (dict.fromkeys("1234", "changed"), everything(1, 2, 3, 4))

    def upload(*numbers: int) -> None:
        pages = [FoundPage(f"{SITE}{n}", "file") for n in numbers]
        sources.replace_list(source_id, pages, ANNA)

    upload(1, 2, 3)
    assert look() == ({"4": "gone"}, everything(1, 2, 3))
    upload(1, 2, 3, 4)
    assert look() == ({"4": "changed"}, everything(1, 2, 3, 4))


def test_a_doubt_takes_a_page_out_until_a_user_says_take(
    database: Database, clock: Clock, sources: SourceService, source_id: int, look: Look
) -> None:
    rest = dict.fromkeys("134", "unchanged")
    with database.write() as session:
        note_fit(session, source_id, {2: "Ein Termin"}, clock())
    assert look() == ({"2": "deselected"}, rest)
    sources.decide_pages(source_id, [2], take=True)
    assert look() == ({"2": "changed"}, rest | {"2": "unchanged"})


@pytest.mark.parametrize("format", ["json", "jsonl", "csv"])
def test_a_page_that_was_left_out_says_only_its_address(
    feeds: FeedService, sources: SourceService, source_id: int, clock: Clock, format: Any
) -> None:
    """It may have been left out for its rights."""
    since = clock()
    sources.decide_pages(source_id, [2], take=False)
    _, token = feeds.create(source_id, "A", format, ExportOptions(gone=True), ANNA)
    found = served(feeds, token)
    assert b"Text 2" not in found.path.read_bytes()
    some = b"".join(changes(found, since))
    assert f"{SITE}2".encode() in some
    assert b"deselected" in some
    assert b"Text" not in some
    assert b"Title" not in some
    if format == "csv":
        rows = list(csv.reader(io.StringIO(some.decode("utf-8-sig"), newline=""), delimiter=";"))
        assert len({len(row) for row in rows}) == 1


@pytest.mark.parametrize("format", ["json", "jsonl", "csv"])
def test_a_correction_by_hand_is_a_change(
    database: Database, clock: Clock, feeds: FeedService, source_id: int, format: Any
) -> None:
    metadata = MetadataService(database, clock)
    MetadataRunner(database, metadata, clock)._compute_some()
    records = RecordService(database, metadata, clock)
    key = records.get(1).metadata.fields[0].field.key
    # The clock moves before the thread can look for the first time, and later only after a change:
    # a look at the new time but before the change would be the last one for ten minutes.
    clock.advance(minutes=5)
    _, token = feeds.create(source_id, "A", format, ExportOptions(), ANNA)
    seen = served(feeds, token)
    for by_hand in (True, False):
        if by_hand:
            records.set_manual(1, key, "Von Hand", BEN)
        else:
            records.clear_manual(1, key)
        clock.advance(minutes=10)
        feeds.wake()
        until(partial(lambda etag: feeds.open(token).etag != etag, seen.etag))
        as_of, seen = seen.as_of, feeds.open(token)
        some = b"".join(changes(seen, as_of + exports_module.SETTLED))
        assert some.count(b"example.org/1") == some.count(b"example.org/") > 0
        assert (b"Von Hand" in some) == by_hand
    records.clear_manual(1, key)  # nothing is there any more
    clock.advance(minutes=10)
    feeds.wake()
    time.sleep(0.1)
    assert feeds.open(token).etag == seen.etag


def test_a_contract_stops_the_links_until_an_admin_switches_them_on(
    feeds: FeedService, sources: SourceService, source_id: int, tmp_path: Path
) -> None:
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), BEN)
    served(feeds, token)
    draft = SourceDraft("list", name="Schöne Liste")
    sources.update(source_id, draft, BEN)
    feeds.open(token)
    contract = replace(draft, contract=True, contract_note="Mail")
    sources.update(source_id, contract, ANNA)
    with pytest.raises(FeedNotFoundError):
        feeds.open(token)
    (view,) = feeds.list(source_id)
    assert (view.is_stopped, view.as_of, view.size) == (True, None, None)
    feeds.wake()
    until(lambda: files(tmp_path) == [])

    with pytest.raises(AdminNeededError):
        feeds.resume(source_id, view.id, BEN)
    with pytest.raises(FeedNotFoundError):
        feeds.resume(source_id, 99, ANNA)
    feeds.resume(source_id, view.id, ANNA)
    until(lambda: feeds.list(source_id)[0].as_of)
    assert urls(served(feeds, token).path.read_bytes()) == ["1", "2", "3", "4"]
    # Another change of the source leaves alone what an admin has decided.
    sources.update(source_id, replace(contract, name="Other"), ANNA)
    feeds.open(token)
    # Without the contract it does not go on by itself, but everybody may switch it on.
    sources.update(source_id, draft, ANNA)
    sources.update(source_id, contract, ANNA)
    sources.update(source_id, draft, ANNA)
    assert feeds.list(source_id)[0].is_stopped
    feeds.resume(source_id, view.id, BEN)
    until(lambda: feeds.list(source_id)[0].as_of)
    feeds.open(token)


def test_a_file_that_goes_before_it_is_read(feeds: FeedService, source_id: int) -> None:
    view, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    found = served(feeds, token)
    going_on = changes(found, datetime(2026, 1, 1, tzinfo=UTC))  # it has its files already
    feeds.revoke(source_id, view.id, ANNA)
    assert len(json.loads(b"".join(going_on))["records"]) == 4
    with pytest.raises(FeedNotFoundError):
        changes(found, datetime(2026, 1, 1, tzinfo=UTC))


def test_an_empty_source(feeds: FeedService, sources: SourceService, source_id: int) -> None:
    empty = sources.create(SourceDraft("list", name="Leer"), ANNA)
    formats: tuple[FeedFormat, ...] = ("json", "jsonl", "csv")
    for format in formats:
        _, token = feeds.create(empty, "A", format, ExportOptions(), ANNA)
        found = served(feeds, token)
        some = b"".join(changes(found, datetime(2026, 1, 1, tzinfo=UTC)))
        if format == "json":
            assert json.loads(some)["records"] == []
        else:
            assert some == found.path.read_bytes()


@pytest.mark.xdist_group("measured")
def test_50_000_records_while_a_run_writes(
    database: Database, clock: Clock, sources: SourceService, make_feeds: MakeFeeds
) -> None:
    source_id = sources.create(SourceDraft("list", name="Large"), ANNA)
    pages = [FoundPage(f"{SITE}{n}", "file") for n in range(1, 50_001)]
    sources.replace_list(source_id, pages, ANNA)
    for first in range(1, 50_001, 10_000):
        some = range(first, first + 10_000)
        add_records(database, clock() - timedelta(days=1), source_id, some)
    with database.write() as session:
        session.execute(update(RecordText).values(content="word " * 400))
    feeds = make_feeds()
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    stop = threading.Event()
    waits: list[float] = []

    def run() -> None:
        page = 0
        while not stop.is_set():
            page = page % 50_000 + 1
            started = time.perf_counter()
            touch(database, page, title="New", last_changed_at=clock(), last_checked_at=clock())
            waits.append(time.perf_counter() - started)
            time.sleep(0.002)

    writer = threading.Thread(target=run)
    writer.start()
    try:
        began = time.perf_counter()
        feeds.start()
        until(lambda: feeds.list(source_id)[0].rows)
        took = time.perf_counter() - began
    finally:
        stop.set()
        writer.join()
    print(f"the file {took:.1f} s, a result waits {max(waits):.2f} s at most")
    assert in_turns(waits, took)  # nobody waits for the file
    found = feeds.open(token)
    document = json.loads(found.path.read_bytes())
    assert document["count"] == len(document["records"]) == 50_000
    some = json.loads(b"".join(changes(found, clock())))
    assert cost_of(lambda: b"".join(changes(found, clock())), 1) < 1
    # One state of the database: what the file calls new is what it gives as changed.
    news = [one["url"] for one in document["records"] if one["title"] == "New"]
    assert [one["url"] for one in some["records"]] == news


# A stable link from before there were URIs in the files. Its three files in ``older/`` were made by
# the harvester of commit 9e04770, for the source of `filled` and with `make_link`; the options in
# the database did not say anything about URIs then.
OLDER: Final = Path(__file__).parent / "older"
FORMATS: Final = ("csv", "jsonl", "json")
PAGE: Final = {"license": {"id": "CC-BY-SA-4.0", "source": "json-ld", "confidence": "high"}}


@pytest.fixture
def filled(database: Database, clock: Clock, sources: SourceService, source_id: int) -> int:
    """Pages with a subject, which is a URI, and a licence, which is none."""
    metadata = MetadataService(database, clock)
    wlo = next(one.id for one in metadata.list_sets() if one.builtin_key == "wlo_base")
    fixed = {"ccm:taxonid": ["Mathematik", "Physik"]}
    with database.write() as session:
        session.execute(update(Record).values(page_data=PAGE))
    sources.change_metadata(source_id, SourceMetadata(wlo, fixed_values=fixed), 1)
    MetadataRunner(database, metadata, clock)._compute_some()
    clock.advance(minutes=5)
    return source_id


def make_link(feeds: FeedService, source_id: int, format: Any) -> str:
    options = ExportOptions(content=False, headings="keys")
    return feeds.create(source_id, "A", format, options, 1)[1]


@pytest.mark.parametrize("format", FORMATS)
def test_an_older_link_goes_on(
    database: Database,
    clock: Clock,
    make_feeds: MakeFeeds,
    filled: int,
    tmp_path: Path,
    format: str,
) -> None:
    feeds = make_feeds()
    token = make_link(feeds, filled, format)
    feeds.start()
    made = served(feeds, token)
    feeds.stop()
    with database.write() as session:
        link = session.get_one(Feed, 1)
        link.options = {key: one for key, one in link.options.items() if key != "uris"}
    older = OLDER / f"link.{format}"
    pairs = {
        made.path: older,
        made.index: OLDER / f"link-{format}.index",
        made.removed: OLDER / f"link-{format}.removed",
    }
    for path, file in pairs.items():
        assert path.read_bytes() == file.read_bytes()  # the same as before, byte by byte
        shutil.copyfile(file, path)

    # With the new version nothing is built again, and nothing has changed.
    feeds = make_feeds()
    feeds.start()
    clock.advance(minutes=20)
    feeds.wake()
    known = served(feeds, token)
    assert (known.path, known.etag) == (made.path, made.etag)
    since = clock()
    assert SITE.encode() not in b"".join(changes(known, since))

    # Then a page changes: only this one is news, in the columns that the program knows.
    touch(database, 2, last_changed_at=clock(), title="Neu")
    clock.advance(minutes=20)
    feeds.wake()
    until(lambda: feeds.open(token).etag != made.etag)
    new = feeds.open(token)
    some = b"".join(changes(new, since))
    assert [one for one in range(1, 5) if f"{SITE}{one}".encode() in some] == [2]
    assert b"uri" not in new.path.read_bytes()
    before = older.read_bytes().splitlines()
    after = new.path.read_bytes().splitlines()
    at = next(n for n, one in enumerate(before) if f"{SITE}2".encode() in one)
    first = 1 if format == "json" else 0  # its start says when the file was made
    assert after[first:at] + after[at + 1 :] == before[first:at] + before[at + 1 :]


def test_an_order_has_no_links(
    database: Database, sources: SourceService, source_id: int, feeds: FeedService
) -> None:
    """Those that it has from before rest, and go on when it is kept up to date again."""
    _, token = feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    assert served(feeds, token)
    with database.write() as session:
        session.execute(update(Source).values(purpose="once"))
    with pytest.raises(OneTimeError):
        feeds.create(source_id, "A", "json", ExportOptions(), ANNA)
    with pytest.raises(FeedNotFoundError):
        feeds.open(token)
    with database.write() as session:
        session.execute(update(Source).values(purpose="keep"))
    assert served(feeds, token)

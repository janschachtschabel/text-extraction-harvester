"""The numbers against data that were counted by hand, and how long counting takes."""

import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import insert, text, update
from sqlalchemy.orm import Session

from conftest import Clock
from harvester import statistics as module
from harvester.db import Database
from harvester.llm.models import LlmJob, LlmUsage
from harvester.metadata.definition import Label, parse_definition
from harvester.metadata.models import RecordMetadata
from harvester.metadata.service import MetadataService
from harvester.metadata.vocabulary import Entry
from harvester.queue.models import Run, Task
from harvester.records.models import Record
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page
from harvester.sources.service import SourceDraft, SourceMetadata, SourceService
from harvester.statistics import Figures, MonthFigure, Spread, Statistics, WorkerFigure
from harvester.workers.models import Worker
from sourcing import add_users, insert_records
from speed import WAIT, cost_of

NOW: Final = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)


def field(key: str, **more: Any) -> dict[str, Any]:
    return {"key": key, "label": {"de": key.upper(), "en": key}, "type": "text"} | more


SET: Final = {
    "fields": [
        field("title"),
        field("kind", type="vocabulary", vocabulary="kinds"),
        field("off", active=False),
    ],
    "type_field": "kind",
    "extensions": [
        {
            "key": "e",
            "label": {"de": "E"},
            "type_value": "event",
            "by_llm": False,
            "fields": [field("place")],
        },
        {"key": "p", "label": {"de": "P"}, "type_value": "person", "fields": [field("born")]},
    ],
}


@pytest.fixture
def sources(database: Database, clock: Clock) -> tuple[int, int]:
    """One with the set above, and one with the template."""
    add_users(database)
    metadata = MetadataService(database, clock)
    metadata.sync_builtin()
    kinds = [Entry(value=one, label=Label(de=one)) for one in ("event", "person")]
    metadata.create_vocabulary(Label(de="Art"), kinds, key="kinds")
    service = SourceService(database, clock)
    first, second = (service.create(SourceDraft("list", name=name), 1) for name in "AB")
    service.change_metadata(
        first, SourceMetadata(metadata.create(parse_definition(SET), "Set", "", 1)), 1
    )
    return first, second


def add_page(session: Session, source_id: int, number: int, **values: Any) -> int:
    known = {"decision": "selected", "read_state": "success", "node": "x", "origin": "file"}
    url = f"https://example.org/{source_id}/{number}"
    page = Page(
        **{"source_id": source_id, "url": url, "url_key": url},
        **{"first_seen_at": NOW, "last_seen_at": NOW},
        **(known | values),
    )
    session.add(page)
    session.flush()
    return page.id


def add_record(session: Session, source_id: int, number: int, **values: tuple[Any, str]) -> None:
    page_id = add_page(session, source_id, number)
    insert_records(
        session,
        [
            {
                **{"page_id": page_id, "source_id": source_id, "status": "new", "state": "success"},
                **{"word_count": 1, "format": "text", "content_hash": "-", "content": "x"},
                **{"warnings": [], "page_data": {}, "first_read_at": NOW, "last_changed_at": NOW},
                "last_checked_at": NOW,
            }
        ],
    )
    stored = {key: {"value": value, "origin": origin} for key, (value, origin) in values.items()}
    for one in stored.values():
        if one["value"] is None:
            del one["value"]
    record = Record.__table__.c
    ids = session.query(record.id).filter(record.page_id == page_id)
    session.execute(
        update(RecordMetadata)
        .where(RecordMetadata.record_id.in_(ids))
        .values(values=stored, state="done"),
        execution_options={"synchronize_session": False},
    )


def figures(database: Database, clock: Clock, source_id: int | None = None) -> Figures:
    found = Statistics(database, clock).figures(source_id, patience=20)
    assert found is not None
    return found


def test_the_pages_and_the_errors(
    database: Database, clock: Clock, sources: tuple[int, int]
) -> None:
    first, second = sources
    with database.write() as session:
        kinds: list[dict[str, Any]] = [
            {},
            {"read_state": "partial"},
            *({"read_state": "failed", "error_code": one} for one in ("timeout", "x", "timeout")),
            {"read_state": None},
            {"decision": "open", "read_state": None},
            {"decision": "rejected"},
            {"doubt": ""},
            {"doubt": "x", "read_state": "failed", "error_code": "timeout"},
            {"decision": "open", "read_state": None, "doubt": "x"},
            {"gone_at": NOW, "read_state": "failed", "error_code": "not_found"},
        ]
        for number, values in enumerate(kinds):
            add_page(session, first, number, **values)
        add_page(session, second, 1)
    found = figures(database, clock, first)
    pages = {"success": 1, "partial": 1, "failed": 3, "unread": 1}
    pages |= {"kept_back": 2, "unselected": 3, "gone": 1}
    assert found.pages == pages
    assert found.errors == [("timeout", 2), ("x", 1)]
    assert figures(database, clock).pages == pages | {"success": 2}


def test_the_fields(database: Database, clock: Clock, sources: tuple[int, int]) -> None:
    first, second = sources
    with database.write() as session:
        add_record(session, first, 1, title=("A", "page"), kind=("event", "import"))
        add_record(
            session, first, 2, title=("A", "llm"), kind=("event", "manual"), place=("X", "llm")
        )
        add_record(session, first, 3, title=("A", "page"), kind=("event", "llm"), off=("x", "page"))
        add_record(session, first, 4, title=(None, "manual"))
        add_record(session, second, 1, title=("A", "page"))
    found = figures(database, clock, first)
    assert found.records == 4
    assert [(one.key, one.filled, one.of, one.origins) for one in found.fields] == [
        ("title", 3, 4, {"page": 2, "llm": 1}),
        ("kind", 3, 4, {"import": 1, "manual": 1, "llm": 1}),
        # A type that the model has named does not choose the extension unless it may.
        ("place", 1, 2, {"llm": 1}),
    ]
    assert list(found.fields[0].origins) == ["page", "llm"]
    assert found.fields[0].label.get("de") == "TITLE"
    everything = figures(database, clock)
    assert everything.records == 5
    assert {one.key: (one.filled, one.of) for one in everything.fields}["title"] == (3, 4)


def test_the_spread_of_the_values(
    database: Database, clock: Clock, sources: tuple[int, int]
) -> None:
    """Of every field with a list, whatever the set is about; counted by hand."""
    first, second = sources
    metadata, service = MetadataService(database, clock), SourceService(database, clock)
    tastes = [Entry(value=f"t{n}", label=Label(de=f"T{n}", en=f"Taste {n}")) for n in range(14)]
    metadata.create_vocabulary(Label(de="Geschmack"), tastes, key="tastes")
    choice = {"type": "vocabulary", "vocabulary": "tastes"}
    recipes = {
        "fields": [
            field("title"),
            field("same", **choice),
            field("taste", **choice, multiple=True),
            field("off", **choice, active=False),
            field("never", **choice),
        ]
    }
    set_id = metadata.create(parse_definition(recipes), "Recipes", "", 1)
    service.change_metadata(first, SourceMetadata(set_id), 1)
    with database.write() as session:
        for n in range(1, 13):
            some = [f"t{one}" for one in range(n)]  # t0 is in all 12 of them, t11 in one
            add_record(
                *(session, first, n),
                title=("A", "page"),
                same=("t1", "fixed"),
                taste=(some, "llm"),
                off=("t1", "page"),
            )
        add_record(session, first, 13, taste=(["t0", "own word"], "manual"), same=(None, "manual"))
        add_record(session, second, 1, title=("A", "page"))

    def names(spread: Spread) -> list[tuple[str, int]]:
        return [
            (one if isinstance(one, str) else one.get("en"), number)
            for one, number in spread.values
        ]

    spread = figures(database, clock, first).spread
    # What tells the most comes first.
    assert [one.key for one in spread] == ["taste", "same", "never"]
    taste, same, never = spread
    assert taste.label.get("de") == "TASTE"
    counted = [("Taste 0", 13), *((f"Taste {n}", 12 - n) for n in range(1, 10))]
    assert names(taste) == counted
    assert (taste.others, taste.empty) == (2 + 1 + 1, 0)  # t10, t11 and the word of its own
    assert (names(same), same.others, same.empty) == ([("Taste 1", 12)], 0, 1)
    assert (never.values, never.others, never.empty) == ([], 0, 13)
    assert [one.key for one in figures(database, clock, second).spread] != []  # the template
    everything = figures(database, clock).spread
    assert everything[0] == taste


def test_the_spread_of_a_type_of_content(
    database: Database, clock: Clock, sources: tuple[int, int]
) -> None:
    """A field of an extension is empty only where it could be filled. Two lists under one key are
    two fields, and a word of no list stands for itself."""
    first, second = sources
    metadata, service = MetadataService(database, clock), SourceService(database, clock)
    entries = [Entry(value="1", label=Label(de="Eins"))]
    metadata.create_vocabulary(Label(de="Zahlen"), entries, key="numbers")
    metadata.create_vocabulary(
        Label(de="Noten"), [Entry(value="1", label=Label(de="Sehr gut"))], key="marks"
    )
    place = field("place", type="vocabulary", vocabulary="numbers")
    extension = {"key": "e", "label": {"de": "E"}, "type_value": "event", "fields": [place]}
    kind = field("kind", type="vocabulary", vocabulary="kinds")
    one = {"fields": [kind], "type_field": "kind", "extensions": [extension]}
    two = {"fields": [field("place", type="vocabulary", vocabulary="marks")]}
    for source_id, name, definition in ((first, "One", one), (second, "Two", two)):
        set_id = metadata.create(parse_definition(definition), name, "", 1)
        service.change_metadata(source_id, SourceMetadata(set_id), 1)
    with database.write() as session:
        add_record(session, first, 1, kind=("event", "page"), place=("1", "llm"))
        add_record(session, first, 2, kind=("event", "page"), place=("2", "llm"))
        add_record(session, first, 3, kind=("event", "page"))
        add_record(session, first, 4, kind=("person", "page"))
        add_record(session, second, 1, place=("1", "llm"))
    found = figures(database, clock).spread
    assert {(one.key, len(one.values), one.empty) for one in found} == {
        ("kind", 2, 0),
        ("place", 2, 1),
        ("place", 1, 0),
    }
    values = [dict(one.values) for one in found if one.key == "place"]
    assert {Label(de="Eins"): 1, "2": 1} in values
    assert {Label(de="Sehr gut"): 1} in values


def test_the_days_and_the_workers(
    database: Database, clock: Clock, sources: tuple[int, int]
) -> None:
    first, second = sources
    with database.write() as session:
        for one in ("Alpha", "Beta"):
            session.add(
                Worker(
                    **{"name": one, "name_key": one, "base_url": one, "key_sealed": "-"},
                    **{"state": "ready", "state_since": NOW, "created_at": NOW},
                )
            )
        for source_id in (first, second, None):
            session.add(
                Run(
                    **{"title": "x", "kind": "harvest", "state": "finished", "options": {}},
                    **{"contract": False, "pages_per_minute": 1, "pages_at_once": 1},
                    **{"created_at": NOW, "source_id": source_id},
                )
            )
        session.flush()
        ended = [
            (1, 1, "done", NOW),
            (1, 2, "partial", NOW - timedelta(hours=1)),
            (1, 1, "failed", NOW),
            (1, 1, "cancelled", NOW),
            (1, None, "done", datetime(2026, 12, 23, 23, 30, tzinfo=UTC)),
            (1, 1, "done", datetime(2026, 11, 25, 0, 0, tzinfo=UTC)),
            (1, 1, "done", datetime(2026, 11, 24, 22, 0, tzinfo=UTC)),
            (2, 1, "done", NOW),
            (3, 2, "done", NOW),
            (1, 1, "queued", None),
        ]
        session.execute(
            insert(Task),
            [
                {
                    **{"run_id": run, "worker_id": worker, "state": state, "finished_at": at},
                    **{"position": n, "url": "x", "host": "x"},
                }
                for n, (run, worker, state, at) in enumerate(ended)
            ],
        )
    found = figures(database, clock, first)
    days = [(date(2026, 12, 24), 2), (date(2026, 12, 23), 1), (date(2026, 11, 25), 1)]
    assert found.days == days
    assert found.workers == [
        WorkerFigure("Alpha", 2, 1),
        WorkerFigure("Beta", 1, 0),
        WorkerFigure(None, 1, 0),
    ]
    assert figures(database, clock).days == [(date(2026, 12, 24), 4), *days[1:]]
    berlin = Statistics(database, clock, ZoneInfo("Europe/Berlin")).figures(first, 20)
    assert berlin
    assert berlin.days == [(date(2026, 12, 24), 3), (date(2026, 11, 25), 1)]


def add_tasks(session: Session, source_id: int, *ended: datetime) -> None:
    run = Run(
        **{"title": "x", "kind": "harvest", "state": "finished", "options": {}},
        **{"contract": False, "pages_per_minute": 1, "pages_at_once": 1},
        **{"created_at": NOW, "source_id": source_id},
    )
    session.add(run)
    session.flush()
    rows = [
        {"run_id": run.id, "state": "done", "finished_at": at, "position": n}
        | {"url": "x", "host": "x"}
        for n, at in enumerate(ended)
    ]
    session.execute(insert(Task), rows)


def test_a_day_of_a_zone_with_a_half_hour(
    database: Database, clock: Clock, sources: tuple[int, int]
) -> None:
    before = datetime(2026, 12, 23, 18, 29, tzinfo=UTC)
    with database.write() as session:
        add_tasks(session, sources[0], before, before + timedelta(minutes=2))
    for zone in ("Asia/Kolkata", "Asia/Kathmandu"):
        found = Statistics(database, clock, ZoneInfo(zone)).figures(sources[0], 20)
        assert found
        midnight = zone == "Asia/Kolkata"
        assert dict(found.days) == (
            {date(2026, 12, 24): 1, date(2026, 12, 23): 1} if midnight else {date(2026, 12, 24): 2}
        )


@pytest.mark.parametrize(
    ("keep", "since"),
    [(None, None), (90, None), (30, None), (7, date(2026, 12, 18)), (1, date(2026, 12, 24))],
)
def test_they_say_since_when_they_count(
    database: Database,
    clock: Clock,
    sources: tuple[int, int],
    keep: int | None,
    since: date | None,
) -> None:
    """Older pages may be cleaned up already, so that a day would have too few."""
    with database.write() as session:
        add_tasks(session, sources[0], *(NOW - timedelta(days=n) for n in range(29)))
    span = None if keep is None else timedelta(days=keep)
    found = Statistics(database, clock, keep=span).figures(sources[0], 20)
    assert found
    assert found.since == since
    first = since or date(2026, 11, 26)
    assert min(day for day, _ in found.days) == first
    assert found.workers == [WorkerFigure(None, len(found.days), 0)]


def test_the_cost(database: Database, clock: Clock, sources: tuple[int, int]) -> None:
    first, second = sources
    jobs = [
        (first, "1.25", 10, datetime(2026, 12, 1, tzinfo=UTC)),
        (first, None, 5, datetime(2026, 12, 2, tzinfo=UTC)),
        (first, "0.5", 1, datetime(2026, 11, 30, 23, 59, tzinfo=UTC)),
        (first, None, 0, datetime(2026, 10, 1, tzinfo=UTC)),  # it has asked nothing
        (first, "9", 1, datetime(2025, 12, 31, tzinfo=UTC)),
        (second, "2", 1, datetime(2026, 1, 1, tzinfo=UTC)),
    ]
    with database.write() as session:
        for source_id, cost, calls, at in jobs:
            session.add(
                LlmJob(
                    **{"source_id": source_id, "kind": "run", "calls": calls, "created_at": at},
                    **{"tokens_input": calls, "cost": None if cost is None else Decimal(cost)},
                )
            )
    mine = [
        MonthFigure(date(2026, 12, 1), 15, Decimal("1.25"), True),
        MonthFigure(date(2026, 11, 1), 1, Decimal("0.5"), False),
    ]
    assert figures(database, clock, first).months == mine
    january = MonthFigure(date(2026, 1, 1), 1, Decimal(2), False)
    assert figures(database, clock).months == [*mine, january]

    with database.write() as session:  # each row is a call for a chat or a selection
        for source, cost, at in (
            (first, "0.25", datetime(2026, 11, 3, tzinfo=UTC)),
            (None, "0.5", datetime(2026, 1, 9, tzinfo=UTC)),
        ):
            tokens = {"tokens_input": 9, "tokens_cached": 0, "tokens_output": 1}
            row = LlmUsage(purpose="chat", source_id=source, cost=Decimal(cost), at=at, **tokens)
            session.add(row)
    mine[1] = MonthFigure(date(2026, 11, 1), 2, Decimal("0.75"), False)
    january = MonthFigure(date(2026, 1, 1), 2, Decimal("2.5"), False)
    assert figures(database, clock, first).months == mine
    assert figures(database, clock).months == [*mine, january]


def test_nothing_and_nobody(database: Database, clock: Clock, sources: tuple[int, int]) -> None:
    found = figures(database, clock, sources[0])
    assert (found.days, found.errors, found.fields, found.months, found.workers) == ([],) * 5
    with pytest.raises(SourceNotFoundError):
        figures(database, clock, 99)


def test_slow_numbers_are_kept(
    database: Database, clock: Clock, sources: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int | None] = []
    go_on = threading.Event()
    count = module.count

    def slow(session: Session, source_id: int | None, *more: Any) -> Figures:
        calls.append(source_id)
        go_on.wait(WAIT)
        return count(session, source_id, *more)

    monkeypatch.setattr(module, "count", slow)
    statistics = Statistics(database, clock)
    assert statistics.figures(patience=0.01) is None
    assert statistics.figures(patience=0.01) is None
    assert calls == [None]  # once for all who ask
    monkeypatch.setattr(module, "PATIENCE", 0.0)
    go_on.set()
    first = statistics.figures(patience=10)
    assert first is not None
    clock.advance(minutes=9)
    assert statistics.figures() is first
    clock.advance(minutes=1)
    go_on.clear()
    assert statistics.figures(patience=0.01) is first  # until there are newer ones
    go_on.set()
    second = statistics.figures(patience=10)
    assert second is not None
    assert second.made_at == clock()

    monkeypatch.setattr(module, "PATIENCE", 100.0)
    clock.advance(minutes=10)
    assert statistics.figures(patience=10) is not statistics.figures(patience=10)


@pytest.mark.xdist_group("measured")
def test_200_000_records(
    database: Database, clock: Clock, sources: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page gets an answer in a second, and the numbers soon after."""
    first, _ = sources
    kinds = [field(f"k{n}", type="vocabulary", vocabulary="kinds", multiple=True) for n in range(8)]
    definition = parse_definition({"fields": [field("title"), *kinds]})
    set_id = MetadataService(database, clock).create(definition, "Large", "", 1)
    SourceService(database, clock).change_metadata(first, SourceMetadata(set_id), 1)
    with database.write() as session:
        session.execute(
            text(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 200000) "
                "INSERT INTO pages (id, source_id, url, url_key, node, origin, decision, "
                "first_seen_at, last_seen_at, read_state) "
                "SELECT i, :source, 'u' || i, 'u' || i, 'x', 'file', 'selected', :now, :now, "
                "'success' FROM n"
            ),
            {"source": first, "now": "2026-12-24 10:00:00.000000"},
        )
        session.execute(
            text(
                "INSERT INTO records (id, page_id, source_id, status, state, word_count, format, "
                "content_hash, warnings, page_data, first_read_at, last_changed_at, "
                "last_checked_at) SELECT id, id, source_id, 'new', 'success', 1, 'text', '-', "
                "'[]', '{}', first_seen_at, first_seen_at, first_seen_at FROM pages"
            )
        )
        value = '{"value": "some words of a value", "origin": "llm", "detail": "gpt"}'
        values = ", ".join(f'"field{n}": {value}' for n in range(10))
        listed = '{"value": ["event", "person"], "origin": "llm", "detail": "gpt"}'
        values = ", ".join((values, *(f'"k{n}": {listed}' for n in range(8))))
        kind = '"title": {"value": "T", "origin": "page"}'
        session.execute(
            text(
                'INSERT INTO record_metadata (record_id, state, "values", notes) '
                "SELECT id, 'done', :values, '{}' FROM records"
            ),
            {"values": f"{{{kind}, {values}}}"},
        )
    assert module.PATIENCE <= 1
    monkeypatch.setattr(module, "PATIENCE", 0.0)  # so that they are kept on a fast computer, too
    statistics = Statistics(database, clock)
    started = time.perf_counter()
    assert statistics.figures(first, patience=0.01) is None  # it does not wait for the end
    found = statistics.figures(first, patience=WAIT)
    print("counted in", time.perf_counter() - started)
    assert found is not None
    assert (found.records, found.pages["success"]) == (200_000, 200_000)
    assert (found.fields[0].key, found.fields[0].filled) == ("title", 200_000)
    assert [one.values[0][1] for one in found.spread] == [200_000] * 8
    assert statistics.figures(first) is found
    assert cost_of(lambda: statistics.figures(first), 0.1) < 0.1

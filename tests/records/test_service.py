"""What becomes of a result, and the records as users see them."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from conftest import Clock
from harvester.app import create_public_app
from harvester.db import Database
from harvester.queue.models import Run, Task
from harvester.records.models import Record, RecordText
from harvester.records.service import (
    RecordCounts,
    RecordFilter,
    RecordNotFoundError,
    RecordService,
    page_fields,
    store_result,
)
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.workers.client import PageError, PageResult
from queue_tools import Harness, bad, good, page_data
from sourcing import add_users

SITE = "https://example.org/"


@pytest.fixture
def source_id(database: Database, clock: Clock) -> int:
    """A list with the pages 1 (a), 2 (b) and 3 (c)."""
    add_users(database)
    sources = SourceService(database, clock)
    source_id = sources.create(SourceDraft("list", name="List"), 1)
    pages = [FoundPage(f"{SITE}{name}", "file", title=f"Listed {name}") for name in "abc"]
    sources.replace_list(source_id, pages, 1)
    return source_id


@pytest.fixture
def records(database: Database) -> RecordService:
    return RecordService(database)


def read(**changes: Any) -> PageResult:
    status = changes.pop("status", "success")
    return PageResult.model_validate({"status": status, "data": page_data(**changes)})


def store(
    database: Database,
    clock: Clock,
    result: PageResult,
    page_id: int | None = 1,
    format: str = "markdown",
) -> None:
    """Hand ``result`` over as the queue does, for a page of a new run."""
    with database.write() as session:
        run = Run(
            title="Run",
            kind="harvest",
            state="active",
            options={"format": format},
            contract=False,
            pages_per_minute=60,
            pages_at_once=8,
            created_at=clock(),
        )
        session.add(run)
        session.flush()
        task = Task(run_id=run.id, page_id=page_id, finished_at=clock())
        store_result(session, task, result)


def record(database: Database) -> Record:
    with database.read() as session:
        return session.scalars(select(Record)).one()


def text(database: Database) -> str:
    with database.read() as session:
        return session.scalars(select(RecordText.content)).one()


def page(database: Database, page_id: int = 1) -> Page:
    with database.read() as session:
        found = session.get(Page, page_id)
        assert found is not None
        return found


# Storing


def test_the_first_reading(database: Database, clock: Clock, source_id: int) -> None:
    metadata = {"title": "Declared", "lrmi": {"a": 1}}
    result = read(final_url=SITE + "x", metadata=metadata, warnings=("w",), status="partial")
    store(database, clock, result, format="text")

    one = record(database)
    assert (one.page_id, one.source_id, one.run_id) == (1, source_id, 1)
    assert (one.status, one.state, one.format) == ("new", "partial", "text")
    assert (one.title, text(database), one.final_url) == ("Title", "Text", SITE + "x")
    assert (one.page_data, one.warnings) == (metadata, ["w"])
    assert one.first_read_at == one.last_changed_at == one.last_checked_at == clock()
    seen = page(database)
    assert (seen.read_at, seen.read_state, seen.error_code) == (clock(), "partial", None)


def test_the_same_page_only_moves_the_check(
    database: Database, clock: Clock, source_id: int
) -> None:
    license = {"id": "CC-BY-4.0", "source": "rel-license"}
    first = {"license": license, "modified": "2026-12-01"}
    store(database, clock, read(content="One  two\n", metadata=first, status="partial"))
    began = clock()
    clock.advance(days=1)
    second = {"license": license | {"source": "json-ld"}, "modified": "2026-12-24"}
    again = read(
        **{"content": " One\ntwo", "metadata": second, "final_url": SITE + "x"},
        **{"warnings": ("w",), "mode_used": "browser"},
    )
    store(database, clock, again)

    one = record(database)
    assert (one.status, text(database), one.run_id) == ("unchanged", "One  two\n", 2)
    # What does not count as a change is fresh all the same.
    assert (one.page_data, one.final_url, one.warnings) == (second, SITE + "x", ["w"])
    assert (one.state, one.mode_used) == ("success", "browser")
    assert (one.first_read_at, one.last_changed_at) == (began, began)
    assert one.last_checked_at == clock()


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "Other"},
        {"metadata": {"license": {"id": "CC-BY-SA-4.0"}}},
        {"metadata": {"license": {"label": "All rights reserved"}}},
        {"metadata": {"description": "D"}},
        {"metadata": {"keywords": ["a"]}},
        {"metadata": {"authors": ["a"]}},
    ],
)
def test_what_else_makes_a_page_a_changed_one(
    database: Database, clock: Clock, source_id: int, changes: dict[str, Any]
) -> None:
    store(database, clock, read(metadata={"license": {"id": "CC-BY-4.0"}}))
    began = clock()
    clock.advance(days=1)
    store(database, clock, read(**({"metadata": {"license": {"id": "CC-BY-4.0"}}} | changes)))

    one = record(database)
    assert (one.status, one.first_read_at, one.last_changed_at) == ("changed", began, clock())


def test_another_text_replaces_the_record(database: Database, clock: Clock, source_id: int) -> None:
    store(database, clock, read())
    before, began = record(database), clock()
    clock.advance(days=1)
    store(database, clock, read(content="New", title="Other", metadata={"title": "x"}))

    one = record(database)
    assert (one.id, one.status, one.run_id) == (before.id, "changed", 2)
    assert (one.title, text(database), one.page_data) == ("Other", "New", {"title": "x"})
    assert one.content_hash != before.content_hash
    assert (one.first_read_at, one.last_changed_at) == (began, clock())


def test_a_failure_keeps_the_record_and_marks_it_as_old(
    database: Database, clock: Clock, source_id: int, records: RecordService
) -> None:
    store(database, clock, read())
    before = records.get(1)
    assert before.outdated is False
    clock.advance(days=1)
    store(database, clock, bad("not_found"))

    after = records.get(1)
    assert (text(database), after.status, after.last_checked_at) == (
        "Text",
        "new",
        before.last_checked_at,
    )
    assert (after.outdated, after.error_code) == (True, "not_found")
    seen = page(database)
    assert (seen.read_at, seen.read_state, seen.error_code) == (clock(), "failed", "not_found")

    store(database, clock, read())
    assert (records.get(1).outdated, records.get(1).error_code) == (False, None)


def short(words: int, code: str | None = "content_too_short") -> PageResult:
    result = read(status="partial", content="Please log in", word_count=words, title="Login")
    error = None if code is None else PageError(code=code, message="Short.")
    return result.model_copy(update={"error": error})


@pytest.mark.parametrize("state", ["success", "partial"])
def test_a_much_shorter_partial_reading_counts_as_a_failure(
    database: Database, clock: Clock, source_id: int, records: RecordService, state: str
) -> None:
    """Such as a login page in place of the text."""
    store(database, clock, read(word_count=7, status=state))
    before = records.get(1)
    clock.advance(days=1)
    store(database, clock, short(3))

    after = records.get(1)
    assert (text(database), after.title, after.run_id) == ("Text", "Title", before.run_id)
    assert after.last_checked_at == before.last_checked_at
    assert (after.outdated, after.error_code) == (True, "content_too_short")
    assert page(database).read_state == "failed"

    store(database, clock, short(3, code=None))
    assert (records.get(1).outdated, records.get(1).error_code) == (True, "content_too_short")


@pytest.mark.parametrize(("before", "words"), [(6, 3), (0, 0)])
def test_a_partial_reading_of_half_the_words_replaces_the_record(
    database: Database, clock: Clock, source_id: int, before: int, words: int
) -> None:
    store(database, clock, read(word_count=before))
    store(database, clock, short(words))

    assert (record(database).title, record(database).state) == ("Login", "partial")
    assert page(database).read_state == "partial"


def test_a_success_may_be_much_shorter(database: Database, clock: Clock, source_id: int) -> None:
    store(database, clock, read(word_count=100))
    store(database, clock, read(word_count=1, content="Moved."))

    assert text(database) == "Moved."


def test_a_failure_without_a_record(database: Database, clock: Clock, source_id: int) -> None:
    store(database, clock, bad())

    assert page(database).read_state == "failed"
    with database.read() as session:
        assert session.scalars(select(Record)).all() == []


@pytest.mark.parametrize("page_id", [None, 99])
def test_without_a_page_nothing_is_stored(
    database: Database, clock: Clock, source_id: int, page_id: int | None
) -> None:
    store(database, clock, read(), page_id)

    with database.read() as session:
        assert session.scalars(select(Record)).all() == []
        assert session.scalars(select(Page.read_state).distinct()).all() == [None]


def test_a_success_without_data_is_no_result(
    database: Database, clock: Clock, source_id: int
) -> None:
    """The queue then counts the page as failed."""
    with pytest.raises(ValueError, match="data"):
        store(database, clock, PageResult(status="success"))
    assert page(database).read_state is None


def test_the_queue_stores_what_it_reads(
    database: Database, secrets: SecretBox, clock: Clock, source_id: int
) -> None:
    sources = SourceService(database, clock)
    run_id = sources.start_run(source_id, 1, only_unread=False)
    harness = Harness(database, secrets, handler=store_result)

    async def work() -> None:
        with harness.fake() as fake:
            harness.register(fake)
            async with harness.running():
                await harness.until(lambda: harness.finished(run_id))

    asyncio.run(work())
    assert harness.counts(run_id) == {"done": 3}
    assert RecordService(database).counts(source_id).total == 3


def test_the_app_stores_results(database: Database, secrets: SecretBox) -> None:
    app = create_public_app(Settings(), database, secrets)

    assert app.state.dispatcher._ledger._handler is store_result
    assert isinstance(app.state.records, RecordService)


def test_the_id_of_a_removed_record_is_not_used_again(
    database: Database, clock: Clock, source_id: int
) -> None:
    store(database, clock, read())
    first = record(database).id
    with database.write() as session:
        session.execute(delete(Record))
        assert session.scalars(select(RecordText)).all() == []  # it goes with the record

    store(database, clock, read())

    assert record(database).id > first


# Reading


def test_the_list_and_its_filters(
    database: Database, clock: Clock, source_id: int, records: RecordService
) -> None:
    store(database, clock, read(title="Übung ÄPFEL 100%"), 1)
    store(database, clock, read(title=None, status="partial"), 2)
    store(database, clock, read(), 3)
    store(database, clock, read(content="New"), 3)

    def found(**filter: Any) -> list[int]:
        return [one.page_id for one in records.records(source_id, RecordFilter(**filter)).items]

    assert found() == [1, 2, 3]
    assert found(text="100%") == [1]
    assert found(text="übung äpfel") == found(text="ÜBUNG") == [1]
    assert found(text="listed B") == [2]  # the title from the list, where the page has none
    assert found(text="example.org/c") == [3]
    assert found(text="_") == []
    assert found(status="changed") == [3]
    assert found(state="partial") == [2]
    assert found(state="partial", status="changed") == []
    assert records.records(source_id + 1, RecordFilter()).items == []
    row = records.records(source_id, RecordFilter(state="partial")).items[0]
    assert (row.title, row.url, row.status, row.word_count) == ("Listed b", SITE + "b", "new", 1)
    assert not hasattr(row, "content")


def test_the_list_has_pages_of_50(
    database: Database, clock: Clock, source_id: int, records: RecordService
) -> None:
    pages = [FoundPage(f"{SITE}{n}", "file") for n in range(51)]
    SourceService(database, clock).replace_list(source_id, pages, 1)
    for page_id in range(4, 55):
        store(database, clock, read(), page_id)

    first, last = (records.records(source_id, RecordFilter(), page) for page in (0, 9))
    assert (len(first.items), first.total, first.page, first.pages) == (50, 51, 1, 2)
    assert (len(last.items), last.page) == (1, 2)


def test_one_record(
    database: Database, clock: Clock, source_id: int, records: RecordService
) -> None:
    metadata = {"title": "Declared", "license": {"id": "CC-BY-4.0", "source": "rel-license"}}
    store(database, clock, read(metadata=metadata, warnings=("w",)))
    with database.write() as session:
        session.execute(update(Page).where(Page.id == 1).values(extra={"Fach": "Mathe"}))

    view = records.get(1)
    assert (view.source_id, view.url, view.title) == (source_id, SITE + "a", "Title")
    assert (view.content, view.warnings, view.imported) == ("Text", ["w"], {"Fach": "Mathe"})
    assert view.page["title"] == "Declared"
    assert view.page["license"] == "CC-BY-4.0"
    with pytest.raises(RecordNotFoundError):
        records.get(2)


def test_the_counts(
    database: Database, clock: Clock, source_id: int, records: RecordService
) -> None:
    assert records.counts(source_id) == RecordCounts()
    store(database, clock, good("partial"), 1)
    store(database, clock, good(), 2)
    store(database, clock, good(), 2)
    store(database, clock, read(), 3)
    store(database, clock, read(content="New"), 3)
    store(database, clock, bad(), 3)

    assert records.counts(source_id) == RecordCounts(
        total=3, new=1, changed=1, unchanged=1, partial=1, outdated=1
    )


def test_the_fields_of_a_page() -> None:
    assert page_fields(
        {
            "title": "T",
            "keywords": ["a", "b"],
            "license": {"id": None, "label": "CC BY", "url": "https://l.example", "source": "text"},
            "images": [{"url": None, "alt": ""}, {"url": "https://i.example/1.png", "alt": ""}],
            "lrmi": {"x": 1},
        }
    ) == {
        "title": "T",
        "description": None,
        "keywords": ["a", "b"],
        "authors": [],
        "language": None,
        "license": "CC BY",
        "license_url": "https://l.example",
        "license_source": "text",
        "image": "https://i.example/1.png",
        "published": None,
        "modified": None,
        "site_name": None,
        "canonical_url": None,
    }


def test_strange_page_data_is_left_out() -> None:
    """The worker's answer has no model here, and another version may send something else."""
    strange = {"title": 5, "keywords": "a", "authors": [None, "A"], "license": "x", "images": [1]}
    fields = page_fields(strange)

    assert fields["authors"] == ["A"]
    assert [value for name, value in fields.items() if name != "authors" and value] == []

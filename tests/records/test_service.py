"""What becomes of a result, and the records as users see them."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from conftest import Clock
from harvester.accounts.models import User
from harvester.app import create_public_app
from harvester.db import Database
from harvester.metadata.definition import parse_definition
from harvester.metadata.engine import Value
from harvester.metadata.errors import FieldNotFoundError, MetadataValueError
from harvester.metadata.models import ManualValue
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.queue.models import Run, Task
from harvester.records.models import Record, RecordText
from harvester.records.service import (
    FieldView,
    ManualView,
    MetadataView,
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
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata, SourceService
from harvester.workers.client import PageError, PageResult, Selector
from queue_tools import Harness, bad, good, page_data
from sourcing import add_users

SITE = "https://example.org/"
LABEL = {"de": "Feld"}
FIELDS: dict[str, Any] = {
    "fields": [
        {"key": "t", "label": LABEL, "type": "text", "page_sources": ["title"], "max_length": 9},
        {"key": "n", "label": LABEL, "type": "integer"},
        {"key": "p", "label": LABEL, "type": "text", "pattern": "[a-z]+"},
        {"key": "l", "label": LABEL, "type": "vocabulary", "vocabulary": "levels"},
        {
            **{"key": "m", "label": LABEL, "type": "vocabulary", "vocabulary": "levels"},
            **{"multiple": True, "page_sources": ["keywords"]},
        },
    ],
    "type_field": "l",
    "extensions": [
        {
            **{"key": "e", "label": LABEL, "type_value": "s"},
            "fields": [{"key": "o", "label": LABEL, "type": "text"}],
        }
    ],
}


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
def metadata(database: Database, clock: Clock, source_id: int) -> MetadataService:
    """With the set "S", which the source uses; its fields are those of `FIELDS`."""
    service = MetadataService(database, clock)
    service.sync_builtin()
    service.import_vocabulary("levels.csv", "value;de;en\nü;Übung;Exercise\ns;Spiel;Game".encode())
    set_id = service.create(parse_definition(FIELDS), "S", "", 1)
    settings = SourceMetadata(set_id, fixed_values={"n": "3", "l": "Spiel", "o": "x"})
    SourceService(database, clock).change_metadata(source_id, settings, 1)
    return service


@pytest.fixture
def records(database: Database, metadata: MetadataService, clock: Clock) -> RecordService:
    return RecordService(database, metadata, clock)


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
    with database.read() as session:
        assert len(session.scalars(select(Record)).all()) == 3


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


def read_together(database: Database, clock: Clock, *texts: str) -> list[tuple[str, str | None]]:
    """One run that finds these texts at the pages 1, 2 ...; what the queue and the page say."""
    said = []
    with database.write() as session:
        run = Run(
            **{"title": "Run", "kind": "harvest", "state": "active", "contract": False},
            **{"options": {"format": "markdown"}, "pages_per_minute": 60, "pages_at_once": 8},
            created_at=clock(),
        )
        session.add(run)
        session.flush()
        for page_id, content in enumerate(texts, 1):
            task = Task(run_id=run.id, page_id=page_id, finished_at=clock(), state="done")
            store_result(session, task, read(content=content, word_count=len(content.split())))
            one = session.get_one(Page, page_id)
            assert (task.state == "failed") == (one.read_state == "failed")
            assert task.error_code == one.error_code
            said.append((one.read_state or "", one.error_code))
    return said


@pytest.fixture
def six(database: Database, clock: Clock, source_id: int) -> None:
    pages = [FoundPage(f"{SITE}{name}", "file") for name in "abcdef"]
    SourceService(database, clock).replace_list(source_id, pages, 1)


def texts_of(database: Database) -> list[str]:
    with database.read() as session:
        query = select(RecordText.content).join(Record).order_by(Record.page_id)
        return list(session.scalars(query))


GOOD, SAME = ("success", None), ("failed", "same_text")


def test_an_error_page_takes_three_texts_at_most(
    database: Database, clock: Clock, six: None
) -> None:
    assert read_together(database, clock, *"abcdef") == [GOOD] * 6
    assert read_together(database, clock, *["Back  soon"] * 5, "f") == [GOOD] * 3 + [SAME] * 2 + [
        GOOD
    ]
    assert texts_of(database) == ["Back  soon"] * 3 + ["d", "e", "f"]
    # The three are asked again whatever the date of the website says.
    assert read_together(database, clock, *"abcdef") == [GOOD] * 6
    assert texts_of(database) == list("abcdef")


def test_texts_that_were_the_same_before_may_change_together(
    database: Database, clock: Clock, six: None
) -> None:
    assert read_together(database, clock, *["Old"] * 5, "f") == [GOOD] * 6
    assert read_together(database, clock, *["New"] * 5, "New") == [GOOD] * 5 + [SAME]
    # Each of these is another one, and a page that has the text already loses nothing.
    assert read_together(database, clock, "New", "New", *"abcd") == [GOOD] * 6
    assert read_together(database, clock, *["New"] * 6) == [GOOD] * 5 + [SAME]


def test_the_texts_of_before_the_upgrade_count(database: Database, clock: Clock, six: None) -> None:
    read_together(database, clock, *"abcdef")
    with database.write() as session:
        session.execute(update(Record).values(text_hash=None))
    assert read_together(database, clock, *["x"] * 6) == [GOOD] * 3 + [SAME] * 3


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
        total=3, new=1, changed=1, unchanged=1, partial=1, outdated=1, due=3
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


# Metadata


@pytest.fixture
def compute(database: Database, metadata: MetadataService, clock: Clock) -> Callable[[], None]:
    runner = MetadataRunner(database, metadata, clock)

    def work() -> None:
        while runner._compute_some():
            pass

    return work


def shown(records: RecordService, key: str, record_id: int = 1) -> FieldView:
    fields = records.get(record_id).metadata.fields
    return next(one for one in fields if one.field.key == key)


def test_the_values_of_some_records(
    database: Database, clock: Clock, records: RecordService, compute: Callable[[], None]
) -> None:
    store(database, clock, read(metadata={"title": "Page"}))
    store(database, clock, read(), 2)
    assert records.values([1, 99]) == {1: {}}
    compute()
    assert records.values([1])[1]["t"] == Value("Page", None, "page", "title")
    assert records.values([]) == {}


def test_what_was_read_before_a_selector(
    database: Database, clock: Clock, source_id: int, metadata: MetadataService
) -> None:
    """Another reading is needed for a new selector and for one that is another now."""
    sources = SourceService(database, clock)
    store(database, clock, read())
    assert sources.read_before_selectors(source_id) == 0

    def choose(css: str) -> int:
        chosen = SourceMetadata(selectors={"t": Selector(css=css)})
        sources.change_metadata(source_id, chosen, 1)
        return sources.read_before_selectors(source_id)

    assert choose("h1") == 1
    with database.write() as session:
        options = {
            "format": "markdown",
            "selectors": {"f1": Selector(css="h1").model_dump()},
            "selector_keys": {"f1": "t"},
        }
        session.execute(update(Run).values(options=options))
    assert choose("h1") == 0
    assert choose("h2") == 1


def test_a_correction_and_its_end(
    database: Database,
    clock: Clock,
    records: RecordService,
    compute: Callable[[], None],
) -> None:
    store(database, clock, read(metadata={"title": "Page"}))
    compute()
    computed = Value("Page", None, "page", "title")
    assert shown(records, "t") == FieldView(shown(records, "t").field, computed, None, None)

    records.set_manual(1, "t", " Mine ", 2)
    mine = shown(records, "t")
    assert mine.value == Value("Mine", None, "manual", None, computed=computed)
    assert mine.manual == ManualView("Mine", 2, clock())
    records.set_manual(1, "t", "Again", 1)
    assert shown(records, "t").value == Value("Again", None, "manual", None, computed=computed)

    store(database, clock, read(metadata={"title": "New"}))  # an update leaves it alone
    compute()
    now = shown(records, "t").value
    assert now == Value("Again", None, "manual", None, Value("New", None, "page", "title"))

    records.set_manual(1, "t", "", 1)  # nothing, and on purpose
    emptied = shown(records, "t")
    assert emptied.manual == ManualView(None, 1, clock())
    assert emptied.value is not None
    assert emptied.value.value is None
    for _ in range(2):
        records.clear_manual(1, "t")
        assert shown(records, "t").value == Value("New", None, "page", "title")
        assert shown(records, "t").manual is None
    assert not records.get(1).metadata.due


@pytest.mark.parametrize(
    ("key", "raw", "problem", "left"),
    [
        ("t", "x" * 10, "too_long", "x" * 10),
        ("n", "drei", "invalid", "drei"),
        ("p", "A1", "wrong_form", "A1"),
        ("l", "Tafel", "not_in_list", "Tafel"),
        ("m", ["Spiel", "Tafel"], "not_in_list", "Tafel"),
    ],
)
def test_a_wrong_input_changes_nothing(
    database: Database,
    clock: Clock,
    records: RecordService,
    compute: Callable[[], None],
    key: str,
    raw: Any,
    problem: str,
    left: str,
) -> None:
    store(database, clock, read())
    compute()
    records.set_manual(1, "p", "a", 1)
    before = records.get(1)
    with pytest.raises(MetadataValueError) as caught:
        records.set_manual(1, key, raw, 1)
    assert (caught.value.problem, caught.value.left) == (problem, left)
    assert records.get(1) == before
    with pytest.raises(FieldNotFoundError):
        records.set_manual(1, "unknown", "x", 1)
    with pytest.raises(RecordNotFoundError):
        records.set_manual(9, key, raw, 1)
    with pytest.raises(RecordNotFoundError):
        records.clear_manual(9, key)


def test_another_type_of_content_brings_other_fields(
    database: Database, clock: Clock, records: RecordService, compute: Callable[[], None]
) -> None:
    store(database, clock, read())
    compute()
    assert shown(records, "o").value == Value("x", None, "fixed", None)
    records.set_manual(1, "l", "Exercise", 1)
    assert records.get(1).metadata.due
    compute()
    view = records.get(1).metadata
    assert (view.due, "o" in [one.field.key for one in view.fields]) == (False, False)
    records.clear_manual(1, "l")
    compute()
    assert shown(records, "o").value is not None


def test_a_type_of_content_does_not_bring_a_newer_set(
    database: Database,
    clock: Clock,
    source_id: int,
    metadata: MetadataService,
    records: RecordService,
    compute: Callable[[], None],
) -> None:
    store(database, clock, read())
    compute()
    known = next(one for one in metadata.list_sets() if one.name == "S")
    fields = [one for one in FIELDS["fields"] if one["key"] != "t"]
    newer = parse_definition(FIELDS | {"fields": fields})
    metadata.save(known.id, newer, "S", "", expected_edits=known.edits)

    records.set_manual(1, "l", "Exercise", 1)
    compute()
    view = records.get(1).metadata
    assert (view.due, view.stale, view.set_version) == (False, True, 1)
    assert {one.field.key for one in view.fields} == {"t", "n", "p", "l", "m"}
    assert shown(records, "t").value == Value("Title", None, "page", "title")
    assert records.stale_count(source_id) == 1

    MetadataRunner(database, metadata, clock).recompute(source_id)
    compute()
    view = records.get(1).metadata
    assert (view.stale, view.set_version) == (False, 2)
    assert "t" not in {one.field.key for one in view.fields}
    records.clear_manual(1, "l")
    compute()
    assert not records.get(1).metadata.stale


def test_a_note_survives_a_correction(
    database: Database, clock: Clock, records: RecordService, compute: Callable[[], None]
) -> None:
    store(database, clock, read(metadata={"keywords": ["Tafel"]}))
    compute()
    assert shown(records, "m").note == "Tafel"
    records.set_manual(1, "m", "Game", 1)
    assert shown(records, "m").value == Value(
        ["s"], [{"de": "Spiel", "en": "Game"}], "manual", None
    )
    records.clear_manual(1, "m")
    assert (shown(records, "m").value, shown(records, "m").note) == (None, "Tafel")


def test_corrections_outlive_the_field(
    database: Database,
    clock: Clock,
    source_id: int,
    metadata: MetadataService,
    records: RecordService,
    compute: Callable[[], None],
) -> None:
    store(database, clock, read())
    compute()
    records.set_manual(1, "t", "mine", 1)
    runner = MetadataRunner(database, metadata, clock)

    def change(*fields: dict[str, Any]) -> MetadataView:
        known = next(one for one in metadata.list_sets() if one.name == "S")
        definition = parse_definition({"fields": list(fields)})
        metadata.save(known.id, definition, "S", "", expected_edits=known.edits)
        runner.recompute(source_id)
        compute()
        return records.get(1).metadata

    title, number = FIELDS["fields"][:2]
    removed = change(number)
    assert [one.field.key for one in removed.fields] == ["n"]
    assert removed.kept == {"t": ManualView("mine", 1, clock())}

    changed = change(title | {"type": "integer", "max_length": None}).fields[0]
    assert changed.value == Value(None, None, "manual", None)
    assert (changed.note, changed.manual) == ("mine", ManualView("mine", 1, clock()))
    assert records.records(source_id, RecordFilter(missing="t")).total == 1

    back = change(title)
    assert back.fields[0].value == Value(
        "mine", None, "manual", None, Value("Title", None, "page", "title")
    )
    assert (back.fields[0].note, back.kept) == (None, {})

    change(title | {"type": "integer", "max_length": None})
    records.clear_manual(1, "t")
    cleared = records.get(1).metadata.fields[0]
    assert (cleared.value, cleared.note, cleared.manual) == (None, None, None)


def test_who_corrected_may_go(
    database: Database, clock: Clock, records: RecordService, compute: Callable[[], None]
) -> None:
    store(database, clock, read())
    records.set_manual(1, "t", "early", 2)  # before anything was computed
    assert shown(records, "t").value == Value("early", None, "manual", None)
    compute()
    with database.write() as session:
        session.execute(delete(User).where(User.id == 2))
    manual = shown(records, "t").manual
    assert manual is not None
    assert (manual.value, manual.by) == ("early", None)
    with database.write() as session:
        session.execute(delete(Record))
        assert session.scalars(select(ManualValue)).all() == []


def test_the_filters_of_the_metadata(
    database: Database,
    clock: Clock,
    source_id: int,
    records: RecordService,
    compute: Callable[[], None],
) -> None:
    store(database, clock, read(metadata={"title": "One", "keywords": ["Übung", "Spiel"]}), 1)
    store(database, clock, read(title="Much too long", metadata={"keywords": ["Spiel"]}), 2)
    compute()
    records.set_manual(2, "n", "5", 1)
    records.set_manual(1, "l", "", 1)
    store(database, clock, read(), 3)  # not computed yet

    def found(**filter: Any) -> list[int]:
        return [one.page_id for one in records.records(source_id, RecordFilter(**filter)).items]

    assert found(missing="t") == [2, 3]
    assert found(missing="l") == [1, 3]
    assert found(missing="n") == [3]
    assert found(missing="gone") == found(missing='"') == [1, 2, 3]
    assert found(origin="manual") == [1, 2]
    assert found(origin="page") == [1, 2]
    assert found(origin="selector") == []
    assert found(field_value=("m", "ü")) == [1]
    assert found(field_value=("m", "s")) == [1, 2]
    assert found(field_value=("l", "s")) == [2]
    assert found(field_value=("t", "ne")) == found(field_value=('"', "s")) == []
    assert found(missing="t", origin="page", field_value=("m", "s")) == [2]


def test_the_filter_for_numbers_and_for_yes_and_no(
    database: Database,
    clock: Clock,
    source_id: int,
    metadata: MetadataService,
    records: RecordService,
    compute: Callable[[], None],
) -> None:
    kinds = {"b": "boolean", "n": "integer", "f": "number", "t": "text", "s": "integer"}
    fields = [
        {"key": key, "label": LABEL, "type": kind, "multiple": key == "s"}
        for key, kind in kinds.items()
    ]
    set_id = metadata.create(parse_definition({"fields": fields}), "Kinds", "", 1)
    fixed = {"b": "ja", "n": "5", "f": "1,5", "t": "5", "s": ["7", "8"]}
    settings = SourceMetadata(set_id, fixed_values=fixed)
    SourceService(database, clock).change_metadata(source_id, settings, 1)
    store(database, clock, read())
    compute()

    def total(key: str, value: str) -> int:
        return records.records(source_id, RecordFilter(field_value=(key, value))).total

    for key, value in (
        *(("b", "true"), ("b", "ja"), ("b", "1"), ("n", "5"), ("n", "5.0"), ("t", "5")),
        *(("f", "1.5"), ("f", "1,5"), ("s", "8")),
    ):
        assert total(key, value) == 1, (key, value)
    for key, value in (("b", "false"), ("n", "1"), ("n", "true"), ("f", "1"), ("t", "5.0")):
        assert total(key, value) == 0, (key, value)

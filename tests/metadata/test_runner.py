"""Computing the metadata of the records that are due, beside everything else that goes on."""

import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest
from sqlalchemy import insert, select

from conftest import Clock
from harvester.db import Database
from harvester.metadata import runner as module
from harvester.metadata.definition import parse_definition
from harvester.metadata.engine import compute
from harvester.metadata.errors import MetadataInputError
from harvester.metadata.models import RecordMetadata, mark_due
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.queue.models import Run, Task
from harvester.queue.store import QueueStore
from harvester.records.service import RecordFilter, RecordService, store_result
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata, SourceService
from harvester.workers.client import PageResult, Selector
from processes import environment, running, status_of, wait_for
from queue_tools import page_data
from sourcing import add_users, insert_records
from speed import WAIT, WHOLE, cost_of, in_turns

SITE = "https://a.example/"
LABEL = {"de": "Feld"}
TITLE = {"key": "t", "label": LABEL, "type": "text", "page_sources": ["title"]}
OTHER = {"key": "u", "label": LABEL, "type": "text", "page_sources": ["title"]}


class Setting:
    """A list whose pages have been read, with a set of its own."""

    def __init__(self, database: Database, clock: Clock) -> None:
        self.database, self.clock = database, clock
        add_users(database)
        self.metadata = MetadataService(database, clock)
        self.metadata.sync_builtin()
        self.sources = SourceService(database, clock)
        self.records = RecordService(database, self.metadata, clock)
        self.runner = MetadataRunner(database, self.metadata, clock)
        self.set_id = self.metadata.create(parse_definition({"fields": [TITLE]}), "S", "", 1)
        self.source_id = self.add_source("L", 3)
        self.use()

    def add_source(self, name: str, pages: int, **extra: str) -> int:
        source_id = self.sources.create(SourceDraft("list", name), 1)
        found = [FoundPage(f"{SITE}{n}", "file", extra=extra or None) for n in range(pages)]
        self.sources.replace_list(source_id, found, 1)
        with self.database.read() as session:
            ids = session.scalars(select(Page.id).where(Page.source_id == source_id)).all()
        for page_id in ids:
            self.read(page_id)
        return source_id

    def use(self, **settings: Any) -> None:
        settings = {"metadata_set_id": self.set_id} | settings
        self.sources.change_metadata(self.source_id, SourceMetadata(**settings), 1)

    def read(self, page_id: int = 1, title: str = "T", **changes: Any) -> None:
        """Store a result as the queue does, with the settings of the source."""
        options = changes.pop("options", {})
        known = {"title": title, "metadata": {"title": title}}
        data = page_data(**(known | changes))
        with self.database.write() as session:
            run = Run(
                **{"title": "R", "kind": "harvest", "state": "finished", "contract": False},
                **{"options": {"format": "markdown"} | options, "pages_per_minute": 1},
                **{"pages_at_once": 1, "created_at": self.clock()},
            )
            session.add(run)
            session.flush()
            task = Task(run_id=run.id, page_id=page_id, finished_at=self.clock())
            store_result(session, task, PageResult(status="success", data=data))

    def compute(self) -> None:
        while self.runner._compute_some():
            pass

    def due(self) -> set[int]:
        with self.database.read() as session:
            query = select(RecordMetadata.record_id).where(RecordMetadata.state == "due")
            return set(session.scalars(query))

    def values(self, record_id: int = 1) -> dict[str, Any]:
        fields = self.records.get(record_id).metadata.fields
        return {one.field.key: one.value.value for one in fields if one.value}

    def change_set(self, *fields: dict[str, Any]) -> None:
        edits = self.metadata.get_set(self.set_id).edits
        definition = parse_definition({"fields": list(fields)})
        self.metadata.save(self.set_id, definition, "S", "", expected_edits=edits)


@pytest.fixture
def setting(database: Database, clock: Clock) -> Setting:
    return Setting(database, clock)


def test_what_is_due_gets_its_values(setting: Setting, clock: Clock) -> None:
    view = setting.records.get(1).metadata
    assert (view.due, view.stale, view.computed_at) == (True, False, None)
    assert [(one.field.key, one.value) for one in view.fields] == [("t", None)]
    assert setting.records.counts(setting.source_id).due == 3

    setting.compute()
    view = setting.records.get(1).metadata
    assert (view.due, view.stale, view.computed_at) == (False, False, clock())
    assert (view.set_name, view.set_version) == ("S", 1)
    assert setting.values() == {"t": "T"}
    assert setting.due() == set()
    assert setting.records.counts(setting.source_id).due == 0


def test_only_what_counts_makes_a_record_due(setting: Setting) -> None:
    setting.compute()
    setting.read(warnings=("w",), mode_used="browser")
    assert setting.due() == set()
    for changes in (
        {"content": "New"},
        {"metadata": {"title": "T", "modified": "2026-01-01"}},
        {"final_url": SITE},
    ):
        setting.read(**changes)
        assert setting.due() == {1}, changes
        setting.compute()


def test_the_source_says_what_is_out_of_date(setting: Setting) -> None:
    setting.compute()
    source_id, records = setting.source_id, setting.records
    assert records.stale_count(source_id) == 0

    setting.change_set(TITLE, OTHER)
    assert records.stale_count(source_id) == 3
    setting.compute()  # which does nothing by itself
    view = records.get(1).metadata
    assert (view.stale, view.set_version, setting.values()) == (True, 1, {"t": "T"})

    assert setting.runner.recompute(source_id) == 3
    assert (records.stale_count(source_id), setting.due()) == (0, {1, 2, 3})
    setting.compute()
    assert setting.values() == {"t": "T", "u": "T"}
    assert setting.runner.recompute(source_id) == 0
    with pytest.raises(SourceNotFoundError):
        setting.runner.recompute(9)
    with pytest.raises(SourceNotFoundError):
        records.stale_count(9)


def test_which_settings_count(setting: Setting) -> None:
    css = Selector(css="h1")
    changes: list[dict[str, Any]] = [
        {"fixed_values": {"t": "x"}},
        {"import_map": {"Titel": "t"}},
        {"selectors": {"t": css}},
        {"metadata_set_id": None},
    ]
    for change in changes:
        setting.use(**change)
        setting.runner.recompute(setting.source_id)
        setting.compute()
        assert setting.records.stale_count(setting.source_id) == 0
        setting.use()
        assert setting.records.stale_count(setting.source_id) == 3, change
    setting.use(selectors={"t": css})
    setting.runner.recompute(setting.source_id)
    setting.compute()
    setting.use(selectors={"t": Selector(css="h2")})  # which only another reading applies
    assert setting.records.stale_count(setting.source_id) == 0


def test_the_order_of_the_columns_counts(setting: Setting) -> None:
    source_id = setting.source_id = setting.add_source("M", 1, A="a", B="b")
    for order in ("AB", "BA"):
        setting.use(import_map=dict.fromkeys(order, "t") | {"X": "x"})
        assert list(setting.sources.get(source_id).import_map) == [*order, "X"]
        assert setting.runner.recompute(source_id) == (0 if order == "AB" else 1)
        setting.compute()
        assert setting.values(4) == {"t": order[0].lower()}
    setting.use(import_map={"X": "x"} | dict.fromkeys("BA", "t"))  # no field gets another value
    assert setting.records.stale_count(source_id) == 0


def test_another_list_of_a_vocabulary_makes_records_stale(setting: Setting) -> None:
    metadata = setting.metadata
    vocabulary = metadata.get_vocabulary(metadata.import_vocabulary("v.csv", b"value\na\nb"))
    key = vocabulary.vocabulary.key
    setting.change_set(TITLE | {"type": "vocabulary", "vocabulary": key})
    setting.runner.recompute(setting.source_id)
    setting.compute()
    assert setting.values() == {}
    known = vocabulary.vocabulary
    entry = known.entries[0].model_copy(update={"synonyms": ("T",)})
    metadata.save_vocabulary(
        vocabulary.id, known.name, [entry], closed=True, expected_edits=vocabulary.edits
    )
    assert setting.runner.recompute(setting.source_id) == 3
    setting.compute()
    assert setting.values() == {"t": "a"}


# Beside other changes


def after_computing(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Call ``action`` once, when a record is computed but not stored."""
    left = [action]

    def and_then(*given: Any, **more: Any) -> Any:
        result = compute(*given, **more)
        while left:
            left.pop()()
        return result

    monkeypatch.setattr(module, "compute", and_then)


def test_a_set_that_changes_meanwhile_is_not_mixed(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_computing(monkeypatch, lambda: setting.change_set(OTHER))
    assert setting.runner._compute_some()
    assert setting.due() == {1, 2, 3}
    setting.compute()
    for record_id in (1, 2, 3):
        assert setting.values(record_id) == {"u": "T"}
        assert setting.records.get(record_id).metadata.set_version == 2


def test_records_say_with_which_version_they_were_made(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_PORTION", 1)
    setting.runner._compute_some()
    setting.change_set(OTHER)
    setting.compute()
    made = [
        (setting.records.get(one).metadata.set_version, setting.values(one)) for one in (1, 2, 3)
    ]
    assert made == [(1, {"t": "T"}), (2, {"u": "T"}), (2, {"u": "T"})]
    assert setting.records.stale_count(setting.source_id) == 1


def test_a_record_that_changes_meanwhile_stays_due(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_computing(monkeypatch, lambda: setting.read(2, "New"))
    setting.runner._compute_some()
    assert setting.due() == {2}
    setting.compute()
    assert setting.values(2) == {"t": "New"}


def test_a_correction_meanwhile_is_not_lost(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_computing(monkeypatch, lambda: setting.records.set_manual(1, "t", "Mine", 2))
    setting.runner._compute_some()
    setting.compute()
    assert setting.values() == {"t": "Mine"}


def test_a_source_that_is_removed_meanwhile(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_computing(monkeypatch, lambda: setting.sources.remove(setting.source_id, 1))
    setting.compute()
    assert setting.due() == set()


def test_the_sources_take_turns(setting: Setting, monkeypatch: pytest.MonkeyPatch) -> None:
    other = setting.add_source("M", 2)
    monkeypatch.setattr(module, "_PORTION", 1)
    order: list[int] = []
    while due := setting.due():
        setting.runner._compute_some()
        order += due - setting.due()
    assert order == [1, 4, 2, 5, 3]
    assert setting.records.records(other, RecordFilter()).total == 2


def test_a_source_that_fails_does_not_hold_up_the_others(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting.add_source("M", 2)
    recipe = MetadataService.recipe

    def broken(self: MetadataService, session: Any, source: Any) -> Any:
        if source.id == setting.source_id:
            raise ValueError
        return recipe(self, session, source)

    with monkeypatch.context() as patch:
        patch.setattr(MetadataService, "recipe", broken)
        setting.compute()
        assert setting.due() == {1, 2, 3}
        assert not setting.runner._compute_some()  # it does not try again at once
    monkeypatch.setattr(module, "TRY_AGAIN", 0)
    setting.runner._aside.clear()
    setting.compute()
    assert setting.due() == set()


def test_an_error_does_not_hold_up_the_others(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting.compute()
    setting.read(1, "bad")
    setting.read(2, "good")

    def breaking(definition: Any, extension: Any, facts: Any, *rest: Any, **more: Any) -> Any:
        if facts.page_data["title"] == "bad":
            raise RuntimeError
        return compute(definition, extension, facts, *rest, **more)

    with monkeypatch.context() as patch:
        patch.setattr(module, "compute", breaking)
        setting.compute()
    assert setting.due() == set()
    assert (setting.values(1), setting.values(2)) == ({"t": "T"}, {"t": "good"})
    assert setting.records.get(1).metadata.stale
    assert setting.runner.recompute(setting.source_id) == 1
    setting.compute()
    assert setting.values(1) == {"t": "bad"}


@pytest.fixture
def started(setting: Setting) -> Iterator[Callable[[], MetadataRunner]]:
    made = []

    def start() -> MetadataRunner:
        made.append(MetadataRunner(setting.database, setting.metadata, setting.clock))
        made[-1].start()
        return made[-1]

    yield start
    for one in made:
        one.stop()


def until(condition: Callable[[], object], seconds: float = WAIT) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_the_thread_finds_the_work(
    setting: Setting, started: Callable[[], MetadataRunner], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = started()
    until(lambda: not setting.due())
    setting.read(1, "New")  # nobody wakes it for a result
    until(lambda: setting.values() == {"t": "New"}, module.LOOK_EVERY + 5)
    monkeypatch.setattr(module, "LOOK_EVERY", 60)
    setting.change_set(OTHER)
    time.sleep(module.LOOK_EVERY / 60 + 0.2)
    runner.recompute(setting.source_id)
    until(lambda: setting.values() == {"u": "New"})


def test_what_a_stop_or_a_crash_leaves_goes_on(
    setting: Setting, started: Callable[[], MetadataRunner], monkeypatch: pytest.MonkeyPatch
) -> None:
    """All that counts is in the database."""
    runner = started()
    until(lambda: not setting.due())
    runner.stop()
    assert not runner._thread.is_alive()
    setting.change_set(OTHER)
    monkeypatch.setattr(module, "_PORTION", 1)
    broken_off = MetadataRunner(setting.database, setting.metadata, setting.clock)
    broken_off.recompute(setting.source_id)
    broken_off._compute_some()
    assert setting.due() == {2, 3}
    started()
    until(lambda: not setting.due())
    assert setting.values(3) == {"u": "T"}


def test_nothing_is_computed_while_the_disk_is_full(
    setting: Setting, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(module, "TRY_AGAIN", 0.01)
    looks = iter([False] * 5)
    due = []

    def has_room() -> bool:
        due.append(len(setting.due()))
        return next(looks, True)

    runner = MetadataRunner(setting.database, setting.metadata, setting.clock, has_room=has_room)
    runner.start()
    try:
        until(lambda: not setting.due())
    finally:
        runner.stop()
    assert due[:6] == [3] * 6
    assert capsys.readouterr().out.count("metadata_disk_full") == 1


def test_a_trouble_with_the_database_passes(
    setting: Setting, started: Callable[[], MetadataRunner], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "TRY_AGAIN", 0.01)
    failures = iter([OSError("disk"), OSError("disk")])
    jobs = module._jobs

    def failing(*given: Any) -> Any:
        for error in failures:
            raise error
        return jobs(*given)

    monkeypatch.setattr(module, "_jobs", failing)
    started()
    until(lambda: not setting.due())


# Where the values come from


def test_columns_and_selectors(setting: Setting) -> None:
    fields = [
        {"key": f"x:{name}", "label": LABEL, "type": "text", "multiple": name == "c"}
        for name in "abc"
    ]
    setting.change_set(*fields)
    paper = setting.sources.create(SourceDraft("list", "Paper"), 1)
    pages = [FoundPage(SITE, "file", extra={"Fach": "Mathe", "Alt": "1"})]
    setting.sources.replace_list(paper, pages, 1)
    setting.source_id = paper
    selectors = {"x:b": Selector(css="h1"), "x:c": Selector(css="a", attr="href", all=True)}
    setting.use(import_map={"Fach": "x:a"}, selectors=selectors)
    run_id = setting.sources.start_run(paper, 1, only_unread=False)
    with setting.database.read() as session:
        options = session.get_one(Run, run_id).options
        page_id = session.scalars(select(Page.id).where(Page.source_id == paper)).one()
    assert options["selectors"]["f2"] == {"css": "a", "attr": "href", "all": True}
    assert options["selector_keys"] == {"f1": "x:b", "f2": "x:c"}

    found = {"values": {"f1": "Title", "f2": ["1", "2"]}}
    setting.read(page_id, options=options, structured=found)
    setting.compute()
    assert setting.values(4) == {"x:a": "Mathe", "x:b": "Title", "x:c": ["1", "2"]}
    setting.read(page_id, options=options, structured=found)
    assert setting.due() == set()
    setting.read(page_id, options=options)  # the page has lost them
    setting.compute()
    assert setting.values(4) == {"x:a": "Mathe"}

    QueueStore(setting.database, setting.clock).cancel(run_id)
    pages = [FoundPage(SITE, "file", extra={"Fach": "Physik"})]
    setting.sources.replace_list(paper, pages, 1)
    assert setting.due() == {4}
    setting.compute()
    assert setting.values(4) == {"x:a": "Physik"}
    setting.sources.replace_list(paper, pages, 1)
    assert setting.due() == set()


def test_what_a_removed_selector_has_found_goes(setting: Setting) -> None:
    setting.change_set({"key": "s", "label": LABEL, "type": "text"})
    setting.use(selectors={"s": Selector(css="h1")})
    options = {"selector_keys": {"f1": "s"}}
    setting.read(1, options=options, structured={"values": {"f1": "X"}})
    setting.compute()
    assert setting.values() == {"s": "X"}
    setting.use()
    setting.runner.recompute(setting.source_id)
    setting.compute()
    assert setting.values() == {}


def test_more_selectors_than_a_worker_takes(setting: Setting) -> None:
    selectors = {f"a{n}": Selector(css="h1") for n in range(51)}
    with pytest.raises(MetadataInputError, match="too_many_selectors"):
        setting.use(selectors=selectors)
    del selectors["a0"]
    setting.use(selectors=selectors)


def test_a_title_that_only_the_worker_knows(setting: Setting) -> None:
    """Such as that of a PDF."""
    setting.read(1, "Found", metadata={"title": None})
    setting.compute()
    assert setting.values() == {"t": "Found"}


# Done when

PAGE: dict[str, Any] = {
    "title": "Brüche addieren",
    "description": "So addierst du Brüche.",
    "keywords": ["Mathe", "Brüche"],
    "authors": ["Anna Muster"],
    "site_name": "Mathe-Schule",
    "language": "de",
    "published": "2026-01-02T10:00:00+01:00",
    "modified": "2026-02-03",
    "license": {
        **{"id": "CC-BY-SA-4.0", "url": "https://creativecommons.org/licenses/by-sa/4.0/deed.de"},
        **{"label": "CC BY-SA 4.0", "source": "rel-license", "confidence": "high"},
    },
    "lrmi": {
        "educationalLevel": "Grundschule",
        "learningResourceType": ["Arbeitsblatt"],
        "audience": {"@type": "EducationalAudience", "educationalRole": "student"},
    },
    "images": [{"url": "https://a.example/og.png", "alt": ""}],
}


def test_a_page_fills_wlo_basis_without_an_llm(setting: Setting) -> None:
    template = next(one for one in setting.metadata.list_sets() if one.builtin_key == "wlo_base")
    setting.use(metadata_set_id=template.id)
    setting.read(1, metadata=PAGE)
    setting.compute()

    fields = setting.records.get(1).metadata.fields
    found = {one.field.key: one.value for one in fields if one.value}
    vocabs = "http://w3id.org/openeduhub/vocabs/"
    assert {key: (one.value, one.detail) for key, one in found.items()} == {
        "cclom:title": ("Brüche addieren", "title"),
        "cclom:general_description": ("So addierst du Brüche.", "description"),
        "cclom:general_keyword": (["Mathe", "Brüche"], "keywords"),
        "ccm:educationalcontext": (
            [f"{vocabs}educationalContext/grundschule"],
            "educationalLevel",
        ),
        "ccm:oeh_lrt": (found["ccm:oeh_lrt"].value, "learningResourceType"),
        "ccm:educationalintendedenduserrole": (
            [f"{vocabs}intendedEndUserRole/learner"],
            "audience",
        ),
        "cclom:general_language": ("de", "language"),
        "cm:author": (["Anna Muster"], "authors"),
        "ccm:oeh_publisher_combined": ("Mathe-Schule", "site_name"),
        "ccm:commonlicense_key": ("CC_BY_SA", "rel-license"),
        "ccm:commonlicense_cc_version": ("4.0", "rel-license"),
        "preview:url": ("https://a.example/og.png", "images"),
        "hv:preview_origin": ("page", "images"),
        "ccm:wwwurl": (f"{SITE}0", "url"),
        "schema:datePublished": ("2026-01-02", "published"),
        "schema:dateModified": ("2026-02-03", "modified"),
    }
    assert {one.origin for one in found.values()} == {"page"}
    assert found["ccm:oeh_lrt"].shown("de") == ["Arbeitsblatt"]


def test_a_corrected_licence_is_whole(setting: Setting) -> None:
    """No part of the licence of the page stays beside it, and it comes back as a whole."""
    template = next(one for one in setting.metadata.list_sets() if one.builtin_key == "wlo_base")
    setting.use(metadata_set_id=template.id)
    setting.read(1, metadata=PAGE)
    setting.compute()
    records, names = setting.records, ("commonlicense_key", "commonlicense_cc_version")
    key, version = (f"ccm:{name}" for name in names)

    def now() -> tuple[Any, Any]:
        """Before the thread computes again, and after it."""
        first = setting.values()
        with setting.database.write() as session:
            mark_due(session, select(RecordMetadata.record_id))
        setting.compute()
        assert setting.values() == first
        return first.get(key), first.get(version)

    records.set_manual(1, key, "CC BY-NC", 1)
    assert now() == ("CC_BY_NC", None)
    records.clear_manual(1, version)  # which nobody has set
    assert now() == ("CC_BY_NC", None)
    records.set_manual(1, version, "3.0", 1)
    assert now() == ("CC_BY_NC", "3.0")
    records.set_manual(1, key, "CC BY", 1)  # the version was that of the other one
    assert now() == ("CC_BY", None)
    records.set_manual(1, key, "https://creativecommons.org/licenses/by-nd/2.0/", 1)
    assert now() == ("CC_BY_ND", "2.0")
    records.clear_manual(1, key)
    assert now() == ("CC_BY_SA", "4.0")
    records.set_manual(1, key, "", 1)
    assert now() == (None, None)
    records.clear_manual(1, key)
    records.set_manual(1, version, "3.0", 1)
    assert now() == ("CC_BY_SA", "3.0")
    records.clear_manual(1, version)
    records.set_manual(1, "ccm:custom_license", "Vertrag", 1)
    assert now() == (None, None)
    records.clear_manual(1, "ccm:custom_license")
    assert now() == ("CC_BY_SA", "4.0")

    records.set_manual(1, "preview:url", "https://b.example/x.png", 1)
    now()
    assert setting.values()["hv:preview_origin"] is None
    records.clear_manual(1, "preview:url")
    assert setting.values()["hv:preview_origin"] == "page"


# Size


def fill(setting: Setting, count: int) -> int:
    """A source with so many records of WLO Basis, which are due."""
    source_id = setting.source_id = setting.sources.create(SourceDraft("list", "Large"), 1)
    template = next(one for one in setting.metadata.list_sets() if one.builtin_key == "wlo_base")
    setting.use(metadata_set_id=template.id, fixed_values={"ccm:taxonid": ["Mathematik"]})
    now, first = setting.clock(), 1000
    for start in range(first, first + count, 5000):
        numbers = range(start, min(start + 5000, first + count))
        pages = [
            {
                **{"id": n, "source_id": source_id, "url": f"{SITE}{n}", "url_key": f"a/{n}"},
                **{"node": "a.example/", "origin": "file", "decision": "selected"},
                **{"first_seen_at": now, "last_seen_at": now, "extra": None},
            }
            for n in numbers
        ]
        records = [
            {
                **{"page_id": n, "source_id": source_id, "status": "new", "state": "success"},
                **{"title": "T", "word_count": 1, "format": "markdown", "content_hash": "-"},
                **{"content": "Text", "warnings": [], "page_data": PAGE | {"title": f"T {n}"}},
                **{"first_read_at": now, "last_changed_at": now, "last_checked_at": now},
            }
            for n in numbers
        ]
        with setting.database.write() as session:
            session.connection().execute(insert(Page), pages)
            insert_records(session, records)
    return source_id


@pytest.mark.xdist_group("measured")
def test_50000_records_while_a_run_writes(setting: Setting, tmp_path: Path) -> None:
    """By the real process, which goes on answering. Then the filters."""
    count = 50_000
    source_id = fill(setting, count)
    over = Event()
    waits: list[float] = []

    def write() -> None:
        while not over.wait(0.1):
            began = time.monotonic()
            setting.read(1, f"T {began}")
            waits.append(time.monotonic() - began)

    env = environment(DATA_DIR=str(tmp_path))
    writer = Thread(target=write)
    answers: list[float] = []
    with (tmp_path / "log").open("w") as log, running(env, log):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        began = time.monotonic()
        writer.start()
        try:
            while setting.records.counts(source_id).due:
                asked = time.monotonic()
                assert status_of(env["INTERNAL_PORT"], "/ready") == 200
                answers.append(time.monotonic() - asked)
                assert asked - began < WHOLE
                time.sleep(0.2)
        finally:
            over.set()
            writer.join()
        took = time.monotonic() - began
    print(f"{took:.1f} s; /ready {max(answers):.2f} s, a result {max(waits):.2f} s at most")
    assert in_turns(waits, took)
    assert setting.records.stale_count(source_id) == 0

    subject = "http://w3id.org/openeduhub/vocabs/discipline/380"
    filters: list[tuple[dict[str, Any], int]] = [
        ({"missing": "hv:short_title"}, count),
        ({"missing": "cclom:title"}, 0),
        ({"origin": "page"}, count),
        ({"origin": "manual"}, 0),
        ({"field_value": ("ccm:taxonid", subject)}, count),
        ({"field_value": ("cclom:title", "T 1000")}, 1),
    ]
    for wanted, expected in filters:
        one = RecordFilter(**wanted)
        assert setting.records.records(source_id, one).total == expected
        cost = cost_of(partial(setting.records.records, source_id, one), 2)
        print(f"{wanted}: {cost:.2f} s")
        assert cost < 2, wanted

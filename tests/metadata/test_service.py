"""Sets and vocabularies in the database and as files."""

import functools
import json
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import func, select, update

from conftest import Clock, in_parallel
from harvester.db import Database
from harvester.metadata import service as module
from harvester.metadata.definition import Label, SetDefinition, parse_definition
from harvester.metadata.errors import (
    BuiltinError,
    DefinitionError,
    InUseError,
    MetadataFileError,
    MetadataInputError,
    SetChangedError,
    SetNotFoundError,
    VocabularyChangedError,
    VocabularyNotFoundError,
)
from harvester.metadata.models import (
    MetadataSet,
    MetadataSetVersion,
    RecordMetadata,
    VocabularyRow,
)
from harvester.metadata.service import (
    MAX_FILE,
    TEMPLATES,
    MetadataService,
    has_only_bars,
    has_uri_lines,
    offered,
    read_entries,
)
from harvester.metadata.vocabulary import Entry
from harvester.records.models import Record
from harvester.sources.errors import AdminNeededError
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceDraft, SourceMetadata, SourceService
from harvester.workers.client import Selector
from sourcing import add_users

ANNA, BEN = 1, 2
LABEL = {"de": "Feld"}
TEXT = {"key": "a", "label": LABEL, "type": "text"}
CHOICE = {"key": "c", "label": LABEL, "type": "vocabulary", "vocabulary": "farben"}
COLOURS = [
    Entry(value="r", label=Label(de="Rot", en="Red"), synonyms=("Rouge",)),
    Entry(value="b", label=Label(de="Blau")),
]


@pytest.fixture
def metadata(database: Database, clock: Clock) -> MetadataService:
    add_users(database)
    return MetadataService(database, clock)


@pytest.fixture
def colours(metadata: MetadataService) -> int:
    return metadata.create_vocabulary(Label(de="Farben"), COLOURS)


def fields(*values: dict[str, Any], **more: Any) -> SetDefinition:
    return parse_definition({"fields": list(values)} | more)


def count(database: Database, table: type) -> int:
    with database.read() as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


def codes(call: Callable[[], object]) -> set[tuple[str, str]]:
    with pytest.raises(DefinitionError) as caught:
        call()
    return {(one.path, one.code) for one in caught.value.problems}


def problem(call: Callable[[], object]) -> str:
    with pytest.raises(MetadataInputError) as caught:
        call()
    return caught.value.problem


def file_code(call: Callable[[], object]) -> str:
    with pytest.raises(MetadataFileError) as caught:
        call()
    return caught.value.code


# Sets


def test_a_set_is_kept_as_it_was_made(metadata: MetadataService, clock: Clock) -> None:
    definition = fields(TEXT)
    set_id = metadata.create(definition, " Mein Set ", " Für mich ", ANNA)
    view = metadata.get_set(set_id)
    assert (view.name, view.description, view.version) == ("Mein Set", "Für mich", 1)
    assert (view.definition, view.created_by, view.created_at) == (definition, ANNA, clock())
    assert view.builtin_key is None
    assert list(view.used_by) == []


def test_another_definition_is_another_version(
    metadata: MetadataService, database: Database
) -> None:
    first, second = fields(TEXT), fields(TEXT, TEXT | {"key": "b"})
    set_id = metadata.create(first, "S", "", ANNA)
    assert metadata.save(set_id, second, "S", "", expected_edits=1) == 2
    assert metadata.save(set_id, second, "T", "neu", expected_edits=2) == 2
    assert (metadata.get_set(set_id).name, metadata.get_set(set_id).version) == ("T", 2)
    with database.read() as session:
        query = select(MetadataSetVersion).order_by(MetadataSetVersion.version)
        kept = {one.version: one.definition for one in session.scalars(query)}
    assert kept == {1: first.dump(), 2: second.dump()}


def test_nobody_overwrites_the_work_of_another(metadata: MetadataService) -> None:
    set_id = metadata.create(fields(TEXT), "S", "", ANNA)
    metadata.save(set_id, fields(), "S", "", expected_edits=1)
    with pytest.raises(SetChangedError):
        metadata.save(set_id, fields(TEXT), "S", "", expected_edits=1)
    assert metadata.get_set(set_id).definition == fields()


def test_a_rename_by_another_is_noticed(metadata: MetadataService) -> None:
    set_id = metadata.create(fields(TEXT), "S", "", ANNA)
    mine = metadata.get_set(set_id)
    metadata.save(set_id, mine.definition, "Neu", "Neuer Text", expected_edits=mine.edits)
    with pytest.raises(SetChangedError):
        metadata.save(set_id, fields(), "S", "", expected_edits=mine.edits)
    view = metadata.get_set(set_id)
    assert (view.name, view.description, view.version) == ("Neu", "Neuer Text", mine.version)
    assert view.edits == mine.edits + 1


def test_a_set_names_only_vocabularies_that_exist(
    metadata: MetadataService, database: Database
) -> None:
    broken = fields(TEXT, CHOICE)
    unknown = {("fields.1.vocabulary", "unknown")}
    assert codes(lambda: metadata.create(broken, "S", "", ANNA)) == unknown
    assert count(database, MetadataSet) == 0
    set_id = metadata.create(fields(TEXT), "S", "", ANNA)
    assert codes(lambda: metadata.save(set_id, broken, "S", "", expected_edits=1)) == unknown


def with_type(*values: str, **more: Any) -> SetDefinition:
    """A set with an extension for each of these colours."""
    extensions = [{"key": f"e{one}", "label": LABEL, "type_value": one} for one in values]
    return fields(CHOICE | more, type_field="c", extensions=extensions)


def test_a_type_value_is_in_the_vocabulary(metadata: MetadataService, colours: int) -> None:
    metadata.create(with_type("r"), "S", "", ANNA)
    assert codes(lambda: metadata.create(with_type("g"), "T", "", ANNA)) == {
        ("extensions.0.type_value", "unknown")
    }


def test_a_value_with_an_extension_stays_in_its_vocabulary(
    metadata: MetadataService, colours: int
) -> None:
    metadata.create(with_type("r"), "S", "", ANNA)
    metadata.create(fields(CHOICE), "T", "", ANNA)

    def save(*entries: Entry) -> None:
        edits = metadata.get_vocabulary(colours).edits
        metadata.save_vocabulary(
            colours, Label(de="Farben"), entries, closed=True, expected_edits=edits
        )

    red = COLOURS[0].model_copy(update={"label": Label(de="Purpur")})
    save(red)
    with pytest.raises(InUseError) as caught:
        save(COLOURS[1])
    assert caught.value.names == ["S"]
    assert list(metadata.get_vocabulary(colours).vocabulary.entries) == [red]


def test_a_type_that_the_package_has_left_out(
    metadata: MetadataService, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata.sync_builtin()
    full = next(one for one in metadata.list_sets() if one.builtin_key == "wlo_full")
    copy = metadata.get_set(metadata.copy(full.id, "Meins", ANNA))
    sets, vocabularies = module._package()
    types = vocabularies["wlo:oeh_extendedtype"]
    fewer = types.model_copy(update={"entries": types.entries[1:]})
    package = (
        {key: sets[key] for key in ("page_data", "wlo_base")},
        vocabularies | {types.key: fewer},
    )
    monkeypatch.setattr(module, "_package", lambda: package)
    metadata.sync_builtin()

    metadata.save(copy.id, copy.definition, "Anders", "", expected_edits=copy.edits)
    assert metadata.get_set(copy.id).name == "Anders"
    first, second, *others = copy.definition.extensions
    wrong = second.model_copy(update={"type_value": "x"})
    broken = copy.definition.model_copy(update={"extensions": (first, wrong, *others)})
    edits = metadata.get_set(copy.id).edits
    assert codes(lambda: metadata.save(copy.id, broken, "Anders", "", expected_edits=edits)) == {
        ("extensions.1.type_value", "unknown")
    }

    copied = metadata.get_set(metadata.import_file(metadata.export_file(copy.id), ANNA))
    assert copied.definition == copy.definition


def test_old_versions_go(
    metadata: MetadataService, database: Database, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """But not one that a record names."""
    monkeypatch.setattr(module, "_KEPT_VERSIONS", 3)
    set_id, other = (metadata.create(fields(), name, "", ANNA) for name in "ST")
    source_id = SourceService(database, clock).create(SourceDraft("list", "L"), ANNA)
    with database.write() as session:
        page = Page(
            **{"source_id": source_id, "url": "u", "url_key": "u", "node": "n", "origin": "file"},
            **{"decision": "open", "first_seen_at": clock(), "last_seen_at": clock()},
        )
        session.add(page)
        session.flush()
        record = Record(
            **{"page_id": page.id, "source_id": source_id, "status": "new", "state": "success"},
            **{"word_count": 1, "format": "markdown", "content_hash": "-", "page_data": {}},
            **{"warnings": [], "first_read_at": clock(), "last_changed_at": clock()},
            **{"last_checked_at": clock()},
        )
        session.add(record)
        session.flush()
        known = {"set_id": set_id, "set_version": 2, "values": {}, "notes": {}}
        session.add(RecordMetadata(record_id=record.id, state="done", **known))

    for number in range(1, 7):
        definition = fields(TEXT | {"max_length": number})
        metadata.save(set_id, definition, "S", "", expected_edits=number)
    with database.read() as session:
        rows = session.execute(select(MetadataSetVersion.set_id, MetadataSetVersion.version))
        assert sorted(map(tuple, rows)) == [
            *((set_id, version) for version in (2, 5, 6, 7)),
            (other, 1),
        ]


def test_versions_share_their_lists(
    metadata: MetadataService, database: Database, colours: int
) -> None:
    set_id = metadata.create(fields(CHOICE), "S", "", ANNA)
    metadata.save(set_id, fields(CHOICE, TEXT), "S", "", expected_edits=1)
    with database.read() as session:
        first, second = (metadata.tools(session, set_id, version) for version in (1, 2))
    assert first is not second
    assert first.matchers["farben"] is second.matchers["farben"]


def test_which_sources_use_a_field(
    metadata: MetadataService, database: Database, clock: Clock
) -> None:
    extension = {"key": "e", "label": LABEL, "by_llm": False}
    set_id = metadata.create(fields(TEXT, extensions=[extension]), "S", "", ANNA)
    sources = SourceService(database, clock)
    settings = {
        "fixed": SourceMetadata(set_id, fixed_values={"a": "x"}),
        "column": SourceMetadata(set_id, import_map={"Spalte": "a"}),
        "place": SourceMetadata(set_id, selectors={"a": Selector(css="h1")}),
        "extension": SourceMetadata(set_id, "e", fixed_values={"b": "x"}),
        "other": SourceMetadata(None, fixed_values={"a": "x"}),
    }
    for name, one in settings.items():
        sources.change_metadata(sources.create(SourceDraft("list", name), ANNA), one, ANNA)
    assert metadata.sources_using(set_id, ["a"]) == ["column", "fixed", "place"]
    assert metadata.sources_using(set_id, ["b"]) == ["extension"]
    assert metadata.sources_using(set_id, [], "e") == ["extension"]


def test_a_definition_is_checked_when_it_is_saved(metadata: MetadataService) -> None:
    broken = SetDefinition().model_copy(update={"type_field": "x"})
    assert codes(lambda: metadata.create(broken, "S", "", ANNA)) == {("type_field", "unknown")}


@pytest.mark.parametrize(
    ("name", "description", "code"),
    [
        (" ", "", "name_missing"),
        ("x" * 201, "", "name_invalid"),
        ("a\nb", "", "name_invalid"),
        ("S", "", "name_taken"),
        ("T", "x" * 2001, "description_too_long"),
    ],
)
def test_names_are_checked(
    metadata: MetadataService, name: str, description: str, code: str
) -> None:
    metadata.create(fields(), "S", "", ANNA)
    assert problem(lambda: metadata.create(fields(), name, description, ANNA)) == code


def test_a_copy_belongs_to_the_one_who_made_it(metadata: MetadataService) -> None:
    metadata.sync_builtin()
    template = metadata.list_sets()[2]
    copy = metadata.get_set(metadata.copy(template.id, "Meins", ANNA))
    assert copy.definition == template.definition
    assert (copy.builtin_key, copy.version, copy.created_by) == (None, 1, ANNA)
    assert problem(lambda: metadata.copy(template.id, "Meins", ANNA)) == "name_taken"


def test_a_used_set_stays(metadata: MetadataService, database: Database, clock: Clock) -> None:
    set_id = metadata.create(fields(TEXT), "S", "", ANNA)
    sources = SourceService(database, clock)
    draft = SourceDraft("website", name="Quelle", start_url="https://a.example")
    source_id = sources.create(draft, ANNA)
    with database.write() as session:
        session.execute(update(Source).values(metadata_set_id=set_id))
    with pytest.raises(InUseError) as caught:
        metadata.remove(set_id, ANNA)
    assert caught.value.names == ["Quelle"] == list(metadata.get_set(set_id).used_by)
    with database.write() as session:
        session.execute(update(Source).values(metadata_set_id=None))
    metadata.remove(set_id, ANNA)
    assert count(database, MetadataSet) == count(database, MetadataSetVersion) == 0
    assert sources.get(source_id).metadata_set_id is None


def test_a_set_is_chosen_and_removed_at_the_same_moment(
    metadata: MetadataService, database: Database, clock: Clock
) -> None:
    """One of the two is refused, and no source is left with a set that is gone."""
    sources = SourceService(database, clock)
    draft = SourceDraft("website", name="Quelle", start_url="https://a.example")
    source_id = sources.create(draft, ANNA)
    for number in range(20):
        set_id = metadata.create(fields(TEXT), f"S{number}", "", ANNA)
        choice = SourceMetadata(metadata_set_id=set_id)
        chosen, removed = in_parallel(
            [
                functools.partial(sources.change_metadata, source_id, choice, ANNA),
                functools.partial(metadata.remove, set_id, ANNA),
            ]
        )
        left = sources.get(source_id).metadata_set_id
        if removed is None:
            assert isinstance(chosen, SetNotFoundError)
            assert left != set_id
        else:
            assert (type(removed), chosen, left) == (InUseError, None, set_id)


def test_what_is_not_there_is_said(metadata: MetadataService) -> None:
    of_sets: list[Callable[[], object]] = [
        lambda: metadata.get_set(9),
        lambda: metadata.save(9, fields(), "S", "", expected_edits=1),
        lambda: metadata.copy(9, "S", ANNA),
        lambda: metadata.remove(9, ANNA),
        lambda: metadata.export_file(9),
    ]
    for call in of_sets:
        with pytest.raises(SetNotFoundError):
            call()
    of_vocabularies: list[Callable[[], object]] = [
        lambda: metadata.get_vocabulary(9),
        lambda: metadata.remove_vocabulary(9),
        lambda: metadata.copy_vocabulary(9, Label(de="V")),
        lambda: metadata.export_vocabulary(9),
    ]
    for call in of_vocabularies:
        with pytest.raises(VocabularyNotFoundError):
            call()


# Set files


def test_an_exported_set_comes_back_equal(metadata: MetadataService, database: Database) -> None:
    metadata.sync_builtin()
    template = next(one for one in metadata.list_sets() if one.builtin_key == "wlo_full")
    before = count(database, VocabularyRow)
    copy = metadata.get_set(metadata.import_file(metadata.export_file(template.id), ANNA))
    assert copy.definition == template.definition
    assert copy.name == "WLO Basis mit Erweiterungen (2)"
    assert copy.builtin_key is None
    assert count(database, VocabularyRow) == before  # they are here already


def test_a_set_brings_its_vocabularies_along(
    metadata: MetadataService, colours: int, database: Database
) -> None:
    set_id = metadata.create(fields(CHOICE), "S", "D", ANNA)
    content = metadata.export_file(set_id)
    metadata.remove(set_id, ANNA)
    metadata.remove_vocabulary(colours)
    copy = metadata.get_set(metadata.import_file(content, ANNA))
    assert (copy.name, copy.description, copy.definition) == ("S", "D", fields(CHOICE))
    assert list(metadata.vocabularies_for(copy.definition)["farben"].entries) == COLOURS


def test_another_list_under_the_same_key_gets_its_own(
    metadata: MetadataService, colours: int
) -> None:
    content = metadata.export_file(metadata.create(fields(CHOICE), "S", "", ANNA))
    view = metadata.get_vocabulary(colours)
    metadata.save_vocabulary(
        colours, Label(de="F"), COLOURS[:1], closed=True, expected_edits=view.edits
    )
    first, second = (metadata.get_set(metadata.import_file(content, ANNA)) for _ in range(2))
    assert first.definition.fields[0].vocabulary == "farben-2"
    assert second.definition == first.definition  # and not a third one
    assert len(metadata.vocabularies_for(first.definition)["farben-2"].entries) == 2


@pytest.mark.parametrize(
    ("key", "new"),
    [
        *(("wlo:taxonid", "taxonid"), ("wlo:", "x"), ("wlo:_a", "a"), ("a:b", "a:b")),
        *(("wlo:wlo:new", "new"), ("wlo:-wlo:_new", "new")),
    ],
)
def test_a_foreign_list_never_looks_like_one_of_the_package(
    metadata: MetadataService, key: str, new: str
) -> None:
    metadata.sync_builtin()
    data = set_file(fields=[CHOICE | {"vocabulary": key}], vocabularies=[a_list(key=key)])
    definition = metadata.get_set(metadata.import_file(data, ANNA)).definition
    assert definition.fields[0].vocabulary == new
    assert new in {one.vocabulary.key for one in metadata.list_vocabularies()}


def test_a_set_may_use_the_vocabularies_that_are_here(
    metadata: MetadataService, colours: int
) -> None:
    metadata.import_file(set_file(fields=[CHOICE]), ANNA)
    assert list(metadata.get_vocabulary(colours).used_by) == ["S"]


def set_file(*, fields: object = (), **values: Any) -> bytes:
    head = {"format": "harvester-metadata-set", "version": 1, "name": "S"}
    return json.dumps(head | {"definition": {"fields": fields}} | values).encode()


def entries(number: int) -> list[dict[str, Any]]:
    return [{"value": str(one), "label": {"de": "x"}} for one in range(number)]


def a_list(number: int = 1, **values: Any) -> dict[str, Any]:
    return {"key": "farben", "name": {"de": "F"}, "entries": entries(number)} | values


@pytest.mark.parametrize(
    ("content", "problems"),
    [
        (set_file(fields=[TEXT | {"type": "x"}]), {("definition.fields.0.type", "invalid")}),
        (set_file(fields=[TEXT, TEXT]), {("definition.fields.1.key", "twice")}),
        (set_file(fields=[CHOICE]), {("definition.fields.0.vocabulary", "unknown")}),
        (
            set_file(fields=[CHOICE], vocabularies=[a_list(100_000)]),
            {("vocabularies.0.entries", "too_many")},
        ),
        (
            set_file(fields=[CHOICE], vocabularies=[a_list(), a_list()]),
            {("vocabularies.1.key", "twice")},
        ),
        (
            set_file(vocabularies=[a_list(entries=[*entries(1), *entries(1)])]),
            {("vocabularies.0.entries.1.value", "twice")},
        ),
        (
            set_file(
                fields=[CHOICE, CHOICE | {"key": "d", "vocabulary": "z"}], vocabularies=[a_list()]
            ),
            {("definition.fields.1.vocabulary", "unknown")},
        ),
        (set_file(version=2), {("version", "invalid")}),
        (set_file(script="x"), {("script", "unknown")}),
        (set_file(name=""), {("name", "invalid")}),
        (set_file(name="a\nb"), {("name", "invalid")}),
        (set_file()[:-1] + b', "name": "T"}', {("name", "twice")}),
        (set_file().replace(b'"fields"', b'"fields": [1], "fields"'), {("fields", "twice")}),
    ],
    ids=lambda one: "file" if isinstance(one, bytes) else None,
)
def test_a_foreign_set_comes_whole_or_not_at_all(
    metadata: MetadataService, database: Database, content: bytes, problems: set[tuple[str, str]]
) -> None:
    assert codes(lambda: metadata.import_file(content, ANNA)) == problems
    assert count(database, MetadataSet) == count(database, VocabularyRow) == 0


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"PK\x03\x04", "unreadable"),
        (b"\xff\xfe", "unreadable"),
        (b"[" * 100_000, "unreadable"),
        (b"[]", "unknown_format"),
        (b"{}", "unknown_format"),
        (b" " * (MAX_FILE + 1), "too_large"),
    ],
    ids=str,
)
def test_what_is_no_set_file_is_said(metadata: MetadataService, content: bytes, code: str) -> None:
    assert file_code(lambda: metadata.import_file(content, ANNA)) == code


def test_a_deep_set_file_is_refused(metadata: MetadataService) -> None:
    one: dict[str, Any] = dict(TEXT)
    for _ in range(300):
        one = {"key": "o", "label": LABEL, "type": "object", "fields": [one]}
    assert {code for _, code in codes(lambda: metadata.import_file(set_file(fields=[one]), ANNA))}


# Vocabularies


def test_a_vocabulary_gets_a_key_from_its_name(metadata: MetadataService, colours: int) -> None:
    view = metadata.get_vocabulary(colours)
    assert (view.vocabulary.key, view.vocabulary.closed, view.builtin) == ("farben", True, False)
    assert list(view.vocabulary.entries) == COLOURS
    again = metadata.create_vocabulary(Label(de="Farben"))
    assert metadata.get_vocabulary(again).vocabulary.key == "farben_2"
    name = Label(de="V")
    assert problem(lambda: metadata.create_vocabulary(name, key="farben")) == "key_taken"
    assert problem(lambda: metadata.create_vocabulary(name, key="wlo:x")) == "key_invalid"
    assert problem(lambda: metadata.create_vocabulary(name, key=" wlo:x")) == "key_invalid"
    assert problem(lambda: metadata.create_vocabulary(name, key=" farben ")) == "key_taken"


def test_a_vocabulary_is_changed_by_one_at_a_time(metadata: MetadataService, colours: int) -> None:
    old = metadata.get_vocabulary(colours).fingerprint

    def save() -> None:
        metadata.save_vocabulary(
            colours, Label(de="Töne"), COLOURS[:1], closed=False, expected_edits=1
        )

    save()
    view = metadata.get_vocabulary(colours)
    assert (view.vocabulary.key, view.vocabulary.name.de) == ("farben", "Töne")
    assert view.fingerprint == view.vocabulary.fingerprint != old
    with pytest.raises(VocabularyChangedError):
        save()

    # The name alone does not change the fingerprint, but it counts.
    entries = view.vocabulary.entries
    metadata.save_vocabulary(
        colours, Label(de="Neu"), entries, closed=False, expected_edits=view.edits
    )
    with pytest.raises(VocabularyChangedError):
        metadata.save_vocabulary(
            colours, Label(de="Alt"), entries, closed=False, expected_edits=view.edits
        )
    assert metadata.get_vocabulary(colours).fingerprint == view.fingerprint


def test_a_used_vocabulary_stays(metadata: MetadataService, colours: int) -> None:
    set_id = metadata.create(fields(CHOICE), "S", "", ANNA)
    with pytest.raises(InUseError) as caught:
        metadata.remove_vocabulary(colours)
    assert caught.value.names == ["S"]
    metadata.remove(set_id, ANNA)
    metadata.remove_vocabulary(colours)
    assert metadata.list_vocabularies() == []


def test_a_vocabulary_file_comes_back_equal(metadata: MetadataService, colours: int) -> None:
    content = metadata.export_vocabulary(colours)
    copy = metadata.get_vocabulary(metadata.import_vocabulary("x.json", content)).vocabulary
    first = metadata.get_vocabulary(colours).vocabulary
    assert (copy.name, copy.entries, copy.key) == (first.name, first.entries, "farben_2")
    other = metadata.get_vocabulary(metadata.copy_vocabulary(colours, Label(de="Neu"))).vocabulary
    assert (other.key, other.entries) == ("neu", first.entries)


def test_a_vocabulary_file_of_another_version_is_refused(
    metadata: MetadataService, colours: int
) -> None:
    data = json.loads(metadata.export_vocabulary(colours))

    def load(data: dict[str, Any]) -> Callable[[], object]:
        return lambda: metadata.import_vocabulary("x.json", json.dumps(data).encode())

    assert codes(load(data | {"version": 99})) == {("version", "invalid")}
    del data["version"]
    assert codes(load(data)) == {("version", "missing")}


def test_a_table_becomes_a_vocabulary_with_the_name_of_the_file(metadata: MetadataService) -> None:
    content = b"value;label_de;label_en;synonyms\nr;Rot;Red;Rouge\nb;Blau;;\n"
    view = metadata.get_vocabulary(metadata.import_vocabulary("Farben.csv", content))
    assert view.vocabulary.name == Label(de="Farben")
    assert list(view.vocabulary.entries) == COLOURS


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.csv", "Synonyme,Englisch,Deutsch,Wert\nRouge,Red,Rot,r\n,,Blau,b\n"),
        ("a.csv", "r,Rot,Red,Rouge\nb,Blau,,\n"),
        ("a.json", json.dumps([one.model_dump() for one in COLOURS])),
    ],
)
def test_entries_are_read_from_lists_of_many_kinds(name: str, content: str) -> None:
    assert read_entries(name, content.encode()) == COLOURS


@pytest.mark.parametrize(
    ("name", "content"), [("a.csv", "Rot\nBlau\n"), ("a.json", '["Rot", "Blau"]')]
)
def test_a_list_of_words_is_enough(name: str, content: str) -> None:
    words = [Entry(value=one, label=Label(de=one)) for one in ("Rot", "Blau")]
    assert read_entries(name, content.encode()) == words


URI = "https://a.example/"


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("a.txt", f"Rot | {URI}r\nBlau\n", [("Rot", f"{URI}r", ""), ("Blau", "Blau", "")]),
        ("a.txt", "Rot | Blau\nA | b:c", [("Rot | Blau",) * 2 + ("",), ("A | b:c",) * 2 + ("",)]),
        ("a.csv", f"Rot;{URI}r\nBlau;\n", [("Rot", f"{URI}r", ""), ("Blau", "Blau", "")]),
        ("a.csv", f"r;Rot;{URI}r\n", [("Rot", "r", f"{URI}r")]),
        ("a.csv", f"{URI}r;Rot\n", [("Rot", f"{URI}r", "")]),
        ("a.csv", f"uri;Name\n{URI}r;Rot\n", [("Rot", f"{URI}r", "")]),
        (
            "a.csv",
            f"Name;Wert;URI\nRot;r;{URI}r\nBlau;b;\nGelb;;{URI}g\n",
            [("Rot", "r", f"{URI}r"), ("Blau", "b", ""), ("Gelb", f"{URI}g", "")],
        ),
        (
            "a.csv",
            f"id;uri;name\n7;{URI}r;Rot\n;{URI}b;Blau",
            [
                ("Rot", "7", f"{URI}r"),
                ("Blau", f"{URI}b", ""),
            ],
        ),
        # Every line is cut at its last bar, whatever else is in it.
        (
            "a.txt",
            f"Kunst | Musik | {URI}k\nRot\nBlau |",
            [
                ("Kunst | Musik", f"{URI}k", ""),
                ("Rot", "Rot", ""),
                ("Blau", "Blau", ""),
            ],
        ),
        (
            "a.txt",
            f"Rot; hell | {URI}r;1\n\nBlau\t| {URI}b",
            [
                ("Rot; hell", f"{URI}r;1", ""),
                ("Blau", f"{URI}b", ""),
            ],
        ),
        ("a.txt", f"Wert | Name | URI\nr | Rot | {URI}r\n", [("Rot", "r", f"{URI}r")]),
        # A bar between synonyms is in a cell of a table.
        (
            "a.txt",
            f"value;label_de;synonyms;uri\n1;Mathe;Rechnen|Zahlen;{URI}m\n",
            [("Mathe", "1", f"{URI}m")],
        ),
        ("a.csv", f"Wert|Name|URI\nr|Rot|{URI}r\n", [("Rot", "r", f"{URI}r")]),
        (
            "a.json",
            json.dumps([{"value": "r", "label": {"de": "Rot"}, "uri": f"{URI}r"}]),
            [("Rot", "r", f"{URI}r")],
        ),
        (
            "a.json",
            json.dumps([{"label": {"de": "Rot"}, "uri": f"{URI}r"}]),
            [("Rot", f"{URI}r", "")],
        ),
    ],
)
def test_lists_with_uris(name: str, content: str, expected: list[tuple[str, str, str]]) -> None:
    found = read_entries(name, content.encode())
    assert [(one.label.de, one.value, one.uri) for one in found] == expected


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (f"Rot | {URI}r\nBlau | a.example/b", {("lines.1.uri", "no_uri")}),
        (
            f"Rot | htps://a.example\n\nBlau | {URI}b\nGelb | https://a. example",
            {("lines.0.uri", "no_uri"), ("lines.3.uri", "no_uri")},
        ),
        ("Rot | htps://a.example/r", {("lines.0.uri", "no_uri")}),
        ("Rot | www.a.example", {("lines.0.uri", "no_uri")}),
        (f"Rot\n| {URI}r", {("lines.1.label", "missing")}),
    ],
)
def test_a_line_with_a_bad_address_is_said(content: str, expected: set[tuple[str, str]]) -> None:
    assert codes(lambda: read_entries("a.txt", content.encode())) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"value;label_de;synonyms;uri\n1;Mathe;Rechnen|Zahlen;{URI}m", False),
        (f"value\tlabel_de\tsynonyms\turi\n1\tMathe\tRechnen|Zahlen\t{URI}m", False),
        (f"1;Mathe;Rechnen|Zahlen;{URI}m", False),  # without the names of the columns
        (f"1\tMathe\tRechnen|Zahlen\t{URI}m", False),
        (f"Mathe; Rechnen | {URI}m;1", True),
        (f"Mathe\t| {URI}m", True),
    ],
)
def test_a_table_with_synonyms_has_no_lines_with_uris(text: str, expected: bool) -> None:
    assert has_uri_lines(text) == expected


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("a.txt", "Mathe | a.example/m\n\nKunst | http//a.example/k", True),
        ("a.txt", "Mathe | a.example/m\nKunst", False),
        ("a.txt", f"Mathe | {URI}m\nKunst | {URI}k", False),
        ("a.txt", "Wert | Name\nr | Rot", False),
        ("a.csv", "1;Mathe;Rechnen|Zahlen", False),
        ("a.json", '["Mathe | a.example/m"]', False),
        ("a.txt", "", False),
    ],
)
def test_bars_without_any_address(name: str, content: str, expected: bool) -> None:
    assert has_only_bars(name, content.encode()) == expected


def test_a_cell_with_a_bad_address_is_said() -> None:
    """Without the names of the columns it is no word all the same."""
    content = f"Rot;{URI}r\nBlau;a.example/b".encode()
    assert codes(lambda: read_entries("a.csv", content)) == {("entries.1.uri", "no_uri")}


def test_a_list_with_uris_leaves_and_comes_back(metadata: MetadataService) -> None:
    entries = [Entry(value="r", label=Label(de="Rot"), uri=f"{URI}r")]
    list_id = metadata.create_vocabulary(Label(de="Farben"), entries)
    for one in (
        metadata.import_vocabulary("x.json", metadata.export_vocabulary(list_id)),
        metadata.copy_vocabulary(list_id, Label(de="Kopie")),
    ):
        assert list(metadata.get_vocabulary(one).vocabulary.entries) == entries


def test_an_unusable_list_is_said(metadata: MetadataService, database: Database) -> None:
    def load(name: str, content: bytes) -> Callable[[], object]:
        return lambda: metadata.import_vocabulary(name, content)

    assert file_code(load("a.json", b"{}")) == "unknown_format"
    assert file_code(load("a.json", b"3")) == "unknown_format"
    assert file_code(load("a.json", b"{")) == "unreadable"
    assert file_code(load("a.pdf", b"%PDF")) == "unknown_format"
    assert file_code(load("a.csv", b"x" * (MAX_FILE + 1))) == "too_large"
    long = "\n".join(f"w{number}" for number in range(100_000)).encode()
    assert codes(load("a.csv", long)) == {("entries", "too_many")}
    assert codes(load("a.json", b'["a", "a"]')) == {("entries.1.value", "twice")}
    assert count(database, VocabularyRow) == 0


# The package


def test_the_templates_are_there_and_read_only(metadata: MetadataService) -> None:
    metadata.create(fields(), "Aaa", "", ANNA)
    metadata.sync_builtin()
    views = metadata.list_sets()
    assert [one.builtin_key for one in views] == [*TEMPLATES, None]
    assert metadata.get_set(None).builtin_key == "page_data"
    template = views[0]
    with pytest.raises(BuiltinError):
        metadata.save(template.id, fields(), "S", "", expected_edits=1)
    with pytest.raises(BuiltinError):
        metadata.remove(template.id, ANNA)
    listed = metadata.list_vocabularies()[0]
    assert listed.builtin
    with pytest.raises(BuiltinError):
        metadata.remove_vocabulary(listed.id)
    with pytest.raises(BuiltinError):
        metadata.save_vocabulary(
            listed.id, Label(de="V"), [], closed=True, expected_edits=listed.edits
        )


def test_the_sources_without_a_set_use_the_first_template(
    metadata: MetadataService, database: Database, clock: Clock
) -> None:
    metadata.sync_builtin()
    draft = SourceDraft("website", name="Quelle", start_url="https://a.example")
    source_id = SourceService(database, clock).create(draft, ANNA)
    with database.write() as session:  # as those from before there was a default
        session.get_one(Source, source_id).metadata_set_id = None
    assert [list(one.used_by) for one in metadata.list_sets()] == [["Quelle"], [], []]


def test_a_second_start_changes_nothing(metadata: MetadataService, clock: Clock) -> None:
    metadata.sync_builtin()
    before = metadata.list_sets(), metadata.list_vocabularies()
    clock.advance(days=1)
    metadata.sync_builtin()
    assert (metadata.list_sets(), metadata.list_vocabularies()) == before


def test_a_new_package_keeps_the_ids(
    metadata: MetadataService, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata.sync_builtin()
    old = {one.builtin_key: one for one in metadata.list_sets()}
    listed = {one.vocabulary.key: one for one in metadata.list_vocabularies()}
    mine = metadata.create(fields(), "Neuer Name", "", ANNA)

    sets, vocabularies = module._package()
    subjects = vocabularies["wlo:taxonid"]
    fewer = subjects.model_copy(update={"entries": subjects.entries[1:]})
    package = (
        {"page_data": ("Neuer Name", fields(TEXT).dump()), "wlo_base": sets["wlo_base"]},
        {key: one for key, one in vocabularies.items() if key != "wlo:price"}
        | {"wlo:taxonid": fewer},
    )
    monkeypatch.setattr(module, "_package", lambda: package)
    metadata.sync_builtin()

    page = metadata.get_set(old["page_data"].id)
    assert (page.name, page.version, page.definition) == ("Neuer Name", 2, fields(TEXT))
    assert metadata.get_set(old["wlo_base"].id) == old["wlo_base"]
    assert metadata.get_set(old["wlo_full"].id).builtin_key is None  # now of the users
    assert metadata.get_set(mine).name == "Neuer Name (2)"
    changed = metadata.get_vocabulary(listed["wlo:taxonid"].id)
    assert changed.vocabulary == fewer
    assert changed.fingerprint == fewer.fingerprint
    assert not metadata.get_vocabulary(listed["wlo:price"].id).builtin


def test_a_list_that_leaves_the_package_and_comes_back(
    metadata: MetadataService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What users have made of it in between stays theirs."""
    metadata.sync_builtin()
    listed = {one.vocabulary.key: one for one in metadata.list_vocabularies()}
    package = module._package()
    choice = CHOICE | {"vocabulary": "wlo:price"}
    mine = metadata.create(fields(choice, TEXT), "Meins", "", ANNA)
    without = {key: one for key, one in package[1].items() if key not in ("wlo:price", "wlo:mode")}
    monkeypatch.setattr(module, "_package", lambda: (package[0], without))
    metadata.sync_builtin()
    price = metadata.get_vocabulary(listed["wlo:price"].id)
    metadata.save_vocabulary(
        price.id, Label(de="Kosten"), COLOURS, closed=True, expected_edits=price.edits
    )

    monkeypatch.setattr(module, "_package", lambda: package)
    metadata.sync_builtin()
    again = {one.vocabulary.key: one for one in metadata.list_vocabularies()}
    assert again.keys() - listed.keys() == {"price"}
    for key in ("wlo:price", "wlo:mode"):
        assert (again[key].id, again[key].builtin) == (listed[key].id, True)
        assert again[key].vocabulary == listed[key].vocabulary
    assert (again["price"].builtin, list(again["price"].vocabulary.entries)) == (False, COLOURS)
    assert metadata.get_set(mine).definition == fields(choice | {"vocabulary": "price"}, TEXT)
    template = next(one for one in metadata.list_sets() if one.builtin_key == "wlo_full")
    assert "wlo:price" in metadata.vocabularies_for(template.definition)
    before = metadata.list_vocabularies()
    metadata.sync_builtin()
    assert metadata.list_vocabularies() == before


def test_no_log_line_has_a_name(
    metadata: MetadataService, capsys: pytest.CaptureFixture[str]
) -> None:
    set_id = metadata.create(fields(TEXT), "Geheim", "", ANNA)
    metadata.save(set_id, fields(), "Geheim", "", expected_edits=1)
    metadata.remove(set_id, ANNA)
    metadata.remove_vocabulary(metadata.create_vocabulary(Label(de="Geheim")))
    printed = capsys.readouterr().out
    assert "metadata_set_created" in printed
    assert "Geheim" not in printed


# The set for new sources, and hidden templates


def named(metadata: MetadataService, key: str) -> int:
    return next(one.id for one in metadata.list_sets() if one.builtin_key == key)


def default_of(metadata: MetadataService) -> str:
    (one,) = [one for one in metadata.list_sets() if one.is_default]
    return one.builtin_key or one.name


def new_source(database: Database, clock: Clock, name: str = "Quelle") -> int | None:
    sources = SourceService(database, clock)
    draft = SourceDraft("website", name=name, start_url="https://a.example")
    view = sources.get(sources.create(draft, ANNA))
    assert not view.llm_enabled
    return view.metadata_set_id


def test_a_new_source_gets_the_default_set(
    metadata: MetadataService, database: Database, clock: Clock
) -> None:
    metadata.sync_builtin()
    assert default_of(metadata) == "wlo_base"
    assert new_source(database, clock) == named(metadata, "wlo_base")
    mine = metadata.create(fields(TEXT), "Meins", "", ANNA)
    metadata.make_default(mine)
    assert default_of(metadata) == "Meins"
    assert new_source(database, clock, "Neu") == mine
    assert list(metadata.get_set(named(metadata, "wlo_base")).used_by) == ["Quelle"]
    metadata.sync_builtin()  # another start keeps the choice
    assert default_of(metadata) == "Meins"
    with pytest.raises(SetNotFoundError):
        metadata.make_default(99)
    assert default_of(metadata) == "Meins"


def test_the_page_data_take_the_place_of_a_removed_default(metadata: MetadataService) -> None:
    metadata.sync_builtin()
    metadata.hide(named(metadata, "page_data"), True)
    mine = metadata.create(fields(TEXT), "Meins", "", ANNA)
    metadata.make_default(mine)
    metadata.remove(mine, ANNA)
    assert default_of(metadata) == "page_data"
    assert not metadata.get_set(None).hidden  # nobody could choose it otherwise
    metadata.sync_builtin()
    assert default_of(metadata) == "page_data"


def test_only_an_admin_removes_the_default(metadata: MetadataService) -> None:
    metadata.sync_builtin()
    mine, other = (metadata.create(fields(TEXT), name, "", BEN) for name in ("Meins", "Zwei"))
    metadata.make_default(mine)
    metadata.remove(other, BEN)
    with pytest.raises(AdminNeededError):
        metadata.remove(mine, BEN)
    assert default_of(metadata) == "Meins"
    metadata.remove(mine, ANNA)
    assert default_of(metadata) == "page_data"


def test_a_hidden_template_is_not_offered(metadata: MetadataService) -> None:
    metadata.sync_builtin()
    full = named(metadata, "wlo_full")
    mine = metadata.create(fields(TEXT), "Meins", "", ANNA)

    def names(*keep: int) -> list[str]:
        return [one.builtin_key or one.name for one in offered(metadata.list_sets(), keep)]

    assert names() == ["Meins", *TEMPLATES]
    metadata.hide(full, True)
    metadata.sync_builtin()
    assert metadata.get_set(full).hidden
    assert names() == ["Meins", "page_data", "wlo_base"]
    assert names(full) == ["Meins", *TEMPLATES]
    metadata.hide(full, False)
    assert names() == ["Meins", *TEMPLATES]

    assert problem(lambda: metadata.hide(named(metadata, "wlo_base"), True)) == "default_hidden"
    assert problem(lambda: metadata.hide(mine, True)) == "own_hidden"
    metadata.hide(full, True)
    metadata.make_default(full)
    assert not metadata.get_set(full).hidden


def test_a_template_that_leaves_the_package_is_not_hidden(
    metadata: MetadataService, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata.sync_builtin()
    full = named(metadata, "wlo_full")
    metadata.hide(full, True)
    sets, vocabularies = module._package()
    fewer = {key: one for key, one in sets.items() if key != "wlo_full"}
    monkeypatch.setattr(module, "_package", lambda: (fewer, vocabularies))
    metadata.sync_builtin()
    assert not metadata.get_set(full).hidden


def test_a_package_without_the_first_default(
    metadata: MetadataService, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = {"page_data": module._package()[0]["page_data"]}, module._package()[1]
    monkeypatch.setattr(module, "_package", lambda: package)
    metadata.sync_builtin()
    assert default_of(metadata) == "page_data"

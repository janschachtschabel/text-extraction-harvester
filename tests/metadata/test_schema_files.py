"""Sets from the files of the schemata editor."""

import json
import zipfile
from collections.abc import Mapping
from typing import Any

import pytest

from conftest import Clock
from harvester.db import Database
from harvester.metadata import schema_files
from harvester.metadata.definition import FieldDef
from harvester.metadata.errors import MetadataFileError
from harvester.metadata.schema_files import Archive, Imported, convert, schemas_of
from harvester.metadata.service import MetadataService, open_files
from metadata.schemata_files import CORE, EVENT, export, manifest, raw, schema, zipped
from sourcing import add_users


def packed(data: object) -> bytes:
    return json.dumps(data).encode()


def imported(*files: tuple[str, bytes]) -> Imported:
    found = open_files(files)
    assert isinstance(found, dict)
    return convert(found)


def one_field(field: Mapping[str, Any]) -> tuple[FieldDef, dict[str, list[str]]]:
    new = imported(("x.json", packed(schema(field))))
    return new.definition.fields[0], left(new)


def left(new: Imported) -> dict[str, list[str]]:
    return {kind: [one.get("de") for one in names] for kind, names in new.left.items()}


def archive(content: bytes) -> Archive:
    found = open_files([("export.zip", content)])
    assert isinstance(found, Archive)
    return found


def refused(*files: tuple[str, bytes]) -> str:
    try:
        found = open_files(files)
        if isinstance(found, Archive):
            found = found.schemas(found.choices[0])
        assert isinstance(found, dict)
        convert(found)
    except MetadataFileError as error:
        return error.code
    return ""


@pytest.fixture
def metadata(database: Database, clock: Clock) -> MetadataService:
    add_users(database)
    service = MetadataService(database, clock)
    service.sync_builtin()
    return service


def test_a_core_and_the_schemas_of_types_become_a_set_with_extensions() -> None:
    new = imported(("event.json", EVENT), ("core (1).json", CORE))
    definition = new.definition
    assert new.name == "core 2.0.0"
    assert [one.key for one in definition.fields][:2] == ["cclom:title", "ccm:wwwurl"]
    title = definition.fields[0]
    assert (title.label.de, title.label.en, title.required) == ("Titel", "Title", True)
    assert "aussagekräftigen" in title.instruction.de
    assert "GENERIERE" not in title.instruction.de  # as in the templates
    assert title.examples == ("Zukunft der Hochschullehre",)
    assert definition.type_field == "ccm:oeh_extendedType"
    [event] = definition.extensions
    assert (event.key, event.label.de) == ("event", "Veranstaltung")
    assert event.type_value == "http://w3id.org/openeduhub/vocabs/contentTypes/event"
    types = {one.key: one.type for one in event.fields}
    assert types["schema:maximumAttendeeCapacity"] == "integer"
    assert types["ccm:oeh_event_begin"] == "datetime"
    assert types["schema:location"] == "object"
    # The groups of an extension are its own ones.
    assert [one.id for one in definition.groups][:3] == [
        *("description", "typification", "event:event-typification"),
    ]
    subjects = next(one for one in new.vocabularies if one.name.de == "Fach")
    assert subjects.entries[0].value.startswith("http://w3id.org/openeduhub/vocabs/discipline/")
    assert left(new) == {
        "technical": [],
        "no_file": ["Person"],
        "levels": ["Veranstaltungstyp"],
        "numbers": ["Max. Teilnehmendenzahl", "Veranstaltungsort"],
    }


def test_another_schema_alone_becomes_a_set_of_its_fields() -> None:
    new = imported(("event.json", EVENT))
    assert not new.definition.extensions
    assert [one.key for one in new.definition.fields][:1] == ["oeh:eventType"]
    # Two without a core are two extensions, which a user chooses at the source.
    new = imported(("a.json", packed(schema(raw("a")))), ("b.json", packed(schema(raw("b")))))
    assert [(one.key, one.type_value) for one in new.definition.extensions] == [
        ("a", None),
        ("b", None),
    ]


def test_the_versions_of_an_export() -> None:
    found = archive(export())
    assert [(one.name, one.version, one.is_default) for one in found.choices] == [
        ("WLO", "1.9.0", True),
        ("WLO", "2.0.0", False),
        ("WLO", "1.10.0", False),
        ("Other", "1.0.0", False),
    ]
    choice = found.choices[0]
    new = convert(found.schemas(choice), choice)
    assert new.name == "WLO 1.9.0"
    assert [one.key for one in new.definition.extensions] == ["event"]
    # Without its two lists of versions each folder is one, also as somebody else has packed it.
    found = archive(zipped({"my/v1/core.json": CORE, "my/v1/event.json": EVENT, "x.txt": b"x"}))
    assert [(one.key, one.name) for one in found.choices] == [("my/v1", "v1")]


def test_what_a_file_switches_off_is_told() -> None:
    more = {"wlo/v2/core.json": CORE, "wlo/v2/course.json": EVENT}
    lists = {"wlo/manifest.json": manifest("WLO", "2", schemas=["core.json"])}
    found = archive(zipped(more | lists))
    new = convert(found.schemas(found.choices[0]), found.choices[0])
    assert not new.definition.extensions
    assert left(new)["switched_off"] == ["course"]


@pytest.mark.parametrize(
    ("field", "expected", "told"),
    [
        (raw("a", validation={"minimum": 1}, datatype="number"), {"type": "number"}, "numbers"),
        (raw("a", default="x"), {"type": "text"}, "default"),
        (raw("a", datatype="money"), {"type": "long_text"}, "as_text"),
        (raw("a", vocabulary={"type": "closed", "concepts": []}), {"type": "text"}, "empty_list"),
        (raw("a", validation={"pattern": r"(?=x)y"}), {"pattern": None}, "pattern"),
        (raw("a", validation={"pattern": "(" * 300}), {"pattern": None}, "pattern"),
        (raw("a", validation={"pattern": "^(a|b)$"}), {"pattern": "^(a|b)$"}, None),
        (raw("a") | {"group": "gone"}, {"group": ""}, "no_group"),
        (raw("a b") | {"id": "a b"}, {"type": "text"}, "renamed"),
        (raw("a", multiple=True), {"multiple": True}, None),
    ],
)
def test_what_a_set_cannot_hold_is_told(
    field: dict[str, Any], expected: dict[str, Any], told: str | None
) -> None:
    found, kinds = one_field(field)
    assert {name: getattr(found, name) for name in expected} == expected
    assert set(kinds) == ({told} if told else set())
    if told:
        assert kinds[told] == [found.label.get("de")]


def test_a_list_with_levels_and_other_words() -> None:
    concepts = [
        {"label": {"de": "Physik", "en": "Physics"}, "uri": "https://a.example/1"},
        {
            "label": {"de": "Optik"},
            "uri": "https://a.example/2",
            "altLabels": {"de": ["Lichtlehre"], "en": ["Optics"]},
            "broader": "https://a.example/1",
        },
        {"label": {"de": "Physik noch einmal"}, "uri": "https://a.example/1"},
    ]
    vocabulary = {"type": "skos", "concepts": concepts}
    new = imported(("x.json", packed(schema(raw("fach", vocabulary=vocabulary)))))
    [found] = new.vocabularies
    assert [one.value for one in found.entries] == ["https://a.example/1", "https://a.example/2"]
    assert set(found.entries[1].synonyms) == {"Lichtlehre", "Optics"}
    assert left(new) == {"levels": ["Fach"], "twice": ["Fach"]}


def test_files_that_do_not_go() -> None:
    small = packed(schema(raw("a")))
    assert refused(("a.txt", b"hello")) == "unreadable"
    assert refused(("a.json", b"[1]")) == "unknown_format"
    assert refused(("a.json", b"[" * 100_000)) == "unreadable"
    assert refused(("a.json", small), ("A/a.json", small)) == "same_name"
    assert refused(("e.zip", export()), ("a.json", small)) == "mixed"
    assert refused(("context-registry.json", b"{}")) == "no_schemas"
    assert refused(("a.json", CORE), ("b.json", CORE)) == "several_cores"
    assert refused(("a.json", packed(schema()))) == "no_schemas"


def test_archives_that_attack(monkeypatch: pytest.MonkeyPatch) -> None:
    core = zipped({"v1/core.json": CORE})
    assert refused(("x.zip", b"PK\x03\x04nonsense")) == "unreadable"
    assert refused(("x.zip", core[: len(core) // 2])) == "unreadable"
    assert refused(("x.zip", zipped({"a.txt": b"x"}))) == "no_schemas"
    # Names that would leave the folder are not even read.
    for name in ("../core.json", "/etc/core.json", "a/../../core.json", "C:/core.json"):
        assert refused(("x.zip", zipped({name: CORE}))) == "no_schemas"
    # A bomb: small in the file, large in the memory.
    bomb = zipped({"v1/core.json": b" " * 5_000_001 + CORE})
    assert len(bomb) < 50_000
    assert refused(("x.zip", bomb)) == "zip_too_large"
    many = zipped({f"{number}.json": b"" for number in range(2001)}, zipfile.ZIP_STORED)
    assert refused(("x.zip", many)) == "zip_too_large"
    monkeypatch.setattr(schema_files, "_MAX_UNPACKED", len(CORE) + 10)
    both = zipped({"v1/core.json": CORE, "v1/event.json": EVENT})
    assert refused(("x.zip", both)) == "zip_too_large"
    # One with a password: its flag is enough.
    locked = bytearray(core)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        locked[locked.index(signature) + offset] |= 1
    assert refused(("x.zip", bytes(locked))) == "unreadable"


def test_there_and_back(metadata: MetadataService) -> None:
    """The set of an import, in a file of ours, is the same set again."""
    lists = len(metadata.list_vocabularies())
    first = metadata.import_schemas(imported(("core.json", CORE), ("event.json", EVENT)), 1)
    added = len(metadata.list_vocabularies()) - lists
    assert added > 0
    view = metadata.get_set(first)
    again = metadata.import_file(metadata.export_file(first), 1)
    assert metadata.get_set(again).definition == view.definition
    # A second import uses the lists that are there.
    second = metadata.import_schemas(imported(("core.json", CORE), ("event.json", EVENT)), 1)
    assert metadata.get_set(second).definition == view.definition
    assert metadata.get_set(second).name != view.name
    assert len(metadata.list_vocabularies()) == lists + added


def test_a_list_of_the_package_is_used_again(metadata: MetadataService) -> None:
    lists = metadata.list_vocabularies()
    known = next(one.vocabulary for one in lists if one.builtin and len(one.vocabulary.entries) > 3)
    concepts = [
        {"uri": one.value, "label": one.label.model_dump(), "altLabels": {"de": [*one.synonyms]}}
        for one in known.entries
    ]
    field = raw("a", vocabulary={"type": "closed", "concepts": concepts})
    set_id = metadata.import_schemas(imported(("a.json", packed(schema(field)))), 1)
    assert metadata.get_set(set_id).definition.fields[0].vocabulary == known.key
    assert len(metadata.list_vocabularies()) == len(lists)


def test_schemas_beside_the_lists_of_versions() -> None:
    assert list(schemas_of([("manifest.json", {}), ("a/core.json", json.loads(CORE))])) == ["core"]

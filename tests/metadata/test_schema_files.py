"""Sets from the files of the schemata editor."""

import json
import time
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import pytest

from conftest import Clock
from harvester.db import Database
from harvester.metadata import schema_files
from harvester.metadata.definition import FieldDef, Label
from harvester.metadata.errors import DefinitionError, MetadataFileError
from harvester.metadata.patterns import fits
from harvester.metadata.schema_files import Archive, Imported, convert, schemas_of
from harvester.metadata.service import MetadataService, open_files
from harvester.metadata.vocabulary import Entry, Vocabulary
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


def problems(*files: tuple[str, bytes]) -> list[tuple[str, str]]:
    with pytest.raises(DefinitionError) as caught:
        imported(*files)
    return [(one.path, one.code) for one in caught.value.problems]


def choices(*names: str) -> dict[str, Any]:
    """A list with these entries."""
    concepts = [{"value": one, "label": {"de": one}} for one in names]
    return {"type": "closed", "concepts": concepts}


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


def test_small_files_with_very_much_in_them_are_refused_before_it_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = b'{"fields":[' + b",".join([b"{}"] * 600_000) + b"]}"
    half = b'{"fields":[],"x":[' + b",".join([b"[]"] * 300_000) + b"]}"
    archives = [zipped({f"s{n}.json": one for n in range(2)}) for one in (empty, half)]
    monkeypatch.setattr(json, "loads", None)
    assert refused(("a.json", empty)) == "too_much"
    assert refused(("a.json", half), ("b.json", half)) == "too_much"
    monkeypatch.undo()
    assert [refused(("a.zip", one)) for one in archives] == ["zip_too_large"] * 2
    # The library would make an object of each name in the directory.
    monkeypatch.setattr(zipfile, "ZipFile", None)
    assert refused(("a.zip", b"PK\3\4" + b"PK\1\2" * 2001)) == "zip_too_large"


def test_too_many_fields_groups_and_files_are_refused_before_any_is_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FieldDef, "model_construct", None)
    monkeypatch.setattr(Label, "__init__", None)
    many = [{"id": f"!{number}"} for number in range(2001)]
    assert problems(("a.json", packed(schema(*many)))) == [("fields", "too_many")]
    groups = packed(schema(raw("a"), groups=many[:201]))
    assert problems(("a.json", groups)) == [("groups", "too_many")]
    files = [(f"{number}.json", packed(schema(raw("a")))) for number in range(52)]
    assert problems(*files) == [("extensions", "too_many")]
    found = archive(zipped(dict(files)))
    monkeypatch.setattr(found, "_json", None)
    with pytest.raises(DefinitionError):
        found.schemas(found.choices[0])


def test_parts_count_as_fields() -> None:
    parts = [raw(f"p{number}") for number in range(1000)]
    fields = [raw(f"f{number}", items={"fields": parts}) for number in range(3)]
    assert problems(("a.json", packed(schema(*fields)))) == [("fields", "too_many")]


def test_equal_ids_get_numbers() -> None:
    new = imported(("a.json", packed(schema(*[raw("a")] * 3, raw("a_2")))))
    assert [one.key for one in new.definition.fields] == ["a", "a_2", "a_3", "a_2_2"]


@pytest.mark.parametrize(
    "prompt",
    ["Gib Array ", "Gib strukturierte Objekte mit ", "Verwende EXAKT: ", "['", "'a' (", "a_b "],
)
@pytest.mark.xdist_group("measured")
def test_no_prompt_takes_long(prompt: str) -> None:
    entries = [{"value": f"a_{n}", "label": {"de": f"a_{n} (b"}} for n in range(5000)]
    fields = [raw("list", vocabulary={"concepts": entries}), *(raw(f"f{n}") for n in range(40))]
    files = packed(schema(*(one | {"prompt": {"de": (prompt * 2000)[:3990]}} for one in fields)))
    start = time.monotonic()
    imported(("a.json", files))
    assert time.monotonic() - start < 5  # it was a second and more for each field


@pytest.mark.parametrize(
    ("examples", "expected", "is_told"),
    [
        ({"de": 5}, (), True),
        ({"de": {"a": 1}}, (), True),
        ({"de": "Zukunft"}, ("Zukunft",), False),
        (["a", ["b", "a"]], ("a", "b"), False),
        ({"de": [str(number) for number in range(12)]}, tuple("0123456789"), True),
        (5, (), True),
        (None, (), False),
    ],
)
def test_examples_in_any_form(examples: Any, expected: tuple[str, ...], is_told: bool) -> None:
    found, kinds = one_field(raw("a") | {"examples": examples})
    assert (found.examples, "examples" in kinds) == (expected, is_told)


def test_examples_of_a_list_are_its_words() -> None:
    concepts = [{"uri": "http://x.example/1", "label": {"de": "Mathe", "en": "Maths"}}]
    field = raw("a", vocabulary={"concepts": concepts})
    found, _ = one_field(field | {"examples": {"de": ["https://x.example/1", "Physik"]}})
    assert found.examples == ("Mathe", "Physik")


@pytest.mark.parametrize(
    ("pattern", "good", "bad"),
    [
        ("^a|b$", ("xxb", "axx"), "xax"),
        (r"^\d+\$", ("5$ x",), "5"),
        (r"^\d+\\$", ("5\\",), "5\\ x"),
        ("^foo$|^bar$", ("foo", "bar"), "xbar"),
        ("^[(|]+$", ("(|",), "x("),
        ("^(a|b)$", ("a", "b"), "ab"),
        ("^P(T[0-9]+M)$", ("PT5M", "P1D"), "x PT5M"),
    ],
)
def test_a_pattern_means_the_same_here(pattern: str, good: tuple[str, ...], bad: str) -> None:
    found, _ = one_field(raw("a", validation={"pattern": pattern}))
    assert found.pattern
    assert all(fits(found.pattern, one) for one in good)
    assert not fits(found.pattern, bad)


def concept(uri: str, file: str = "") -> dict[str, Any]:
    return {"uri": uri, "label": {"de": uri[-6:]}} | ({"schema_file": file} if file else {})


def test_types_that_share_a_file_and_two_ways_to_write_an_address() -> None:
    concepts = [
        concept("http://x.example/kurs"),
        concept("https://x.example/kurs", "learn.json"),
        concept("http://x.example/stoff", "learn.json"),
    ]
    new = imported(
        ("core.json", packed(schema(raw("type", vocabulary={"concepts": concepts})))),
        ("learn.json", packed(schema(raw("duration")))),
    )
    assert [(one.key, one.type_value, one.by_llm) for one in new.definition.extensions] == [
        ("learn", "http://x.example/kurs", True),
        ("learn_2", "http://x.example/stoff", True),
    ]
    assert [one.key for one in new.definition.extensions[1].fields] == ["duration"]
    assert left(new) == {"twice": ["Type"]}


def test_a_list_that_no_field_uses_is_left_out() -> None:
    core = schema(raw("subject", vocabulary=choices("a")))
    more = schema(raw("subject", vocabulary=choices("b")), raw("z"))
    new = imported(("core.json", packed(core)), ("learn.json", packed(more)))
    assert [one.key for one in new.vocabularies] == ["subject"]


def test_long_names_of_files_and_groups() -> None:
    groups = [{"id": sign * 60, "label": {"de": sign}} for sign in "gh"]
    fields = [raw(sign) | {"group": sign * 60} for sign in "gh"]
    more = packed(schema(*fields, groups=groups))
    new = imported(("core.json", packed(schema(raw("y")))), ("a" * 95 + ".json", more))
    assert [one.label.de for one in new.definition.groups] == ["g", "h"]
    assert all(one.group for one in new.definition.extensions[0].fields)


def test_archives_of_other_programs() -> None:
    mac = {"wlo/core.json": CORE, "__MACOSX/wlo/._core.json": b"\0", ".git/a.json": CORE}
    assert [one.key for one in archive(zipped(mac)).choices] == ["wlo"]
    windows = archive(zipped({"wlo\\core.json": CORE}))
    assert list(windows.schemas(windows.choices[0])) == ["core"]
    assert refused(("x.zip", zipped({"..\\core.json": CORE}))) == "no_schemas"
    broken = bytearray(zipped({"core.json": CORE}, zipfile.ZIP_LZMA))
    broken[broken.index(b"core.json") + 13] = 0xFF
    assert refused(("x.zip", bytes(broken))) == "unreadable"


def test_only_an_equal_list_of_the_same_user_is_used_again(metadata: MetadataService) -> None:
    def key_for(user: int, name: str, *words: str) -> str:
        field = raw("f", vocabulary=choices(*words)) | {"label": {"de": name}}
        set_id = metadata.import_schemas(imported(("a.json", packed(schema(field)))), user)
        return metadata.get_set(set_id).definition.fields[0].vocabulary or ""

    words = [Entry(value=one, label=Label(de=one)) for one in ("hoch", "tief")]
    unused = metadata.create_vocabulary(Label(de="Stufe"), words)
    first = key_for(1, "Stufe", "hoch", "tief")
    assert first != metadata.get_vocabulary(unused).vocabulary.key
    assert key_for(1, "Stufe", "hoch", "tief") == first
    # Another order, another name or another user: a list of its own.
    others = [
        key_for(1, "Stufe", "tief", "hoch"),
        key_for(1, "Niveau", "hoch", "tief"),
        key_for(2, "Stufe", "hoch", "tief"),
    ]
    assert len({first, *others}) == 4


def test_no_list_is_read_while_an_import_is_stored(
    metadata: MetadataService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Others wait for that: whatever takes long comes before."""
    new = imported(("core.json", CORE), ("event.json", EVENT))
    write = Database.write

    @contextmanager
    def writing(database: Database) -> Iterator[Any]:
        with write(database) as session, monkeypatch.context() as patch:
            patch.setattr(Vocabulary, "model_validate", None)
            patch.setattr(Vocabulary, "dump_entries", None)
            yield session

    monkeypatch.setattr(Database, "write", writing)
    metadata.import_schemas(new, 1)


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
    field["label"] = known.name.model_dump()
    set_id = metadata.import_schemas(imported(("a.json", packed(schema(field)))), 1)
    assert metadata.get_set(set_id).definition.fields[0].vocabulary == known.key
    assert len(metadata.list_vocabularies()) == len(lists)


def test_schemas_beside_the_lists_of_versions() -> None:
    assert list(schemas_of([("manifest.json", {}), ("a/core.json", json.loads(CORE))])) == ["core"]

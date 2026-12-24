"""`scripts/import_wlo_schema.py` on small copies of the schema files."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from harvester.metadata.definition import SetDefinition, parse_definition

SCRIPT = Path(__file__).parents[2] / "scripts" / "import_wlo_schema.py"
TYPES = "http://w3id.org/openeduhub/vocabs/contentTypes/"


def raw(key: str, prompt: str = "Nenne es.", **system: Any) -> dict[str, Any]:
    """A field as the schema has it."""
    return {
        "id": key,
        "group": "g",
        "label": {"de": f"{key} de", "en": f"{key} en"},
        "prompt": {"de": prompt, "en": "Name it."},
        "system": {"datatype": "string", "multiple": False, "required": False} | system,
    }


def concepts(*names: str) -> dict[str, Any]:
    found = [{"uri": f"http://x.example/{one}", "label": {"de": one, "en": one}} for one in names]
    return {"vocabulary": {"concepts": found}}


def place(kind: str, *fields: str) -> dict[str, Any]:
    names = [
        {"id": one, "label": {"de": one, "en": one}, "system": {"datatype": "string"}}
        for one in fields
    ]
    return {"@type": kind, "label": {"de": kind, "en": kind}, "fields": names}


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("import_wlo_schema", SCRIPT)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_SYNONYMS", {"ccm:taxonid": {"Mathematik": ("Mathe",)}})
    monkeypatch.setattr(module, "_ENTRY_LABELS", {})
    return module


@pytest.fixture
def schemas(script: Any) -> dict[str, Any]:
    files: dict[str, Any] = {
        name: {"groups": [{"id": "g", "label": {"de": "G", "en": "G"}}], "fields": []}
        for name in ("core", *script._EXTENSIONS)
    }
    for key, (_, file, _) in script._BASE.items():
        if file:
            files[file]["fields"].append(raw(key))
    core = {one["id"]: one for one in files["core"]["fields"]}
    core["cclom:title"]["system"]["required"] = True
    core["ccm:taxonid"] |= raw(
        "ccm:taxonid",
        "Wähle NUR aus den vorgegebenen URIs. Beispiele: ['http://w3id.org/x'].",
        multiple=True,
        **concepts("Mathematik", "Deutsch"),
    )
    listed = [
        {"uri": TYPES + name, "schema_file": f"{name}.json", "label": {"de": name, "en": name}}
        for name in script._EXTENSIONS
        if name not in script._BY_HAND
    ]
    core[script.TYPE_FIELD]["system"]["vocabulary"] = {"concepts": listed}
    files["core"]["fields"].append(raw("ccm:check", "Kein Fund: null.", **concepts("Ja", "Nein")))
    variants = [place("Place", "name", "city"), place("VirtualLocation", "name", "url")]
    files["event"]["fields"] += [
        raw("schema:location", datatype="object", multiple=True, items={"variants": variants}),
        raw("ccm:again", **concepts("Deutsch", "Mathematik")),
        raw("cclom:title"),
        raw("schema:url", validation={"pattern": "^(https?://.+)$"}),
        raw("schema:code", validation={"pattern": "[A-Z]+"}),
        raw("schema:duration", validation={"regex": "^P(?=.)(.*)$"}),
        raw("harv:mode", **concepts("a:b", "c")),
        raw("schema:max", datatype="number", validation={"integer": True}),
    ]
    return files


def definition(built: dict[str, Any], name: str) -> SetDefinition:
    return parse_definition(built[name]["definition"])


def test_the_sets_follow_from_the_schemas(script: Any, schemas: dict[str, Any]) -> None:
    built = script.build(schemas)
    base, full = definition(built, "wlo_base"), definition(built, "wlo_full")
    assert [one.key for one in base.fields] == list(script._BASE)
    title, subject = base.fields[0], base.fields[4]
    assert title.required
    assert title.label.de == "cclom:title de"
    assert title.page_sources == ("title",)
    assert (subject.type, subject.vocabulary, subject.multiple) == (
        "vocabulary",
        "wlo:taxonid",
        True,
    )
    assert subject.instruction.de == "Wähle nur aus der Liste."

    check = full.fields[-1]
    assert (check.key, check.active) == ("ccm:check", False)
    assert check.instruction.de == "Kein Fund: Feld leer lassen."
    assert [one.key for one in full.extensions] == list(script._EXTENSIONS)
    assert full.extensions[0].type_value == f"{TYPES}learning_material"
    assert not full.extensions[-1].by_llm


def test_the_fields_of_an_extension(script: Any, schemas: dict[str, Any]) -> None:
    full = definition(script.build(schemas), "wlo_full")
    event = next(one for one in full.extensions if one.key == "event")
    fields = {one.key: one for one in event.fields}
    assert "cclom:title" not in fields  # the set has it already
    location = fields["schema:location"]
    assert (location.type, location.multiple, location.group) == ("object", True, "event:g")
    assert [one.key for one in location.fields] == ["@type", "name", "city", "url"]
    assert location.fields[0].vocabulary == "wlo:location_type"
    assert location.fields[3].type == "url"
    assert fields["ccm:again"].vocabulary == "wlo:taxonid"  # the same entries, once
    assert (fields["schema:url"].type, fields["schema:url"].pattern) == ("url", None)
    assert (fields["schema:code"].type, fields["schema:code"].pattern) == ("text", "[A-Z]+")
    assert fields["schema:max"].type == "integer"
    assert fields["schema:duration"].pattern == script._DURATION
    assert "llm" not in fields["harv:mode"].origins
    assert "llm" in fields["schema:code"].origins


@pytest.mark.parametrize("language", ["de", "en"])
def test_two_entries_with_the_same_label_end_the_script(
    script: Any, schemas: dict[str, Any], language: str
) -> None:
    entries = schemas["core"]["fields"][3]["system"]["vocabulary"]["concepts"]
    entries[1]["label"][language] = "mathematik "
    with pytest.raises(ValueError, match=r"taxonid.*mathematik"):
        script.build(schemas)


def test_some_labels_are_ours(
    script: Any, schemas: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_ENTRY_LABELS", {"ccm:taxonid": {"Deutsch": ("A", "B")}})
    listed = {one["key"]: one for one in script.build(schemas)["vocabularies"]}
    assert listed["wlo:taxonid"]["entries"][1]["label"] == {"de": "A", "en": "B"}
    schemas["core"]["fields"][3]["system"] |= concepts("Mathematik")
    with pytest.raises(ValueError, match="Deutsch"):
        script.build(schemas)


def test_a_group_of_occupations_has_its_code_where_a_sub_group_has_its_name(
    script: Any, schemas: dict[str, Any]
) -> None:
    names = {"2938": "Köche", "293": "Speisen", "2930": "Köche"}
    entries = [
        {"uri": f"http://w3id.org/openeduhub/vocabs/kldb/{code}", "label": {"de": name}}
        for code, name in names.items()
    ]
    schemas["occupation"]["fields"].append(raw("ccm:job", vocabulary={"concepts": entries}))
    listed = {one["key"]: one for one in script.build(schemas)["vocabularies"]}
    labels = [one["label"]["de"] for one in listed["wlo:job"]["entries"]]
    assert labels == ["Köche", "Speisen", "Köche (KldB 2930)"]


def test_the_vocabularies_get_our_synonyms(script: Any, schemas: dict[str, Any]) -> None:
    listed = {one["key"]: one for one in script.build(schemas)["vocabularies"]}
    assert listed["wlo:taxonid"]["entries"][0] == {
        "value": "http://x.example/Mathematik",
        "label": {"de": "Mathematik", "en": "Mathematik"},
        "synonyms": ["Mathe"],
    }
    schemas["core"]["fields"][3]["system"] |= concepts("Rechnen")
    with pytest.raises(ValueError, match="Mathematik"):
        script.build(schemas)


def test_the_same_schemas_give_the_same_files(
    script: Any, schemas: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, content in schemas.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content), "utf-8")
    contents = []
    for run in ("a", "b"):
        target = tmp_path / run
        target.mkdir()
        monkeypatch.setattr(sys, "argv", ["x", str(tmp_path), "--target", str(target)])
        script.main()
        contents.append({one.name: one.read_bytes() for one in target.iterdir()})
    assert contents[0] == contents[1]
    names = {"page_data.json", "wlo_base.json", "wlo_full.json", "vocabularies.json"}
    assert contents[0].keys() == names

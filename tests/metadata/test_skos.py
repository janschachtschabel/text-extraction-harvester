"""Lists in SKOS, as SkoHub publishes them."""

import json
from typing import Any

import pytest

from harvester.metadata.definition import Label
from harvester.metadata.service import loses_levels, names_itself, read_entries
from harvester.metadata.skos import read_scheme

BASE = "https://w3id.org/a/"


def concept(name: str, **more: Any) -> dict[str, Any]:
    return {"id": f"{BASE}{name}", "type": "Concept", "prefLabel": {"de": name}} | more


def values(data: object) -> list[str]:
    scheme = read_scheme(data)
    assert scheme is not None
    return [one.value.removeprefix(BASE) for one in scheme.entries]


TREE = {
    "@context": {"id": "@id"},
    "id": BASE,
    "type": "ConceptScheme",
    "title": {"de": "Fächer", "en": "Subjects"},
    "hasTopConcept": [
        concept("Physik", narrower=[concept("Optik", altLabel={"de": ["Licht"], "en": "Optics"})]),
        concept("Kunst", prefLabel={"de": "Kunst", "en": "Art"}),
    ],
}


def test_a_scheme_with_its_concepts() -> None:
    scheme = read_scheme(TREE)
    assert scheme is not None
    assert scheme.name == Label(de="Fächer", en="Subjects")
    assert scheme.has_levels
    assert values(TREE) == ["Physik", "Optik", "Kunst"]
    assert scheme.entries[1].synonyms == ("Licht", "Optics")
    assert scheme.entries[2].label == Label(de="Kunst", en="Art")


@pytest.mark.parametrize("prefix", ["", "skos:", "http://www.w3.org/2004/02/skos/core#"])
def test_a_graph(prefix: str) -> None:
    """Each concept once, in the order of the scheme, with labels as JSON-LD writes them."""

    def node(name: str, **more: Any) -> dict[str, Any]:
        label = [{"@value": name, "@language": "de"}, {"@value": f"{name}!", "@language": "en"}]
        found = {"@id": f"{BASE}{name}", "@type": f"{prefix}Concept", f"{prefix}prefLabel": label}
        return found | {f"{prefix}{key}": value for key, value in more.items()}

    graph = [
        node("Optik", broader={"@id": f"{BASE}Physik"}),
        node("Physik"),
        node("Kunst"),
        {
            "@id": BASE,
            "@type": f"{prefix}ConceptScheme",
            f"{prefix}hasTopConcept": [{"@id": f"{BASE}Kunst"}, {"@id": f"{BASE}Physik"}],
        },
    ]
    assert values({"@graph": graph}) == ["Kunst", "Physik", "Optik"]
    scheme = read_scheme({"@graph": graph})
    assert scheme is not None
    assert scheme.entries[0].label == Label(de="Kunst", en="Kunst!")


def test_a_circle_ends() -> None:
    a = concept("a", broader={"id": f"{BASE}b"})
    b = concept("b", broader={"id": f"{BASE}a"})
    assert sorted(values({"@graph": [a, b]})) == ["a", "b"]


def test_a_plain_list_has_no_levels() -> None:
    scheme = read_scheme([concept("a"), concept("b")])
    assert scheme is not None
    assert not scheme.has_levels
    assert not scheme.name


@pytest.mark.parametrize("data", [None, [], ["a"], [{"value": "a"}], {"format": "x"}, {}, 3])
def test_other_files_are_none(data: object) -> None:
    assert read_scheme(data) is None


def test_the_file() -> None:
    content = json.dumps(TREE).encode()
    for name in ("subjects.json", "subjects.JSONLD"):
        assert len(read_entries(name, content)) == 3
        assert loses_levels(name, content)
        assert names_itself(name, content)
    assert not loses_levels("a.txt", b"a\nb")
    assert not names_itself("a.json", b'["a"]')


def test_a_code_does_not_lose_its_uri() -> None:
    data = [concept("Physik") | {"id": "720", "uri": f"{BASE}720"}, concept("Kunst")]
    scheme = read_scheme(data)
    assert scheme is not None
    assert [(one.value, one.address) for one in scheme.entries] == [
        ("720", f"{BASE}720"),
        (f"{BASE}Kunst", f"{BASE}Kunst"),
    ]
    scheme = read_scheme([concept("Physik") | {"id": "720", "uri": "discipline:720"}])
    assert scheme is not None
    assert scheme.entries[0].address == ""  # that is another code

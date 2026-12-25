"""The list of a field and the groups, changed in the editor of the set."""

import json
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.metadata.definition import Label, SetDefinition, parse_definition
from harvester.metadata.vocabulary import Entry
from metadata.test_skos import TREE
from ui.conftest import text_of
from ui.source_data import HTMX
from ui.test_sets import add_set, edit, form_in, service_of, text
from ui.test_sources import german, go

SHOWN = {"shown": "-"}


def key_of(app: FastAPI, list_id: int) -> str:
    return service_of(app).get_vocabulary(list_id).vocabulary.key


def add_list_of(app: FastAPI, *words: str) -> tuple[int, str]:
    entries = [Entry(value=one, label=Label(de=one)) for one in words]
    list_id = service_of(app).create_vocabulary(Label(de="Farben", en="Colours"), entries)
    return list_id, key_of(app, list_id)


def entries_of(app: FastAPI, list_id: int) -> tuple[Entry, ...]:
    return service_of(app).get_vocabulary(list_id).vocabulary.entries


def values(app: FastAPI, list_id: int) -> list[str]:
    return [one.value for one in entries_of(app, list_id)]


def definition(app: FastAPI, set_id: int) -> SetDefinition:
    return service_of(app).get_set(set_id).definition


@pytest.fixture
def colours(app: FastAPI) -> tuple[int, int]:
    """A set with a field that has a list of its own: their ids."""
    list_id, key = add_list_of(app, "Rot", "Grün", "Blau")
    set_id = add_set(app, text("a", type="vocabulary", vocabulary=key), text("b"))
    return set_id, list_id


def path_of(set_id: int, what: str = "", at: str = "-/a") -> str:
    return f"/metadata/sets/{set_id}/list{what}?{urlencode({'at': at})}"


def rows(client: TestClient, set_id: int, **query: Any) -> dict[str, Any]:
    page = client.get(f"/metadata/sets/{set_id}/list", params={"at": "-/a"} | query, headers=HTMX)
    assert page.status_code == 200
    return form_in(page.text, "/list?at")


def test_the_values_are_changed_at_the_field(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    page = ben.get(f"/metadata/sets/{set_id}?at=-/a").text
    assert "Colours (3)" in text_of(page)
    form = form_in(page, "/list?at")
    assert form["label"] == ["Rot", "Grün", "Blau"]
    form["label"][1] = "Hellgrün"
    form["synonyms"][1] = "Lindgrün\r\n\r\nMint"
    answer = ben.post(path_of(set_id), data=form, headers=HTMX)
    assert "Saved." in answer.text
    assert "<html" not in answer.text
    green = entries_of(app, list_id)[1]
    # What pages have already keeps its meaning: only the name is new.
    assert green.value == "Grün"
    assert green.label.get("en") == "Hellgrün"
    assert green.synonyms == ("Lindgrün", "Mint")
    # A button saves what is typed, too.
    form = rows(ben, set_id)
    form["label"][0] = "Dunkelrot"
    ben.post(path_of(set_id), data=form | {"down": "Rot"}, headers=HTMX)
    assert values(app, list_id) == ["Grün", "Rot", "Blau"]
    assert entries_of(app, list_id)[1].label.get("en") == "Dunkelrot"
    ben.post(path_of(set_id), data=rows(ben, set_id) | {"up": "Blau"}, headers=HTMX)
    assert values(app, list_id) == ["Grün", "Blau", "Rot"]


def test_a_removed_value_comes_back(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    # Also without a script.
    answer = ben.post(path_of(set_id), data=rows(ben, set_id) | {"remove": "Grün"})
    assert answer.status_code == 200
    assert values(app, list_id) == ["Rot", "Blau"]
    assert "The entry is deleted." in text_of(answer.text)
    undo = answer.text.partition('class="list-undo"')[0].rpartition("<form")[0]
    form = form_in(answer.text[len(undo) :], "/list?at") | {"undo": "yes"}
    ben.post(path_of(set_id), data=form)
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]
    for broken in ("", "{}", '{"number": -1, "entry": {}}', '{"number": 0, "entry": 3}'):
        answer = ben.post(path_of(set_id), data={"undo": "yes", "undo_entry": broken})
        assert answer.status_code < 500
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]


def test_mistakes_in_the_values_stay_there(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    form = rows(ben, set_id)
    form["label"][0] = ""
    form["label"][2] = "Himmelblau"
    page = ben.post(path_of(set_id), data=form, headers=HTMX).text
    assert "Give the entry a name." in text_of(page)
    assert form_in(page, "/list?at")["label"] == ["", "Grün", "Himmelblau"]
    form["label"][0], form["value"][0] = "Rot", "Blau"
    page = ben.post(path_of(set_id), data=form, headers=HTMX).text
    assert "already in the list" in text_of(page)
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]


def test_a_value_that_somebody_else_has_changed(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    mine, other = rows(ben, set_id), rows(ben, set_id)
    other["label"][0] = "Weinrot"
    ben.post(path_of(set_id), data=other, headers=HTMX)
    mine["label"][2] = "Himmelblau"  # another one: both changes count
    assert "Saved." in ben.post(path_of(set_id), data=mine, headers=HTMX).text
    assert [one.label.get("en") for one in entries_of(app, list_id)][::2] == [
        "Weinrot",
        "Himmelblau",
    ]
    mine["label"][0] = "Rosa"
    page = ben.post(path_of(set_id), data=mine, headers=HTMX).text
    assert "Somebody has changed this entry" in text_of(page)
    assert form_in(page, "/list?at")["label"][0] == "Rosa"


def test_more_values(app: FastAPI, ben: TestClient, colours: tuple[int, int]) -> None:
    set_id, list_id = colours

    def add(content: tuple[str, bytes] = ("", b""), **form: str) -> str:
        path = path_of(set_id, "/upload")
        return text_of(ben.post(path, data=form, files={"file": content}, headers=HTMX).text)

    assert "1 entry taken. 1 was already there." in add(text="Rot\nGelb")
    assert values(app, list_id)[-1] == "Gelb"
    assert "levels" in add(("subjects.json", json.dumps(TREE).encode()))
    assert len(values(app, list_id)) == 7
    assert "3 entries taken." in add(text=json.dumps(TREE), replace="on")
    assert len(values(app, list_id)) == 3
    assert "choose a file" in add()
    assert "cannot be read" in add(text="{nonsense")
    assert len(values(app, list_id)) == 3


def test_a_list_of_others_becomes_an_own_copy(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    key = key_of(app, list_id)
    other = parse_definition({"fields": [text("x", type="vocabulary", vocabulary=key)]})
    service_of(app).create(other, "Schule", "", 1)
    page = ben.get(path_of(set_id), headers=HTMX).text
    assert "These sets use the list, too: Schule." in text_of(page)
    _, form = edit(ben, set_id, "-/a")
    page = ben.post(path_of(set_id, "/copy"), data={"page": "1"}, headers=HTMX).text
    new = definition(app, set_id).fields[0].vocabulary
    assert new not in (None, key)
    assert "use the list, too" not in page
    assert page.count("hx-swap-oob") == 3
    # The form beside it, with what is typed there, can still be saved: it knows of the copy.
    copied = page[page.index('id="field-seen"') :]
    form["seen"] = [copied.partition('value="')[2].partition('"')[0]]
    form |= {"vocabulary": [new], "label_en": ["Colour"]}
    ben.post(f"/metadata/sets/{set_id}/field?at=-/a", data=form)
    assert definition(app, set_id).fields[0].label.en == "Colour"
    ben.post(path_of(set_id), data=rows(ben, set_id) | {"remove": "Rot"}, headers=HTMX)
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]


def test_a_list_of_the_package_is_not_changed(app: FastAPI, ben: TestClient) -> None:
    set_id = service_of(app).copy(2, "Mine", 1)
    at = "-/ccm:taxonid"
    page = ben.get(path_of(set_id, at=at), headers=HTMX).text
    assert "belongs to the templates" in text_of(page)
    assert 'id="list-form"' not in page
    assert ben.post(path_of(set_id, at=at), data={"remove": "x"}).status_code == 403
    go(ben, ben.post(path_of(set_id, "/copy", at)))
    page = ben.get(path_of(set_id, at=at), headers=HTMX).text
    assert 'id="list-form"' in page


def test_a_long_list_has_pages_and_a_search(app: FastAPI, ben: TestClient) -> None:
    list_id, key = add_list_of(app, *(f"Wort {number}" for number in range(60)))
    set_id = add_set(app, text("a", type="vocabulary", vocabulary=key))
    form = rows(ben, set_id)
    assert len(form["label"]) == 25
    # Going on saves what is typed.
    form["label"][3] = "Anders"
    page = ben.post(path_of(set_id), data=form | {"go": "3"}, headers=HTMX).text
    assert "Page 3 of 3" in text_of(page)
    assert entries_of(app, list_id)[3].label.get("en") == "Anders"
    assert rows(ben, set_id, text="anders")["old"] == ["Wort 3"]
    answer = ben.get(path_of(set_id) + "&text=Wort+5&page=1")
    page = go(ben, answer)
    assert form_in(page, "/list?at")["label"][0] == "Wort 5"


def test_a_field_with_a_new_list(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    form = {"label_en": "Season", "type": "vocabulary", "vocabulary": "+new"}
    path = f"/metadata/sets/{set_id}/field?in=-"
    page = go(ben, ben.post(path, data=form | {"new_values": "Spring\r\nSummer, warm\r\n"}))
    assert "Season (2)" in text_of(page)
    field = definition(app, set_id).fields[1]
    [found] = [
        one.vocabulary
        for one in service_of(app).list_vocabularies()
        if one.vocabulary.key == field.vocabulary
    ]
    assert [one.value for one in found.entries] == ["Spring", "Summer, warm"]
    # Without values it is empty, and they are added below.
    page = go(ben, ben.post(path, data=form | {"label_en": "Weather"}))
    assert "Weather (0)" in text_of(page)
    lists = len(service_of(app).list_vocabularies())
    answer = ben.post(path, data=form | {"new_values": "{nonsense"})
    assert answer.status_code == 422
    assert "new_values" in answer.text
    # Nothing is left behind by a field that could not be saved.
    assert ben.post(path, data=form | {"label_en": ""}).status_code == 422
    assert len(service_of(app).list_vocabularies()) == lists


def test_a_field_that_is_gone(app: FastAPI, ben: TestClient, colours: tuple[int, int]) -> None:
    set_id, _ = colours
    for what, at in (("", "-/b"), ("/copy", "-/gone"), ("/upload", "gone")):
        address = path_of(set_id, what, at)
        files = {"file": ("", b"")} if what == "/upload" else None
        page = ben.post(address, data={"text": "x"}, files=files, headers=HTMX)
        assert "no longer" in text_of(page.text), what
        assert ben.post(address, data={"text": "x"}, files=files).status_code == 409


# Groups


def group_names(app: FastAPI, set_id: int) -> list[str]:
    return [one.label.get("en") for one in definition(app, set_id).groups]


def test_groups(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"))
    path = f"/metadata/sets/{set_id}/groups"

    def click(**form: str) -> str:
        return str(ben.post(path, data=SHOWN | {"at": "-/a"} | form, headers=HTMX).text)

    page = click(add="yes", new_group="Time & place")
    assert "Time & place change" in text_of(page)
    assert "No field in this group yet." in text_of(page)
    [group] = definition(app, set_id).groups
    # The form beside the list can choose the new group.
    assert f'<option value="{group.id}"' in page[page.index('id="field-group"') :]
    click(put="-/a", group=group.id)
    click(put="-/b", group="+new", new_group="People")
    assert definition(app, set_id).fields[0].group == group.id
    assert group_names(app, set_id) == ["Time & place", "People"]
    people = definition(app, set_id).groups[1].id
    click(up=people)
    assert group_names(app, set_id) == ["People", "Time & place"]
    click(rename=people, group_en="Persons", group_de="Leute")
    assert definition(app, set_id).groups[0].label == Label(de="Leute", en="Persons")
    page = click(remove=people)
    assert group_names(app, set_id) == ["Time & place"]
    assert [one.group for one in definition(app, set_id).fields] == [group.id, ""]
    assert "Give the group a name." in text_of(click(add="yes", new_group=" "))
    assert "at most 300 characters" in text_of(click(rename=group.id, group_en="x" * 301))
    assert "no longer" in text_of(click(put="-/b", group="gone"))
    assert "no longer" in text_of(click(put="-/gone", group=""))


def test_groups_without_a_script(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    path = f"/metadata/sets/{set_id}/groups"
    form = {"at": "-/a", "chosen": "yes", "put": "-/a", "group": "+new"}
    answer = ben.post(path, data=SHOWN | form | {"new_group": "Ort"})
    assert answer.headers["location"].endswith("#field---a")
    page = go(ben, answer)
    assert page.count('id="field-group"') == 1
    assert "Ort change" in text_of(page)
    answer = ben.post(path, data=SHOWN | form | {"new_group": ""})
    assert answer.status_code == 422


def test_a_group_and_the_form_of_its_field(app: FastAPI, ben: TestClient) -> None:
    """What happens to the group at the left does not stop the form at the right, nor does the
    form undo it."""
    set_id = add_set(app, text("a"))
    address, form = edit(ben, set_id, "-/a")
    put = {"put": "-/a", "group": "+new", "new_group": "Ort"}
    ben.post(f"/metadata/sets/{set_id}/groups", data=SHOWN | put, headers=HTMX)
    ben.post(address, data=form | {"label_en": "Place"})
    field = definition(app, set_id).fields[0]
    assert (field.label.en, field.group) == ("Place", definition(app, set_id).groups[0].id)


def test_examples_of_a_field(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    address, form = edit(ben, set_id, "-/a")
    ben.post(address, data=form | {"examples": "Rom\r\n\r\nWien, 1900\r\n"})
    assert definition(app, set_id).fields[0].examples == ("Rom", "Wien, 1900")
    ben = german(app, ben)
    address, form = edit(ben, set_id, "-/a")
    answer = ben.post(address, data=form | {"examples": "\n".join(map(str, range(11)))})
    assert "Höchstens 10 Beispiele." in text_of(answer.text)
    answer = ben.post(address, data=form | {"examples": "x" * 301})
    assert "höchstens 300 Zeichen" in text_of(answer.text)

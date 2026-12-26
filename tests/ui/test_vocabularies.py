"""The lists of values: new ones, their entries, and what a template brings."""

import json
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.metadata.definition import Label, parse_definition
from harvester.metadata.service import read_entries
from harvester.metadata.vocabulary import Entry, Vocabulary, vocabulary_problems
from harvester.ui.routes_vocabularies import joined
from metadata.test_skos import TREE
from ui.conftest import error_at, sheet_of, text_of
from ui.test_sets import form_in, service_of
from ui.test_sources import german, go


def add(app: FastAPI, *words: str) -> int:
    entries = [Entry(value=one, label=Label(de=one)) for one in words]
    return service_of(app).create_vocabulary(Label(de="Farben", en="Colours"), entries)


def vocabulary(app: FastAPI, list_id: int) -> Vocabulary:
    return service_of(app).get_vocabulary(list_id).vocabulary


def values(app: FastAPI, list_id: int) -> list[str]:
    return [one.value for one in vocabulary(app, list_id).entries]


def subjects(app: FastAPI) -> int:
    lists = service_of(app).list_vocabularies()
    return next(one.id for one in lists if one.vocabulary.key == "wlo:taxonid")


def send(client: TestClient, path: str, file: tuple[str, bytes] = ("", b""), **form: str) -> Any:
    return client.post(path, data=form, files={"file": file})


def seen(client: TestClient, path: str) -> str:
    mark = form_in(client.get(path).text, "/upload")["seen"][0]
    assert isinstance(mark, str)
    return mark


def remove_entry(client: TestClient, path: str) -> Any:
    """With yes to the question."""
    return client.post(path, data=form_in(client.post(path).text, "/entry/remove"))


def test_the_lists(app: FastAPI, ben: TestClient) -> None:
    add(app, "Rot")
    words = text_of(ben.get("/metadata/lists").text)
    assert "Own lists Name Entries Used by Colours 1 entry no set yet" in words
    words = text_of(ben.get("/metadata/lists?text=Subject").text)
    assert "Subject 69 entries WLO Basic, WLO Basic with extensions" in words
    words = text_of(german(app, ben).get("/metadata/lists?text=Fach").text)
    assert "Fach 69 Einträge WLO Basis, WLO Basis mit Erweiterungen" in words


def test_the_lists_of_the_package_are_found_by_name(app: FastAPI, ben: TestClient) -> None:
    add(app, "Rot")
    count = sum(one.builtin for one in service_of(app).list_vocabularies())
    assert count > 50
    page = ben.get("/metadata/lists").text
    assert page.count('scope="row"') == 25 + 1  # and the own one
    assert f"{count} lists" in text_of(page)
    assert sheet_of(page) == (1, -(-count // 25))
    assert ben.get("/metadata/lists?page=9").text.count('scope="row"') == (count % 25 or 25) + 1

    found = ben.get("/metadata/lists?text=SUBJ").text
    assert "Subject 69 entries" in text_of(found)
    assert found.count('scope="row"') < 6
    assert "Colours" in text_of(found)  # the own ones are few
    assert 'href="/metadata/lists#builtin"' in found  # to all of them
    assert "No list fits." in text_of(ben.get("/metadata/lists?text=xyz").text)
    assert "&lt;b&gt;" in ben.get("/metadata/lists?text=<b>").text

    chosen = ben.get("/metadata/lists?rows=50&text=e")
    assert chosen.headers["location"] == "/metadata/lists?text=e"
    assert ben.get("/metadata/lists").text.count('scope="row"') == 50 + 1


def test_search_and_pages(app: FastAPI, ben: TestClient) -> None:
    path = f"/metadata/lists/{subjects(app)}"
    page = ben.get(path).text
    assert page.count('scope="row"') == 25
    assert sheet_of(page) == (1, 3)
    assert ben.get(f"{path}?page=3").text.count('scope="row"') == 19
    assert ben.get(f"{path}?page=99").text.count('scope="row"') == 19
    found = ben.get(f"{path}?text=MATHE").text
    assert "Mathematics" in text_of(found)
    assert found.count('scope="row"') < 5
    assert "No entry fits." in text_of(ben.get(f"{path}?text=xyz").text)


def test_a_list_of_a_template_is_copied(app: FastAPI, ben: TestClient) -> None:
    list_id = subjects(app)
    base = f"/metadata/lists/{list_id}"
    assert "Add entry" not in text_of(ben.get(base).text)
    for path in ("settings", "entry", "upload"):
        assert ben.get(f"{base}/{path}").status_code == 403
    assert ben.post(f"{base}/entry", data={"label_de": "x"}).status_code == 403
    assert ben.post(f"{base}/remove", data={"sure": "yes"}).status_code == 403
    page = go(ben, ben.post(f"{base}/copy"))
    assert "Subject (copy)" in text_of(page)
    assert "Add entry" in text_of(page)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Rot\nBlau\n\n", ["Rot", "Blau"]),
        ("Methode, Konzept\nBild", ["Methode, Konzept", "Bild"]),
        ("value\tlabel_de\nr\tRot\nb\tBlau", ["r", "b"]),
        ("r;Rot\nb;Blau", ["r", "b"]),
    ],
)
def test_pasted_entries(app: FastAPI, ben: TestClient, text: str, expected: list[str]) -> None:
    answer = send(ben, "/metadata/lists/upload", name="Neu", text=text, closed="no")
    go(ben, answer)
    list_id = int(answer.headers["location"].split("/")[-1].split("?")[0])
    assert values(app, list_id) == expected
    assert vocabulary(app, list_id).name == Label(en="Neu")
    assert not vocabulary(app, list_id).closed


def test_files_of_entries(app: FastAPI, ben: TestClient) -> None:
    table = ("Farben.csv", b"Wert;Deutsch;Englisch\nr;Rot;Red\n")
    page = go(ben, send(ben, "/metadata/lists/upload", table))
    assert "Farben" in text_of(page)
    assert "Red" in text_of(page)
    exported = ben.get(f"/metadata/lists/{add(app, 'Rot')}/file")
    assert "Colours.json" in exported.headers["content-disposition"]
    page = go(ben, send(ben, "/metadata/lists/upload", ("x.json", exported.content)))
    assert "Colours" in text_of(page)


@pytest.mark.parametrize(
    ("form", "file", "field", "message"),
    [
        ({"name": "x"}, ("", b""), "text", "Füge Einträge ein"),
        ({"name": "x", "text": "a"}, ("a.txt", b"b"), "text", "nicht beides"),
        ({"text": "a"}, ("", b""), "name", "Gib einen Namen ein"),
        ({"name": "x" * 301, "text": "a"}, ("", b""), "name", "zu lang"),
        ({"name": "x"}, ("a.pdf", b"b"), "file", "Art von Datei"),
        ({"name": "x"}, ("a.json", b"{"), "file", "nicht lesen"),
        ({"name": "x", "text": "a\nA"}, ("", b""), "text", "Eintrag 2, Wert"),
        ({}, ("a.json", b'[{"value": 1}]'), "file", "Eintrag 1"),
    ],
)
def test_lists_that_do_not_work(
    app: FastAPI,
    ben: TestClient,
    form: dict[str, str],
    file: tuple[str, bytes],
    field: str,
    message: str,
) -> None:
    before = len(service_of(app).list_vocabularies())
    answer = send(german(app, ben), "/metadata/lists/upload", file, **form)
    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    assert len(service_of(app).list_vocabularies()) == before


def test_lists_of_skohub(app: FastAPI, ben: TestClient) -> None:
    """As a file or pasted, with the name, the other words and the order that they have there."""
    content = json.dumps(TREE)
    for form, file in (({}, ("subjects.json", content.encode())), ({"text": content}, ("", b""))):
        page = go(ben, send(ben, "/metadata/lists/upload", file, **form))
        assert "The list had levels." in text_of(page)
        found = service_of(app).list_vocabularies()
        new = max(found, key=lambda one: one.id)
        assert new.vocabulary.name == Label(de="Fächer", en="Subjects")
        assert [one.label.de for one in new.vocabulary.entries] == ["Physik", "Optik", "Kunst"]
    list_id = add(app, "Rot")
    mark = seen(ben, f"/metadata/lists/{list_id}/upload")
    path = f"/metadata/lists/{list_id}/upload"
    page = go(ben, send(ben, path, text=content, how="add", seen=mark))
    assert "3 entries taken." in text_of(page)
    assert "The list had levels." in text_of(page)


def test_more_entries(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot", "Blau")
    path = f"/metadata/lists/{list_id}/upload"
    assert "They stay" in text_of(ben.get(path).text)
    page = go(ben, send(ben, path, text="rot\nGrün\nGelb\ngrün", how="add"))
    assert "2 entries taken. 2 were already there." in text_of(page)
    assert values(app, list_id) == ["Rot", "Blau", "Grün", "Gelb"]
    go(ben, send(ben, path, ("a.txt", b"Lila"), how="replace", seen=seen(ben, path)))
    assert values(app, list_id) == ["Lila"]
    assert send(ben, path, text="x", how="").status_code == 422
    too_many = "\n".join(map(str, range(5000)))
    answer = send(german(app, ben), path, text=too_many, how="add")
    assert "Einträge: Das sind zu viele." in error_at(answer.text, "text")


def test_entries_of_somebody_else_are_not_replaced_unseen(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot", "Blau")
    path = f"/metadata/lists/{list_id}/upload"
    mine = seen(ben, path)
    assert "The 2 old entries go." in text_of(ben.get(path).text)
    ben.post(f"/metadata/lists/{list_id}/entry", data={"label_de": "Gelb"})

    answer = send(german(app, ben), path, text="Lila\nGrau", how="replace", seen=mine)
    assert answer.status_code == 409
    words = text_of(answer.text)
    assert "Jemand hat diese Liste inzwischen geändert. Jetzt hat sie 3 Einträge." in words
    assert "Lila\nGrau" in answer.text
    assert values(app, list_id) == ["Rot", "Blau", "Gelb"]
    again = form_in(answer.text, "/upload")["seen"][0]
    assert send(ben, path, text="Lila", how="replace", seen="").status_code == 409
    assert send(ben, path, text="Lila", how="add", seen=mine).status_code == 303
    assert send(ben, path, text="Lila", how="replace", seen=again).status_code == 409
    go(ben, send(ben, path, text="Lila", how="replace", seen=seen(ben, path)))
    assert values(app, list_id) == ["Lila"]


@pytest.mark.parametrize("how", ["add", "replace"])
def test_a_file_without_entries_changes_nothing(app: FastAPI, ben: TestClient, how: str) -> None:
    list_id = add(app, "Rot")
    path = f"/metadata/lists/{list_id}/upload"
    answer = send(german(app, ben), path, ("a.json", b"[]"), how=how, seen=seen(ben, path))
    assert answer.status_code == 422
    assert error_at(answer.text, "file") == "Darin steht kein Eintrag."
    assert values(app, list_id) == ["Rot"]


def test_an_entry(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot", "Blau")
    base = f"/metadata/lists/{list_id}"
    page = go(ben, ben.post(f"{base}/entry", data={"label_de": "Grün", "synonyms": "Lime\n\nLime"}))
    assert "Grün Lime Grün" in text_of(page)
    path = f"{base}/entry?value=Rot"
    form = form_in(ben.get(path).text, "entry?value=Rot")
    go(ben, ben.post(path, data=form | {"label_en": "Red", "value": "https://a.example/r"}))
    assert vocabulary(app, list_id).entries[0].label == Label(de="Rot", en="Red")
    assert values(app, list_id) == ["https://a.example/r", "Blau", "Grün"]

    for data, field, message in (
        ({}, "label_de", "Give the entry a name"),
        ({"label_de": "blau"}, "label_de", "already in the list"),
        ({"label_de": "x", "value": "Blau"}, "value", "already in the list"),
    ):
        answer = ben.post(f"{base}/entry", data=data)
        assert answer.status_code == 422
        assert message in error_at(answer.text, field)
    answer = ben.post(f"{base}/entry", data={"label_de": "x", "synonyms": "y" * 501})
    assert "Other words: The text is too long." in text_of(answer.text)

    remove = f"{base}/entry/remove?value=Blau&text=a&page=1"
    asked = ben.post(remove)
    assert "Delete Blau?" in text_of(asked.text)
    page = go(ben, ben.post(remove, data=form_in(asked.text, "/entry/remove?value=Blau")))
    assert "The entry is deleted." in text_of(page)
    assert values(app, list_id) == ["https://a.example/r", "Grün"]
    assert ben.post(remove, data={"sure": "yes"}).status_code == 303
    assert ben.get(f"{base}/entry?value=Blau").status_code == 303


def test_an_entry_with_an_extension_stays(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot", "Blau")
    label = {"de": "X"}
    service_of(app).create(
        parse_definition(
            {
                "fields": [
                    {"key": "c", "label": label, "type": "vocabulary"}
                    | {"vocabulary": vocabulary(app, list_id).key}
                ],
                "extensions": [{"key": "e", "label": label, "type_value": "Rot"}],
                "type_field": "c",
            }
        ),
        "Mein Set",
        "",
        1,
    )
    base = f"/metadata/lists/{list_id}"
    path = f"{base}/entry?value=Rot"
    form = form_in(ben.get(path).text, "entry?value=Rot")
    for answer in (
        ben.post(path, data=form | {"value": "Red"}),
        remove_entry(ben, f"{base}/entry/remove?value=Rot"),
        send(ben, f"{base}/upload", text="Blau", how="replace", seen=seen(ben, f"{base}/upload")),
    ):
        assert answer.status_code == 409
        assert "chooses an extension in a set: Mein Set." in text_of(answer.text)
    assert values(app, list_id) == ["Rot", "Blau"]
    assert ben.post(path, data=form | {"label_en": "Red"}).status_code == 303


def test_an_entry_that_somebody_else_has_changed(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot", "Blau")
    path = f"/metadata/lists/{list_id}/entry?value=Rot"
    mine = form_in(ben.get(path).text, "entry?value=Rot")
    ben.post(path, data=mine | {"label_en": "Red"})
    ben.post(f"/metadata/lists/{list_id}/entry", data={"label_de": "Grün"})

    answer = ben.post(path, data=mine | {"label_en": "Crimson"})
    assert answer.status_code == 409
    assert "Name in English Red" in text_of(answer.text)
    assert 'value="Crimson"' in answer.text
    again = form_in(answer.text, "entry?value=Rot")
    assert ben.post(path, data=again).status_code == 303
    assert vocabulary(app, list_id).entries[0].label.en == "Crimson"
    assert values(app, list_id) == ["Rot", "Blau", "Grün"]

    remove = path.replace("entry?", "entry/remove?")
    old = form_in(ben.post(remove).text, "/entry/remove")
    ben.post(path, data=form_in(ben.get(path).text, "entry?value=Rot") | {"label_en": "Scarlet"})
    asked = ben.post(remove, data=old)
    assert asked.status_code == 409
    assert "changed in the meantime" in text_of(asked.text)
    assert remove_entry(ben, remove).status_code == 303
    answer = ben.post(path, data=again)
    assert answer.status_code == 409
    assert "deleted this entry in the meantime" in text_of(answer.text)
    ben.post(f"/metadata/lists/{list_id}/entry", data=form_in(answer.text, "/entry"))
    assert values(app, list_id) == ["Blau", "Grün", "Rot"]


def test_the_settings_and_the_end(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot")
    base = f"/metadata/lists/{list_id}"
    page = ben.get(f"{base}/settings").text
    form = {"seen": form_in(page, "/settings")["seen"][0], "name_de": "Töne", "closed": "no"}
    assert "Other values, too" in text_of(go(ben, ben.post(f"{base}/settings", data=form)))
    answer = ben.post(f"{base}/settings", data=form)
    assert answer.status_code == 409
    assert "Now it is: “Töne”, Other values, too." in text_of(answer.text)
    form["seen"] = form_in(answer.text, "/settings")["seen"][0]
    answer = ben.post(f"{base}/settings", data=form | {"name_de": ""})
    assert error_at(answer.text, "name_de") == "Enter a name."

    key = vocabulary(app, list_id).key
    field = {"key": "a", "label": {"de": "A"}, "type": "vocabulary", "vocabulary": key}
    set_id = service_of(app).create(parse_definition({"fields": [field]}), "Kunst", "", 1)
    answer = ben.post(f"{base}/remove", data={"sure": "yes"})
    assert answer.status_code == 409
    assert "while a set uses it: Kunst" in text_of(answer.text)
    service_of(app).remove(set_id, 1)
    assert "Delete Töne?" in text_of(ben.post(f"{base}/remove").text)
    page = go(ben, ben.post(f"{base}/remove", data={"sure": "yes"}))
    assert "The list is deleted." in text_of(page)


def test_the_uri_of_an_entry(app: FastAPI, ben: TestClient) -> None:
    uri = "https://a.example/colours/of/the/rainbow/and/of/some/other/things/red"
    list_id = add(app, "Rot", "Blau")
    base = f"/metadata/lists/{list_id}"
    path = f"{base}/entry?value=Rot"
    form = form_in(ben.get(path).text, "entry?value=Rot")
    answer = ben.post(path, data=form | {"uri": "a.example"})
    assert answer.status_code == 422
    assert "begins with http://" in error_at(answer.text, "uri")
    page = go(ben, ben.post(path, data=form | {"uri": uri}))
    assert vocabulary(app, list_id).entries[0].uri == uri
    assert f'<a class="uri" href="{uri}" title="{uri}"' in page
    assert "a.example/…/of/some/other/things/red" in text_of(page)
    assert "Value in the file" in text_of(page)
    # Somebody who has the older page hears of it.
    assert ben.post(path, data=form | {"label_en": "Red"}).status_code == 409

    # A new one with nothing else has it as its value, and then one input is enough.
    go(ben, ben.post(f"{base}/entry", data={"label_de": "Grün", "uri": f"{uri}2"}))
    assert values(app, list_id) == ["Rot", "Blau", f"{uri}2"]
    path = f"{base}/entry?{urlencode({'value': f'{uri}2'})}"
    form = form_in(ben.get(path).text, "entry?value=https")
    assert (form["value"], form["uri"]) == ([""], [f"{uri}2"])
    answer = ben.post(path, data=form | {"uri": "green"})
    assert "begins with http://" in error_at(answer.text, "uri")
    page = go(ben, ben.post(path, data=form | {"uri": f"{uri}3"}))
    assert "Pages that have the old value keep it until they are computed again." in text_of(page)
    assert values(app, list_id) == ["Rot", "Blau", f"{uri}3"]
    page = go(ben, send(ben, f"{base}/upload", text=f"Blau | {uri}4", how="add"))
    assert "1 entry has a URI now." in text_of(page)
    assert vocabulary(app, list_id).entries[1].uri == f"{uri}4"


URI = "https://a.example/"


def entry(value: str, word: str, uri: str = "") -> Entry:
    return Entry(value=value, label=Label(de=word), uri=uri)


def lines(text: str) -> list[Entry]:
    return read_entries("a.txt", text.encode())


def shown(entries: Any) -> list[tuple[str, str, str]]:
    return [(one.label.de, one.value, one.uri) for one in entries]


M = entry("m", "Mathematik")


@pytest.mark.parametrize(
    ("old", "text", "expected", "counted"),
    [
        ([M], f"Mathematik | {URI}1", [("Mathematik", "m", f"{URI}1")], {"mapped": 1}),
        # A corrected address takes the place of the old one.
        (
            [entry("m", "Mathematik", f"{URI}1")],
            f"Mathematik | {URI}2",
            [("Mathematik", "m", f"{URI}2")],
            {"corrected": 1},
        ),
        (
            [entry(f"{URI}1", "Mathematik")],
            f"Mathematik | {URI}2",
            [("Mathematik", f"{URI}2", "")],
            {"corrected": 1, "values": 1},
        ),
        # The same address is the same thing, whatever it is called.
        (
            [entry("m", "Mathematik", f"{URI}1")],
            f"Mathe | {URI}1",
            [("Mathematik", "m", f"{URI}1")],
            {"known": 1},
        ),
        ([M], "Mathematik", [("Mathematik", "m", "")], {"known": 1}),
        # Two things with one name are two things.
        (
            [entry(f"{URI}1", "Bank")],
            f"Bank | {URI}1\nBank | {URI}2",
            [("Bank", f"{URI}1", ""), ("Bank", f"{URI}2", "")],
            {"known": 1, "added": 1},
        ),
        (
            [entry("a", "Bank"), entry("b", "Bank")],
            f"Bank | {URI}1",
            [("Bank", "a", ""), ("Bank", "b", ""), ("Bank", f"{URI}1", "")],
            {"added": 1},
        ),
        # Not one that another entry has as its value.
        (
            [entry(f"{URI}1", "Musik"), entry(f"{URI}2", "Kunst")],
            f"Kunst | {URI}1",
            [("Musik", f"{URI}1", ""), ("Kunst", f"{URI}2", "")],
            {"known": 1},
        ),
        ([], f"Rot\nRot | {URI}1", [("Rot", "Rot", f"{URI}1")], {"added": 1, "mapped": 1}),
    ],
)
def test_the_same_lines_twice(
    old: list[Entry], text: str, expected: list[tuple[str, str, str]], counted: dict[str, int]
) -> None:
    found, counts = joined(old, lines(text))
    assert shown(found) == expected
    assert {name: count for name, count in counts.items() if count} == counted
    again, counts = joined(found, lines(text))
    assert shown(again) == expected
    assert counts["added"] == counts["mapped"] == counts["corrected"] == 0
    assert not list(
        vocabulary_problems(Vocabulary(key="v", name=Label(de="V"), entries=tuple(found)))
    )


def test_a_corrected_uri_is_said(app: FastAPI, ben: TestClient) -> None:
    list_id = service_of(app).create_vocabulary(Label(de="Fächer"), [M])
    base = f"/metadata/lists/{list_id}"
    for text, said in (
        (f"Mathematik | {URI}1", "1 entry has a URI now."),
        (f"Mathematik | {URI}1", "1 was already there."),
        (f"Mathematik | {URI}2", "1 entry has another URI now."),
    ):
        page = text_of(go(ben, send(ben, f"{base}/upload", text=text, how="add")))
        assert said in page
        assert "taken" not in page or "0 entries taken. 1 was" in page
    assert shown(vocabulary(app, list_id).entries) == [("Mathematik", "m", f"{URI}2")]


def test_a_bad_line_is_said_with_its_number(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot")
    text = f"Gelb | {URI}y\nBlau; hell | a.example/b"
    answer = send(ben, f"/metadata/lists/{list_id}/upload", text=text, how="add")
    assert answer.status_code == 422
    said = error_at(answer.text, "text")
    assert "Line 2, URI: This is no web address." in said
    assert "Compare your file" not in said
    assert values(app, list_id) == ["Rot"]


def test_a_table_with_ids_changes_no_value_that_records_have(app: FastAPI, ben: TestClient) -> None:
    """Until now such a table gave the URIs as the values."""
    old = [entry(f"{URI}r", "Rot"), entry(f"{URI}b", "Blau")]
    list_id = service_of(app).create_vocabulary(Label(de="Farben"), old)
    base = f"/metadata/lists/{list_id}"
    table = ("f.csv", f"id;label;uri\n1;Rot;{URI}r\n2;Blau;{URI}b\n3;Gelb;{URI}y".encode())
    wanted = [("Rot", f"{URI}r", ""), ("Blau", f"{URI}b", ""), ("Gelb", "3", f"{URI}y")]
    page = go(ben, send(ben, f"{base}/upload", table, how="add"))
    assert "1 entry taken. 2 were already there." in text_of(page)
    assert shown(vocabulary(app, list_id).entries) == wanted
    page = go(
        ben, send(ben, f"{base}/upload", table, how="replace", seen=seen(ben, base + "/upload"))
    )
    assert "2 entries keep their URI as the value" in text_of(page)
    assert shown(vocabulary(app, list_id).entries) == wanted
    # A value that is called so is wanted.
    named = ("f.csv", f"value;label;uri\n1;Rot;{URI}r".encode())
    go(ben, send(ben, f"{base}/upload", named, how="replace", seen=seen(ben, base + "/upload")))
    assert shown(vocabulary(app, list_id).entries) == [("Rot", "1", f"{URI}r")]


def test_an_entry_with_a_uri_gets_a_code(app: FastAPI, ben: TestClient) -> None:
    list_id = service_of(app).create_vocabulary(Label(de="F"), [entry(f"{URI}g", "Grün")])
    path = f"/metadata/lists/{list_id}/entry?{urlencode({'value': f'{URI}g'})}"
    page = ben.get(path).text
    assert "Value in the file" in text_of(page)
    page = go(ben, ben.post(path, data=form_in(page, "entry?value=") | {"value": "g"}))
    assert shown(vocabulary(app, list_id).entries) == [("Grün", "g", f"{URI}g")]
    assert "Pages that have the old value keep it" in text_of(page)


def test_two_entries_with_one_uri(app: FastAPI, ben: TestClient) -> None:
    list_id = service_of(app).create_vocabulary(
        Label(de="F"), [entry("g", "Grün", f"{URI}g"), entry("b", "Blau")]
    )
    base = f"/metadata/lists/{list_id}"
    assert "have the same URI" not in text_of(ben.get(base).text)
    form = form_in(ben.get(f"{base}/entry?value=b").text, "entry?value=b")
    page = go(ben, ben.post(f"{base}/entry?value=b", data=form | {"uri": f"{URI}g/"}))
    assert "These entries have the same URI: Grün, Blau." in text_of(page)


def test_bars_without_addresses_are_said(app: FastAPI, ben: TestClient) -> None:
    list_id = add(app, "Rot")
    path, lines = (
        f"/metadata/lists/{list_id}/upload",
        "Gelb | a.example/y\nBlau | http//a.example/b",
    )
    assert "no web address" in text_of(go(ben, send(ben, path, text=lines, how="add")))
    assert "no web address" not in text_of(go(ben, send(ben, path, text="Grün", how="add")))
    page = go(ben, send(ben, "/metadata/lists/upload", text=lines, name="Farben", closed="yes"))
    assert "no web address" in text_of(page)

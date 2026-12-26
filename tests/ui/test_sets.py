"""The metadata sets: their list, the fields of one, the form of a field."""

import html
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlencode

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.db import Database
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.metadata.errors import SetChangedError
from harvester.metadata.service import TEMPLATES, MetadataService, SetView
from harvester.sources.models import Source
from harvester.ui.i18n import CATALOGUES
from speed import cost_of
from ui.conftest import error_at, sheet_of, text_of
from ui.source_data import HTMX, add_list
from ui.test_sources import KIND, german, go, multipart

LABEL = {"de": "Feld", "en": "Field"}
YES = {"sure": "yes"}
FULL = 3  # the id of the template with extensions


def service_of(app: FastAPI) -> MetadataService:
    service = app.state.metadata
    assert isinstance(service, MetadataService)
    return service


def text(key: str, **more: Any) -> dict[str, Any]:
    return {"key": key, "label": {"de": key.upper()}, "type": "text"} | more


def add_set(app: FastAPI, *fields: dict[str, Any], **more: Any) -> int:
    definition = parse_definition({"fields": list(fields)} | more)
    return service_of(app).create(definition, "Rezepte", "", 1)


def keys(app: FastAPI, set_id: int) -> list[str]:
    return [one.key for one in service_of(app).get_set(set_id).definition.fields]


def form_in(page: str, action: str) -> dict[str, Any]:
    """What a browser would send with the first form that has this in its action."""
    found = re.search(
        rf'<form[^>]*action="[^"]*{re.escape(action)}[^"]*"[^>]*>(.*?)</form>', page, re.S
    )
    assert found, action
    values: dict[str, Any] = {}

    def add(name: str, value: str) -> None:
        values.setdefault(name, []).append(html.unescape(value))

    for tag in re.findall(r"<input[^>]*>", found[1]):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and ('type="checkbox"' not in tag or " checked" in tag):
            add(name[1], value[1] if value else "")
    for name_, body in re.findall(
        r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', found[1], re.S
    ):
        chosen = re.search(r'value="([^"]*)" selected', body)
        add(name_, (chosen or re.search(r'value="([^"]*)"', body) or [""] * 2)[1])
    for name_, body in re.findall(
        r'<textarea[^>]*name="([^"]*)"[^>]*>(.*?)</textarea>', found[1], re.S
    ):
        add(name_, body)
    return values


def edit(client: TestClient, set_id: int, at: str) -> tuple[str, dict[str, Any]]:
    """The address of a field and its form as it is."""
    path = f"/metadata/sets/{set_id}/field?at={at}"
    page = client.get(f"/metadata/sets/{set_id}?at={at}")
    assert page.status_code == 200
    return path, form_in(page.text, f"field?{urlencode({'at': at})}")


def remove(client: TestClient, path: str) -> Any:
    """Remove the field, with yes to the question."""
    path = path.replace("field?", "field/remove?")
    return client.post(path, data=form_in(client.post(path).text, "/field/remove") | YES)


def use(app: FastAPI, database: Database, name: str, set_id: int, **settings: Any) -> None:
    """Add a list that uses the set."""
    source_id = add_list(app, ["https://a.example/1"], name)
    with database.write() as session:
        source = session.get_one(Source, source_id)
        source.metadata_set_id = set_id
        for key, value in settings.items():
            setattr(source, key, value)


# The list


def row_of(page: str, set_id: int) -> str:
    """What the table says about one set."""
    found = re.search(rf'<tr[^>]*id="set-{set_id}".*?</tr>', page, re.S)
    assert found
    return found[0]


def test_one_table_of_all_sets(app: FastAPI, ben: TestClient) -> None:
    add_list(app, ["https://a.example/1"], "My list")
    mine = add_set(app, text("a"), text("b"))
    page = ben.get("/metadata").text
    assert re.search(r'href="/metadata" aria-current="page"', page)
    assert page.count("<table") == 1
    assert [int(one) for one in re.findall(r'<tr[^>]*id="set-(\d+)"', page)] == [mine, 1, 2, 3]
    own, shipped = text_of(row_of(page, mine)), text_of(row_of(page, 2))
    assert "2 fields" in own
    assert all(word in own for word in ("Edit", "Copy", "Delete"))
    assert "Template" not in own
    assert all(word in shipped for word in ("WLO Basic", "Template", " fields"))
    assert all(word in shipped for word in ("Edit", "Copy"))
    assert "Delete" not in shipped
    assert "Takes only what a page says about itself" in text_of(row_of(page, 1))
    assert "10 extensions" in text_of(row_of(page, 3))
    assert 'href="/metadata/new"' in page
    words = text_of(german(app, ben).get("/metadata").text)
    assert words.count("Bearbeiten") == 4
    assert "Übernimmt nur, was eine Seite selbst angibt" in words


def test_many_own_sets(app: FastAPI, ben: TestClient) -> None:
    for number in range(30):
        service_of(app).create(SetDefinition(), f"Set {number:02}", "", 1)
    page = ben.get("/metadata").text
    assert len(re.findall(r"Set \d\d</a>", page)) == 25
    assert sheet_of(page) == (1, 2)
    assert "Page data only" not in text_of(page)
    page = ben.get("/metadata?page=2").text
    assert len(re.findall(r"Set \d\d</a>", page)) == 5
    assert "Page data only" in text_of(page)


def test_editing_a_template_makes_one_copy(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    """Whoever does it again gets the copy that is there, and can still have another one."""
    page = go(ben, ben.post("/metadata/sets/2/edit"))
    words = text_of(page)
    assert 'value="WLO Basic (copy)"' in page
    assert "This is your own copy now. The template stays as it is." in words
    assert 'id="field-form"' in page  # open at once
    again = german(app, ben).post("/metadata/sets/2/edit")
    page = go(ben, again)
    assert "You already have a copy of this template" in text_of(page)
    assert len(service_of(app).list_sets()) == 4
    go(ben, ben.post("/metadata/sets/2/copy"))
    assert len(service_of(app).list_sets()) == 5
    # Somebody else gets an own one, and a set of one's own is opened as it is.
    go(anna, anna.post("/metadata/sets/2/edit"))
    assert len(service_of(app).list_sets()) == 6
    answer = ben.post("/metadata/sets/4/edit")
    assert answer.headers["location"] == "/metadata/sets/4"
    # One with another name is something of its own by now.
    for view in service_of(app).list_sets():
        if not view.builtin_key:
            name = f"Mine {view.id}"
            service_of(app).save(view.id, view.definition, name, "", expected_edits=view.edits)
    ben.post("/metadata/sets/2/edit")
    assert len(service_of(app).list_sets()) == 7


def test_the_names_of_the_templates_are_those_of_the_database(app: FastAPI) -> None:
    """So the pages can translate a name that they get without its key."""
    for view in service_of(app).list_sets():
        assert CATALOGUES["de"][f"set_template.{view.builtin_key}.name"] == view.name
        assert f"set_template.{view.builtin_key}.text" in CATALOGUES["de"]
    assert len(TEMPLATES) == 3


def test_a_copy_can_be_changed_at_once(app: FastAPI, ben: TestClient) -> None:
    page = go(ben, ben.post("/metadata/sets/2/copy"))
    assert 'value="WLO Basic (copy)"' in page
    assert "This is your copy" in text_of(page)
    again = german(app, ben).post("/metadata/sets/2/copy")
    go(ben, again)
    go(ben, ben.post("/metadata/sets/2/copy"))
    names = [one.name for one in service_of(app).list_sets() if not one.builtin_key]
    assert names == ["WLO Basic (copy 2)", "WLO Basic (copy)", "WLO Basis (Kopie)"]


def test_a_new_empty_set(app: FastAPI, ben: TestClient) -> None:
    answer = german(app, ben).post("/metadata/new", data={"name": " "})
    assert answer.status_code == 422
    assert error_at(answer.text, "name") == "Gib einen Namen ein."
    page = go(ben, ben.post("/metadata/new", data={"name": "<Recipes>", "description": "Good"}))
    assert "&lt;Recipes&gt;" in page
    assert "There is no field here yet." in text_of(page)
    answer = ben.post("/metadata/new", data={"name": "<Recipes>"})
    assert "already has this name" in error_at(answer.text, "name")


def test_a_template_is_read_only(app: FastAPI, ben: TestClient) -> None:
    page = ben.get("/metadata/sets/2").text
    assert 'role="checkbox"' not in page
    assert 'name="type"' not in page
    page = ben.get("/metadata/sets/2?at=-/ccm:taxonid").text
    assert "<textarea" not in page
    assert "Choice from a list" in text_of(page)
    assert "Subject (" in text_of(page)  # its list, to read
    assert 'class="entry-words"' in page
    assert "French" in text_of(page)
    for answer in (
        ben.post("/metadata/sets/2/fields", data={"shown": "-", "off": "-/ccm:taxonid"}),
        ben.post("/metadata/sets/2/field?in=-", data={"label_de": "x", "type": "text"}),
        ben.post("/metadata/sets/2/settings", data={"name": "x"}),
        ben.post("/metadata/sets/2/remove", data={"sure": "yes"}),
        ben.post("/metadata/sets/2/field/remove?at=-/ccm:taxonid", data={"sure": "yes"}),
        ben.post("/metadata/sets/2/groups", data={"shown": "-", "add": "yes", "new_group": "x"}),
        ben.post("/metadata/sets/2/list?at=-/ccm:taxonid", data={"page": "1"}),
        ben.post("/metadata/sets/2/list/copy?at=-/ccm:taxonid"),
    ):
        assert answer.status_code == 403
        assert "Copy it, and you can change the copy" in text_of(answer.text)
    assert service_of(app).get_set(2).version == 1


@pytest.mark.parametrize(
    "path", ["/metadata/sets/99", "/metadata/sets/99/field?at=-/a", "/metadata/lists/999"]
)
def test_what_does_not_exist(ben: TestClient, path: str) -> None:
    assert ben.get(path).status_code == 404


# Files


def test_a_set_goes_to_a_file_and_back(app: FastAPI, ben: TestClient) -> None:
    answer = ben.get("/metadata/sets/2/file")
    assert "attachment" in answer.headers["content-disposition"]
    assert unquote(answer.headers["content-disposition"]).endswith("WLO Basic.json")
    page = go(ben, ben.post("/metadata/upload", files={"file": ("a.json", answer.content)}))
    assert "with all of its lists" in text_of(page)
    assert keys(app, 4) == keys(app, 2)


def test_foreign_files(app: FastAPI, ben: TestClient) -> None:
    compare = " Vergleiche deine Datei mit einer, die du hier gespeichert hast."

    def send(content: bytes) -> str:
        answer = german(app, ben).post("/metadata/upload", files={"file": ("a.json", content)})
        assert answer.status_code == 422
        return error_at(answer.text, "file")

    def with_fields(*fields: dict[str, Any], **more: Any) -> bytes:
        head = {"format": "harvester-metadata-set", "version": 1, "name": "X"}
        return json.dumps(head | {"definition": {"fields": fields} | more}).encode()

    assert "nicht lesen" in send(b"\x00")
    assert "Art von Datei" in send(b'{"a": 1}')
    assert send(with_fields(text("a"), text("a", type="magic"))) == (
        "Feld 2, Art des Werts: Hier wird etwas anderes erwartet." + compare
    )
    unknown = text("b", type="vocabulary", vocabulary="none")
    assert send(with_fields(text("a"), unknown)) == (
        "Feld 2, Auswahlliste: Das gibt es hier nicht. Prüfe die Schreibweise." + compare
    )
    extension = {"key": "e", "label": LABEL, "by_llm": False, "fields": [text("a")]}
    assert send(with_fields(text("a"), extensions=[extension])) == (
        "Erweiterung 1, Feld 1, Name in der Datei: Das gibt es schon einmal." + compare
    )
    assert "noch mehr Fehler" in send(with_fields(*[text("a", type="x")] * 9))
    assert send(with_fields(text("a", **{"<b>": 1}))) == (
        # As text: the helper has unescaped it.
        "Feld 1, <b>: Das gibt es hier nicht. Prüfe die Schreibweise." + compare
    )
    assert len(service_of(app).list_sets()) == 3
    answer = ben.post("/metadata/upload", data={"x": ""}, files={"file": ("", b"")})
    assert "Choose a file first." in error_at(answer.text, "file")


def test_the_limits_of_an_upload(ben: TestClient) -> None:
    lists = ("/metadata/lists/upload", "/metadata/lists/7/upload")
    for path in (*lists, "/metadata/sets/7/list/upload?at=-/a"):
        assert ben.post(path, content=multipart(5_000_000), headers=KIND).status_code != 413
        answer = ben.post(path, content=multipart(5_100_000), headers=KIND)
        assert answer.status_code == 413
        assert "at most 5 MB" in text_of(answer.text)
    # The whole export of the schemata editor is not compressed.
    path = "/metadata/upload"
    assert ben.post(path, content=multipart(20_000_000), headers=KIND).status_code != 413
    answer = ben.post(path, content=multipart(20_200_000), headers=KIND)
    assert answer.status_code == 413
    assert "at most 20 MB" in text_of(answer.text)
    assert ben.post("/metadata/new", content=multipart(70_000), headers=KIND).status_code == 413


# The fields


def test_fields_are_switched_and_moved(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"), text("c"))
    base = f"/metadata/sets/{set_id}"

    def click(name: str, at: str) -> Any:
        return ben.post(f"{base}/fields", data={"shown": "-", name: at})

    answer = click("off", "-/b")
    assert answer.headers["location"] == f"{base}#field---b"
    page = ben.get(base).text
    assert re.search(r'aria-checked="false" id="field---b-tick"', page)
    assert 'id="field---a-up"' not in page
    assert 'id="field---c-down"' not in page
    click("on", "-/b")
    assert service_of(app).get_set(set_id).definition.fields[1].active
    click("down", "-/a")
    assert keys(app, set_id) == ["b", "a", "c"]
    click("up", "-/c")
    assert keys(app, set_id) == ["b", "c", "a"]
    assert click("up", "").status_code == 422


def test_the_buttons_in_the_open_page(app: FastAPI, ben: TestClient) -> None:
    """htmx gets the fields alone, also when one has just gone."""
    set_id = add_set(app, text("a"), text("b"))
    path = f"/metadata/sets/{set_id}/fields"
    part = ben.post(path, data={"shown": "-", "off": "-/a"}, headers=HTMX)
    assert part.status_code == 200
    assert "<html" not in part.text
    assert 'aria-checked="false" id="field---a-tick"' in part.text

    part = ben.post(path, data={"shown": "-", "off": "-/gone"}, headers=HTMX)
    assert part.status_code == 200
    assert "no longer in the set" in text_of(part.text)
    whole = ben.post(path, data={"shown": "-", "off": "-/gone"})
    assert whole.status_code == 409
    assert "no longer in the set" in text_of(whole.text)
    part = ben.post(path, data={"shown": "event", "off": "event/x"}, headers=HTMX)
    assert 'id="field---b-tick"' in part.text


def test_a_group_that_is_off_is_folded(app: FastAPI, ben: TestClient) -> None:
    groups = [{"id": one, "label": {"de": one.upper()}} for one in ("one", "two")]
    fields = (
        text("a", group="one"),
        text("b", group="two", active=False),
        text("c", group="two", active=False),
    )
    set_id = add_set(app, *fields, groups=groups)
    base = f"/metadata/sets/{set_id}"
    page = ben.get(base).text
    assert page.count('class="fold') == 1
    fold = page[page.index('<details class="fold') :].partition("</ul>")[0]
    assert text_of(fold).startswith("TWO 2 fields, all off")
    assert 'id="field---b-tick"' in fold
    assert " open>" not in fold.partition("<summary")[0]

    def click(**button: str) -> str:
        answer = ben.post(f"{base}/fields", data={"shown": "-"} | button, headers=HTMX)
        return str(answer.text)

    # One that is on is seen. The last one that is switched off does not vanish under the hand.
    assert 'class="fold' not in click(on="-/b")
    assert re.search(r'<details class="fold[^>]* open>', click(off="-/b"))
    # Without a script the address leads to the field, and a browser opens what it is in.
    answer = ben.post(f"{base}/fields", data={"shown": "-", "down": "-/b"})
    assert answer.headers["location"].endswith("#field---b")


def test_fields_without_a_group_are_not_folded(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a", active=False))
    assert 'class="fold' not in ben.get(f"/metadata/sets/{set_id}").text


def test_one_extension_is_open_at_a_time(app: FastAPI, ben: TestClient) -> None:
    page = ben.get(f"/metadata/sets/{FULL}").text
    assert page.count('aria-expanded="false"') == 10
    assert "schema:doorTime" not in page
    set_id = service_of(app).copy(FULL, "Mine", 1)
    page = ben.get(f"/metadata/sets/{set_id}?open=event").text
    assert page.count('aria-expanded="true"') == 1
    assert 'id="field-event-schema:doorTime-tick"' in page
    assert "fits. " in text_of(page)
    assert "“Content type”" in text_of(page)

    click = {"shown": "event", "off": "event/schema:doorTime"}
    answer = ben.post(f"/metadata/sets/{set_id}/fields", data=click)
    assert "?open=event#field-event-schema" in answer.headers["location"]
    remove = f"/metadata/sets/{set_id}/extension/remove"
    asked = ben.post(remove, data={"key": "event", "sure": ""})
    assert "Remove the extension “Event”?" in text_of(asked.text)
    go(ben, ben.post(remove, data=form_in(asked.text, "extension/remove")))
    definition = service_of(app).get_set(set_id).definition
    assert "event" not in [one.key for one in definition.extensions]


def test_a_new_field(app: FastAPI, ben: TestClient) -> None:
    """A name and a type are enough. Then it is open for the rest."""
    set_id = add_set(app, text("a"))
    base = f"/metadata/sets/{set_id}"
    quick = form_in(ben.get(base).text, "field?in=-")
    assert quick["origin"] == ["import", "fixed", "page", "selector", "llm"]
    answer = ben.post(
        f"{base}/field?in=-", data=quick | {"label_en": "Cooking (time)", "type": "integer"}
    )
    assert "?at=-%2Fcooking_time" in answer.headers["location"]
    page = go(ben, answer)
    assert "Added." in text_of(page)
    form = form_in(page, "field?at=-%2Fcooking_time")
    assert (form["label_en"], form["type"]) == (["Cooking (time)"], ["integer"])

    form |= {
        "group": "+new",
        "new_group": "Cooking",
        "required": "on",
        "origin": ["page", "", "import", "", ""],
    }
    form |= {"page_source": ["description", ""], "max_length": "7"}
    answer = ben.post(f"{base}/field?at=-/cooking_time", data=form)
    assert "?at=-%2Fcooking_time" in answer.headers["location"]  # it stays open
    page = go(ben, answer)
    assert "Saved." in text_of(page)
    assert "Cooking" in text_of(page)
    definition = service_of(app).get_set(set_id).definition
    field = definition.fields[1]
    assert (field.key, field.type, field.required) == ("cooking_time", "integer", True)
    assert field.origins == ("page", "import")
    assert field.page_sources == ("description",)
    assert field.max_length is None  # numbers have none
    assert (field.group, definition.groups[0].label.en) == ("cooking", "Cooking")


def test_mistakes_in_the_row_for_a_new_field(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    path = f"/metadata/sets/{set_id}/field?in=-"
    client = german(app, ben)
    form = form_in(client.get(f"/metadata/sets/{set_id}").text, "field?in=-")
    answer = client.post(path, data=form | {"label_de": " "})
    assert answer.status_code == 422
    assert "Gib dem Feld einen Namen" in error_at(answer.text, "add---label")
    answer = client.post(path, data=form | {"label_de": "Fach", "type": "vocabulary"})
    assert "Wähle eine Liste" in error_at(answer.text, "add---vocabulary")
    assert 'value="Fach"' in answer.text
    assert keys(app, set_id) == ["a"]


@pytest.mark.parametrize(
    ("change", "field", "message"),
    [
        ({"label_de": "", "label_en": ""}, "label_de", "Gib dem Feld einen Namen"),
        ({"type": "vocabulary"}, "vocabulary", "Wähle eine Liste"),
        ({"type": "vocabulary", "vocabulary": "x"}, "vocabulary", "gibt es nicht mehr"),
        ({"type": "magic"}, "type", "was für ein Wert"),
        ({"key": "b"}, "key", "schon ein anderes Feld"),
        ({"key": "ä b"}, "key", "Umlaute"),
        ({"pattern": "("}, "pattern", "einen Fehler"),
        ({"pattern": "(?=a)a"}, "pattern", "nicht möglich"),
        ({"max_length": "viel"}, "max_length", "Gib eine Zahl ein"),
        ({"instruction_en": "x" * 4001}, "instruction_en", "höchstens 4.000"),
        ({"origin": ["page", "page"]}, "origin-1", "nur einmal"),
        ({"group": "+new", "new_group": " "}, "new_group", "Gib der Gruppe einen Namen"),
        ({"group": "+new", "new_group": "x" * 301}, "new_group", "höchstens 300 Zeichen"),
    ],
)
def test_mistakes_in_a_field(
    app: FastAPI, ben: TestClient, change: dict[str, Any], field: str, message: str
) -> None:
    set_id = add_set(app, text("a"), text("b"))
    client = german(app, ben)
    path, form = edit(client, set_id, "-/a")
    answer = client.post(path, data=form | {"label_de": "Neu", "instruction_de": "bleibt"} | change)
    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    assert "bleibt</textarea>" in answer.text
    assert service_of(app).get_set(set_id).version == 1


def test_a_field_saved_unchanged_stays_the_same(app: FastAPI, ben: TestClient) -> None:
    """No setting gets lost on the way through the form."""
    set_id = service_of(app).copy(FULL, "Mine", 1)
    before = service_of(app).get_set(set_id)
    for at in ("-/cclom:title", "-/ccm:oeh_extendedType", "event/schema:location/address"):
        path, form = edit(ben, set_id, at)
        assert ben.post(path, data=form).status_code == 303
    after = service_of(app).get_set(set_id)
    assert after.definition == before.definition
    assert after.version == before.version


def test_the_field_that_chooses_the_extension(app: FastAPI, ben: TestClient) -> None:
    set_id = service_of(app).copy(FULL, "Mine", 1)
    path, form = edit(ben, set_id, "-/ccm:oeh_extendedType")
    assert f"/field/remove?{urlencode({'at': '-/ccm:oeh_extendedType'})}" not in go(
        ben, ben.get(path)
    )
    answer = ben.post(path, data=form | {"type": "text"})
    assert answer.status_code == 422
    assert "decides which extension" in text_of(answer.text)
    answer = remove(ben, path)
    assert answer.status_code == 422
    assert ben.post(path, data=form | {"key": "kind"}).status_code == 303
    assert service_of(app).get_set(set_id).definition.type_field == "kind"


def test_a_field_with_parts(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app)
    base = f"/metadata/sets/{set_id}/field"
    page = go(ben, ben.post(f"{base}?in=-", data={"label_en": "Place", "type": "object"}))
    assert "Single details" in text_of(page)
    new = ben.get(f"/metadata/sets/{set_id}?at=-/place").text
    part = ben.get(f"/metadata/sets/{set_id}?at=-/place/name").text
    assert "Where does the value come from?" in text_of(new)
    assert "Where does the value come from?" not in text_of(part)
    go(ben, ben.post(f"{base}?in=-/place", data={"label_en": "Town", "type": "text"}))
    answer = ben.post(
        f"/metadata/sets/{set_id}/fields", data={"shown": "-/place", "up": "-/place/town"}
    )
    assert "?at=-%2Fplace&part=parts#field---place-town" in answer.headers["location"]
    (place,) = service_of(app).get_set(set_id).definition.fields
    assert [one.key for one in place.fields] == ["town", "name"]

    # Two levels of parts, not three.
    ben.post(f"{base}?in=-/place", data={"label_en": "Geo", "type": "object"})
    assert 'value="object"' in part
    deepest = ben.get(f"/metadata/sets/{set_id}?at=-/place/geo/name").text
    pane = deepest.partition('id="field-form"')[2]
    assert 'value="object"' not in pane
    answer = remove(ben, f"{base}?at=-/place/geo/name")
    assert answer.status_code == 422
    assert "One detail has to stay" in text_of(answer.text)

    path, form = edit(ben, set_id, "-/place")
    ben.post(path, data=form | {"type": "text"})
    assert service_of(app).get_set(set_id).definition.fields[0].fields == ()


def test_a_field_is_removed_after_a_question(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"))
    path = f"/metadata/sets/{set_id}/field/remove?at=-/a"
    asked = german(app, ben).post(path)
    assert "A löschen?" in text_of(asked.text)
    assert keys(app, set_id) == ["a", "b"]
    page = go(ben, ben.post(path, data=form_in(asked.text, "field/remove?at=-%2Fa")))
    assert "The field is deleted." in text_of(page)
    assert keys(app, set_id) == ["b"]
    assert ben.post(path, data={"sure": "yes"}).status_code == 409


def test_a_field_that_changes_before_it_is_removed(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"))
    path, form = edit(ben, set_id, "-/a")
    old = form_in(go(ben, ben.get(path)), "field/remove?at=-%2Fa")
    ben.post(path, data=form | {"label_en": "New name"})
    asked = ben.post(path.replace("field?", "field/remove?"), data=old | {"sure": "yes"})
    assert asked.status_code == 409
    assert "changed in the meantime" in text_of(asked.text)
    assert keys(app, set_id) == ["a", "b"]
    again = form_in(asked.text, "field/remove?at=-%2Fa")
    assert ben.post(path.replace("field?", "field/remove?"), data=again).status_code == 303
    assert keys(app, set_id) == ["b"]


def test_an_extension_is_removed_after_a_question(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    set_id = service_of(app).copy(FULL, "Mine", 1)
    use(app, database, "My list", set_id, extension="event")
    page = f"/metadata/sets/{set_id}?open=event"
    path = f"/metadata/sets/{set_id}/extension/remove"
    shown = ben.get(page).text
    old = form_in(shown, "/extension/remove")
    assert "These sources use it: My list." in html.unescape(shown)
    field = f"/metadata/sets/{set_id}/fields"
    ben.post(field, data={"shown": "event", "on": "event/schema:location"})
    ben.post(field, data={"shown": "event", "off": "event/schema:location"})
    asked = ben.post(path, data=old | {"sure": "yes"})
    assert asked.status_code == 409
    words = text_of(asked.text)
    assert "changed in the meantime" in words
    assert "These sources use it: My list." in words
    assert "template" not in words.split("Remove", 1)[1]
    assert ben.post(path, data=form_in(asked.text, "/extension/remove")).status_code == 303
    extensions = service_of(app).get_set(set_id).definition.extensions
    assert "event" not in [one.key for one in extensions]


def test_a_field_names_the_sources_that_fill_it(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    set_id = add_set(app, text("a"), text("b"))
    use(app, database, "My list", set_id, import_map={"Titel": "a"})
    path = f"/metadata/sets/{set_id}/field?at=-/a"
    words = text_of(go(ben, ben.get(path)))
    assert "These sources fill it: My list." in words
    assert "fill it" not in text_of(go(ben, ben.get(path.replace("/a", "/b"))))
    asked = german(app, ben).post(path.replace("field?", "field/remove?"))
    assert "Diese Quellen füllen es: My list." in text_of(asked.text)


def test_line_breaks_stay_as_they_were(app: FastAPI, ben: TestClient) -> None:
    """A browser sends CR and LF."""
    set_id = add_set(app, text("a", instruction={"de": "eins\nzwei"}))
    path, form = edit(ben, set_id, "-/a")
    form["instruction_de"] = ["eins\r\nzwei"]
    assert ben.post(path, data=form).status_code == 303
    assert service_of(app).get_set(set_id).version == 1


@pytest.mark.xdist_group("measured")
def test_the_largest_template_is_fast(app: FastAPI, ben: TestClient) -> None:
    set_id = service_of(app).copy(FULL, "Mine", 1)
    data = {"shown": "-", "off": "-/cclom:title"}
    calls: list[Callable[[], Any]] = [
        lambda: ben.get(f"/metadata/sets/{set_id}?open=event"),
        lambda: ben.get(f"/metadata/sets/{set_id}?at=-/cclom:title"),
        lambda: ben.post(f"/metadata/sets/{set_id}/fields", data=data, headers=HTMX),
    ]
    for call in calls:
        assert call().status_code == 200
        cost = cost_of(call, 1)
        print(f"{cost:.2f} s")
        assert cost < 1


# Two people


def test_the_parts_change_below_the_open_form(app: FastAPI, ben: TestClient) -> None:
    parts = [text("x"), text("y")]
    set_id = add_set(app, {"key": "a", "label": LABEL, "type": "object", "fields": parts})
    path, mine = edit(ben, set_id, "-/a")
    base = f"/metadata/sets/{set_id}/fields"
    for data in ({"up": "-/a/y"}, {"off": "-/a/x"}):
        assert ben.post(base, data=data | {"shown": "-/a"}, headers=HTMX).status_code == 200
    ben.post(base, data={"shown": "-", "off": "-/a"})  # by somebody else; the form has no tick
    assert ben.post(path, data=mine | {"label_de": "Meins"}).status_code == 303
    (field,) = service_of(app).get_set(set_id).definition.fields
    assert (field.label.de, field.active) == ("Meins", False)
    assert [(one.key, one.active) for one in field.fields] == [("y", True), ("x", False)]

    # Another type would drop the parts, so they count then.
    path, mine = edit(ben, set_id, "-/a")
    ben.post(f"/metadata/sets/{set_id}/field?in=-/a", data={"label_en": "Z", "type": "text"})
    answer = ben.post(path, data=mine | {"type": "text"})
    assert answer.status_code == 409
    assert "The single details Y, X, Z" in text_of(answer.text)
    again = form_in(answer.text, "field?at=-%2Fa")
    assert ben.post(path, data=again).status_code == 303
    assert service_of(app).get_set(set_id).definition.fields[0].fields == ()


def test_a_field_that_somebody_else_has_changed(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"))
    path, mine = edit(ben, set_id, "-/a")
    _, theirs = edit(ben, set_id, "-/a")
    ben.post(path, data=theirs | {"label_de": "Ihres", "required": "on"})

    answer = german(app, ben).post(path, data=mine | {"label_de": "Meins"})

    assert answer.status_code == 409
    words = text_of(answer.text)
    assert "Jemand hat dieses Feld geändert" in words
    assert "So ist es jetzt gespeichert Name auf Deutsch Ihres Pflichtfeld Ja" in words
    assert 'value="Meins"' in answer.text
    again = form_in(answer.text, "field?at=-%2Fa")
    assert ben.post(path, data=again).status_code == 303
    field = service_of(app).get_set(set_id).definition.fields[0]
    assert (field.label.de, field.required) == ("Meins", False)


def test_changes_of_other_fields_stay(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b"))
    path, mine = edit(ben, set_id, "-/a")
    ben.post(f"/metadata/sets/{set_id}/fields", data={"shown": "-", "off": "-/b"})
    assert ben.post(path, data=mine | {"label_de": "Meins"}).status_code == 303
    first, second = service_of(app).get_set(set_id).definition.fields
    assert (first.label.de, second.active) == ("Meins", False)

    path, mine = edit(ben, set_id, "-/a")
    remove(ben, path)
    answer = ben.post(path, data=mine)
    assert answer.status_code == 409
    assert "no longer in the set" in text_of(answer.text)


def test_somebody_saves_in_the_same_moment(
    app: FastAPI, ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_id = add_set(app, text("a"), text("b"))
    save: Callable[..., int] = MetadataService.save
    others = iter([True, False])

    def slow(self: MetadataService, id_: int, *args: Any, **more: Any) -> int:
        if next(others):
            view: SetView = self.get_set(id_)
            fields = (view.definition.fields[1],)
            changed = view.definition.model_copy(
                update={"fields": (*fields, view.definition.fields[0])}
            )
            save(self, id_, changed, "Other", "", expected_edits=view.edits)
        return save(self, id_, *args, **more)

    monkeypatch.setattr(MetadataService, "save", slow)
    ben.post(f"/metadata/sets/{set_id}/fields", data={"shown": "-", "off": "-/a"})
    view = service_of(app).get_set(set_id)
    assert (view.name, [one.key for one in view.definition.fields]) == ("Other", ["b", "a"])
    assert not view.definition.fields[1].active

    def never(*_: Any, **__: Any) -> int:
        raise SetChangedError

    monkeypatch.setattr(MetadataService, "save", never)
    answer = ben.post(f"/metadata/sets/{set_id}/fields", data={"shown": "-", "off": "-/a"})
    assert answer.status_code == 503


# Its name and its end


def test_the_name_and_the_end(app: FastAPI, ben: TestClient, database: Database) -> None:
    set_id = add_set(app)
    base = f"/metadata/sets/{set_id}"
    form = form_in(ben.get(base).text, "/settings")
    page = go(ben, ben.post(f"{base}/settings", data=form | {"name": "Kochen"}))
    assert 'value="Kochen"' in page
    answer = ben.post(f"{base}/settings", data=form | {"name": "Backen"})
    assert answer.status_code == 409
    assert "now called “Kochen”" in text_of(answer.text)
    assert 'value="Backen"' in answer.text

    source_id = add_list(app, ["https://a.example/1"], "My list")
    with database.write() as session:
        source = session.get(Source, source_id)
        assert source
        source.metadata_set_id = set_id
    assert "Used by: My list." in text_of(ben.get(base).text)
    answer = ben.post(f"{base}/remove", data={"sure": "yes"})
    assert answer.status_code == 409
    words = text_of(answer.text)
    assert "“Kochen” is still in use" in words
    assert "They keep it" in words
    assert f'<a href="/sources/{source_id}/metadata">My list</a>' in answer.text
    asked = ben.post(f"{base}/remove")  # nothing to say yes to
    assert (asked.status_code, "sure" in asked.text) == (200, False)
    with database.write() as session:
        source = session.get(Source, source_id)
        assert source
        source.metadata_set_id = None
    asked = ben.post(f"{base}/remove")
    assert "Delete Kochen?" in text_of(asked.text)
    assert "The set is deleted." in text_of(
        go(ben, ben.post(f"{base}/remove", data={"sure": "yes"}))
    )
    assert len(service_of(app).list_sets()) == 3


# The set for new sources, and hidden templates


def test_an_admin_chooses_the_set_for_new_sources(
    app: FastAPI, anna: TestClient, ben: TestClient
) -> None:
    mine = add_set(app, text("a"))
    page = anna.get("/metadata").text
    assert "Default for new sources" in text_of(row_of(page, 2))
    assert "Use as the default" not in text_of(row_of(page, 2))
    assert page.count("Use as the default for new sources") == 3
    answer = anna.post(f"/metadata/sets/{mine}/default")
    assert answer.headers["location"] == f"/metadata?note=default#set-{mine}"
    page = go(anna, answer)
    assert "New sources get this set now." in text_of(page)
    assert "Default for new sources" in text_of(row_of(page, mine))
    assert "Default for new sources" not in text_of(row_of(page, 2))
    source_id = add_list(app, ["https://a.example/1"])
    assert app.state.sources.get(source_id).metadata_set_id == mine
    assert anna.post("/metadata/sets/99/default").status_code == 404

    # The others see the mark, and no button.
    page = ben.get("/metadata").text
    assert "Default for new sources" in text_of(row_of(page, mine))
    assert "/default" not in page
    assert "/hidden" not in page
    assert ben.post("/metadata/sets/2/default").status_code == 403
    assert ben.post("/metadata/sets/2/hidden", data={"hidden": "yes"}).status_code == 403
    assert service_of(app).get_set(mine).is_default


def test_an_admin_hides_a_template(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    mine = add_set(app, text("a"))
    page = anna.get("/metadata").text
    assert 'action="/metadata/sets/2/hidden"' not in page  # the default
    assert f'action="/metadata/sets/{mine}/hidden"' not in page
    form = form_in(page, "/metadata/sets/3/hidden")
    page = go(anna, anna.post("/metadata/sets/3/hidden", data=form))
    assert "The template is hidden." in text_of(page)
    assert "Hidden" in text_of(row_of(ben.get("/metadata").text, 3))
    page = go(anna, anna.post("/metadata/sets/3/hidden", data=form_in(page, "3/hidden")))
    assert "The template can be chosen again." in text_of(page)
    assert not service_of(app).get_set(3).hidden

    answer = anna.post("/metadata/sets/2/hidden", data={"hidden": "yes"})
    assert answer.status_code == 409
    assert "Choose another default first." in text_of(answer.text)
    assert anna.post(f"/metadata/sets/{mine}/hidden", data={"hidden": "yes"}).status_code == 409
    assert anna.post("/metadata/sets/3/hidden", data={"hidden": "x"}).status_code == 422


def test_the_removal_of_the_default_says_what_takes_its_place(
    app: FastAPI, anna: TestClient
) -> None:
    mine = add_set(app, text("a"))
    path = f"/metadata/sets/{mine}/remove"
    before = form_in(anna.get(f"/metadata/sets/{mine}").text, "/remove")
    assert "They get" not in text_of(anna.post(path, data=before).text)
    service_of(app).make_default(mine)
    said = "They get “Page data only” then."
    page = anna.get(f"/metadata/sets/{mine}").text
    assert said in html.unescape(page.split("data-confirm-text=")[1])
    # Whoever has said yes before it became the default is asked again.
    answer = anna.post(path, data=before | YES)
    assert answer.status_code == 409
    assert said in text_of(answer.text)
    answer = anna.post(path, data=form_in(answer.text, "/remove"))
    assert answer.headers["location"] == "/metadata?note=removed"
    assert service_of(app).get_set(None).is_default


def test_only_admins_delete_the_default(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    """Else anybody could change what all new sources get."""
    mine = add_set(app, text("a"))
    path = f"/metadata/sets/{mine}/remove"
    before = form_in(ben.get(f"/metadata/sets/{mine}").text, "/remove")
    service_of(app).make_default(mine)
    page = ben.get(f"/metadata/sets/{mine}").text
    assert "New sources get this set. Only admins can delete it." in text_of(page)
    assert f"/metadata/sets/{mine}/remove" not in page
    assert f"/metadata/sets/{mine}/remove" not in ben.get("/metadata").text
    for form in (before, before | YES, before | YES | {"default": "yes"}):
        assert ben.post(path, data=form).status_code == 403
    assert service_of(app).get_set(mine).is_default
    assert f"/metadata/sets/{mine}/remove" in anna.get(f"/metadata/sets/{mine}").text


# The two panes


def test_the_list_and_a_field_beside_it(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"), text("b", instruction={"en": "Say B"}))
    base = f"/metadata/sets/{set_id}"
    page = ben.get(base).text
    assert form_in(page, "field?at=-%2Fa")["label_de"] == ["A"]  # the first one
    assert "is-chosen" not in page  # so a phone shows the list
    page = ben.get(f"{base}?at=-/b").text
    assert re.search(r'<li[^>]*id="field---a"', page)
    assert re.search(r'<li[^>]*id="field---b"[^>]*class="[^"]*is-current', page)
    assert "Say B</textarea>" in page
    assert "is-chosen" in page
    answer = ben.get(f"{base}?at=-/gone")
    assert answer.status_code == 409
    assert "no longer in the set" in text_of(answer.text)
    # The addresses from before.
    for old, new in (
        ("/field?at=-/b", "?at=-%2Fb"),
        ("/field?in=-", ""),
        ("/settings", ""),
    ):
        assert ben.get(base + old).headers["location"] == base + new


def test_the_open_extension_stays_open(app: FastAPI, ben: TestClient) -> None:
    set_id = service_of(app).copy(FULL, "Mine", 1)
    base = f"/metadata/sets/{set_id}"
    page = ben.get(f"{base}?at=event/schema:location").text
    assert page.count('aria-expanded="true"') == 1
    page = ben.get(f"{base}?at=-/cclom:title&open=event").text
    assert 'id="field-event-schema:location"' in page
    assert "?at=-%2Fcclom%3Ageneral_description&amp;open=event" in page
    form = form_in(page, "/fields") | {"off": "-/cclom:title"}
    where = ben.post(f"{base}/fields", data=form).headers["location"]
    assert where == f"{base}?at=-%2Fcclom%3Atitle&open=event#field---cclom%3Atitle"


def test_saving_in_the_open_page(app: FastAPI, ben: TestClient) -> None:
    """htmx gets both panes, also with a mistake."""
    set_id = add_set(app, text("a"), text("b"))
    base = f"/metadata/sets/{set_id}"
    path, form = edit(ben, set_id, "-/b")
    part = ben.post(path, data=form | {"label_de": "Neu"}, headers=HTMX)
    assert part.status_code == 200
    assert "<html" not in part.text
    assert "Saved." in text_of(part.text)
    assert 'id="field---a"' in part.text
    assert f'id="view-path" value="{base}?at=-%2Fb"' in part.text
    form = form_in(part.text, "field?at=-%2Fb")
    part = ben.post(path, data=form | {"label_de": "", "label_en": ""}, headers=HTMX)
    assert part.status_code == 200
    assert "Give the field a name" in error_at(part.text, "label_en")
    assert "data-unsaved" in part.text
    part = ben.get(f"{base}?at=-/a", headers=HTMX)
    assert "data-unsaved" not in part.text
    part = ben.get(f"{base}?at=-/gone", headers=HTMX)
    assert part.status_code == 200
    assert "no longer in the set" in text_of(part.text)
    # An extension opens in the list alone, so that the form stays as it is.
    part = ben.get(base, headers=HTMX | {"hx-target": "live-fields"})
    assert 'id="field---a"' in part.text
    assert "field-form" not in part.text

    name = form_in(ben.get(base).text, "/settings")
    part = ben.post(f"{base}/settings", data=name | {"name": "Kochen"}, headers=HTMX)
    assert "<html" not in part.text
    assert "Saved." in text_of(part.text)
    part = ben.post(f"{base}/settings", data=name | {"name": "Backen"}, headers=HTMX)
    assert part.status_code == 200
    assert "now called “Kochen”" in text_of(part.text)
    assert "data-unsaved" in part.text


def test_four_ways_to_a_new_set(app: FastAPI, ben: TestClient, anna: TestClient) -> None:
    service_of(app).hide(3, True)
    page = ben.get("/metadata/new").text
    assert 'action="/metadata/sets/2/copy"' in page
    assert 'action="/metadata/sets/3/copy"' not in page
    assert 'action="/metadata/new"' in page
    assert 'action="/metadata/upload"' in page
    assert 'action="/chats"' not in page  # there is no model
    connect_model(app)
    page = ben.get("/metadata/new").text
    form = form_in(page, "/chats")
    assert form["text"] == ["Create a metadata set for "]
    answer = ben.get("/chats", params={"text": "Create a metadata set for recipes"})
    assert "Create a metadata set for recipes</textarea>" in answer.text


def connect_model(app: FastAPI) -> None:
    profiles = app.state.llm_profiles
    profile = profiles.create(ProfileData("Luna"), "sk-made-up")
    profiles.record_check(
        profile.id, CheckResult(mode="schema", seconds=1, tools="native"), profiles.get(profile.id)
    )


def test_a_source_on_its_way_takes_the_set_at_once(app: FastAPI, ben: TestClient) -> None:
    new = add_list(app, ["https://a.example/1"], "Kitchen")
    set_id = service_of(app).copy(2, "Mine", 1)
    page = ben.get(f"/metadata/sets/{set_id}").text
    link = f"/sources/{new}/metadata?set={set_id}"
    assert f'href="{link}"' in page
    assert "Kitchen" in text_of(page)
    page = ben.get(link).text
    assert re.search(rf'id="set-{set_id}"[^>]* checked', page)
    assert app.state.sources.get(new).metadata_set_id != set_id  # only offered so far
    assert re.search(r'id="set-2"[^>]* checked', ben.get(f"{link}9").text)  # none like that


def keys_of(app: FastAPI, set_id: int) -> list[str]:
    return [one.key for one in service_of(app).get_set(set_id).definition.fields]


def test_a_field_is_copied_moved_and_removed_in_its_row(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a", required=True), text("b"), text("c"))
    base = f"/metadata/sets/{set_id}"
    page = ben.post(f"{base}/fields", data={"shown": "-", "copy": "-/a"}, headers=HTMX).text
    assert "The copy is right below." in text_of(page)
    assert keys_of(app, set_id) == ["a", "a_kopie", "b", "c"]
    copy = service_of(app).get_set(set_id).definition.fields[1]
    assert (copy.label.de, copy.required) == ("A (Kopie)", True)
    move = {"shown": "-", "take": "-/c", "before": "-/a"}
    ben.post(f"{base}/fields", data=move, headers=HTMX)
    assert keys_of(app, set_id) == ["c", "a", "a_kopie", "b"]
    ben.post(f"{base}/fields", data={"shown": "-", "take": "-/c"}, headers=HTMX)
    assert keys_of(app, set_id) == ["a", "a_kopie", "b", "c"]

    # Only the list is new, and says so.
    rows = HTMX | {"hx-target": "live-fields"}
    path, sent = f"{base}/field/remove?at=-/b", form_in(ben.get(base).text, "remove?at=-%2Fb")
    page = ben.post(path, data=sent | YES, headers=rows).text
    assert "The field is deleted." in text_of(page)
    assert 'id="field-form"' not in page
    assert keys_of(app, set_id) == ["a", "a_kopie", "c"]
    assert "no longer" in text_of(ben.post(path, data=sent | YES, headers=rows).text)
    # Somebody has changed it since the page was made.
    path, sent = f"{base}/field/remove?at=-/a", form_in(ben.get(base).text, "remove?at=-%2Fa")
    address, form = edit(ben, set_id, "-/a")
    ben.post(address, data=form | {"label_en": "Other"})
    assert "Delete it once more" in text_of(ben.post(path, data=sent | YES, headers=rows).text)
    # The one that is open: another one is open then.
    sent = form_in(ben.get(base).text, "remove?at=-%2Fa")
    page = ben.post(path, data=sent | YES, headers=HTMX | {"hx-target": "set-editor"}).text
    assert "The field is deleted." in text_of(page)
    assert 'id="field-form"' in page
    assert keys_of(app, set_id) == ["a_kopie", "c"]


def test_a_new_field_in_a_group(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app)
    base = f"/metadata/sets/{set_id}"
    ben.post(f"{base}/groups", data={"shown": "-", "add": "yes", "new_group": "Place"})
    page = ben.get(base).text
    assert "Add field to “Place”" in text_of(page)
    form = form_in(page, "field?in=-") | {"label_en": "Town"}
    ben.post(f"{base}/field?in=-", data=form)
    [field] = service_of(app).get_set(set_id).definition.fields
    assert (field.key, field.group) == ("town", "place")
    page = ben.post(f"{base}/field?in=-", data=form | {"label_en": ""}).text
    assert "Give the field a name" in error_at(page, "add---place-label")


def test_the_copy_of_a_template_shows_the_same_field(app: FastAPI, ben: TestClient) -> None:
    page = ben.get(f"/metadata/sets/{FULL}?at=event/schema:location").text
    assert "This is a template." in text_of(page)
    sent = {"at": "event/schema:location", "open": "event"}
    for note in ("own", "own_again"):
        answer = ben.post(f"/metadata/sets/{FULL}/edit", data=sent)
        assert f"?note={note}&" in answer.headers["location"]
        page = go(ben, answer)
        assert 'id="field-form"' in page
        assert "field?at=event%2Fschema%3Alocation" in page
    answer = ben.post(f"/metadata/sets/{FULL}/edit", data={"at": "-/gone", "open": "gone"})
    assert "at=" not in answer.headers["location"]


@pytest.mark.parametrize(
    ("query", "part"),
    [("", "basis"), ("&part=parts", "parts"), ("&part=list", "basis"), ("&part=x", "basis")],
)
def test_the_parts_of_the_settings(app: FastAPI, ben: TestClient, query: str, part: str) -> None:
    set_id = add_set(app, text("a", type="object", fields=[text("b")]))
    page = ben.get(f"/metadata/sets/{set_id}?at=-/a{query}").text
    assert re.findall(r'id="part-(\w+)"[^>]* checked', page) == [part]


def test_a_new_field_for_a_group_that_is_gone(app: FastAPI, ben: TestClient) -> None:
    """What is typed is in the line for a field without a group."""
    set_id = add_set(app, text("a"))
    base = f"/metadata/sets/{set_id}"
    ben.post(f"{base}/groups", data={"shown": "-", "add": "yes", "new_group": "Place"})
    form = form_in(ben.get(base).text, "field?in=-") | {"group": "place", "label_en": "Town"}
    ben.post(f"{base}/groups", data={"shown": "-", "remove": "place"})
    for headers, status in ((HTMX, 200), ({}, 409)):
        for name in ("Town", "x" * 301):  # also with another mistake
            sent = form | {"label_en": name}
            answer = ben.post(f"{base}/field?in=-", data=sent, headers=headers)
            assert answer.status_code == status
            assert "no longer in the set" in error_at(answer.text, "add---label")
            assert re.search(rf'id="add---label"[^>]* value="{name}"', answer.text)
            assert re.search(r'<details[^>]* id="new--"[^>]* open', answer.text)
    assert keys(app, set_id) == ["a"]


def test_a_mistake_in_a_folded_group_is_seen(app: FastAPI, ben: TestClient) -> None:
    groups = [{"id": one, "label": {"en": one}} for one in ("on", "off")]
    fields = text("a", group="on"), text("b", group="off", active=False)
    set_id = add_set(app, *fields, groups=groups)
    form = form_in(ben.get(f"/metadata/sets/{set_id}").text, "field?in=-")
    sent = form | {"group": "off", "label_en": " "}
    page = ben.post(f"/metadata/sets/{set_id}/field?in=-", data=sent).text
    assert "Give the field a name" in error_at(page, "add---off-label")
    assert re.search(r'<details class="fold"[^>]* open', page)


def marks(page: str) -> dict[str, str]:
    """The marks in the page, by the ids of their inputs."""
    return dict(re.findall(r'<input type="hidden" id="([^"]*)" name="\w+" value="([^"]*)"', page))


def test_own_changes_of_the_parts_are_no_changes_of_others(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a", type="object", fields=[text("b"), text("c")]))
    base = f"/metadata/sets/{set_id}"
    known = marks(ben.get(f"{base}?at=-/a").text)
    parts = HTMX | {"hx-target": "live-parts"}
    sent = {"shown": "-/a", "at": "-/a", "chosen": "yes", "off": "-/a/b"}
    page = ben.post(f"{base}/fields", data=sent | {"whole": known["field-whole"]}, headers=parts)
    new = marks(page.text)
    names = {"field-whole", "remove-seen", "field-parts-seen", "field---a-seen"}
    assert names <= new.keys()
    known |= new
    assert {one: known[one] for one in names} == {
        one: value for one, value in marks(ben.get(f"{base}?at=-/a").text).items() if one in names
    }
    # Somebody else has changed it in between: the old marks stay, so that this is said.
    address, form = edit(ben, set_id, "-/a")
    ben.post(address, data=form | {"label_en": "Other"})
    sent = sent | {"off": "", "on": "-/a/b", "whole": known["field-whole"]}
    page = ben.post(f"{base}/fields", data=sent, headers=parts)
    assert not names & marks(page.text).keys()

    known = marks(ben.get(f"{base}?at=-/a").text)
    remove = {"seen": marks(page.text)["field---a-b-seen"]}
    remove |= YES | {"at": "-/a", "chosen": "yes", "whole": known["field-whole"]}
    page = ben.post(f"{base}/field/remove?at=-/a/b", data=remove, headers=parts)
    assert names <= marks(page.text).keys()
    known |= marks(page.text)
    remove = YES | {"seen": known["remove-seen"]}
    editor = HTMX | {"hx-target": "set-editor"}
    page = ben.post(f"{base}/field/remove?at=-/a", data=remove, headers=editor)
    assert "The field is deleted." in text_of(page.text)

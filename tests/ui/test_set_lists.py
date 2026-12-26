"""The list of a field and the groups, changed in the editor of the set."""

import json
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.metadata.definition import Label, SetDefinition, parse_definition
from harvester.metadata.editing import replace_field
from harvester.metadata.vocabulary import Entry, Vocabulary
from harvester.ui import routes_set_editor, routes_set_lists
from harvester.ui.metadata_words import mark
from harvester.ui.routes_vocabularies import update_list
from harvester.ui.security import MAX_TYPED_BYTES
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


def sent_with(client: TestClient, set_id: int, what: str, at: str = "-/a") -> dict[str, Any]:
    """What the form ``what`` of the list sends besides that which is typed: for ``/copy`` also the
    mark of the form of the field, as htmx adds it."""
    page = client.get(f"/metadata/sets/{set_id}", params={"at": at}).text
    names = ("list", "edits", "text", "page")
    form = {name: one for name, one in form_in(page, f"/list{what}?").items() if name in names}
    seen = page.partition('id="field-seen" name="seen" value="')[2].partition('"')[0]
    return form | {"seen": seen} if what == "/copy" else form | {"text": ""}


def add(client: TestClient, set_id: int, sent: dict[str, Any] | None = None, **form: str) -> str:
    """Press "Add" at the list; ``sent``: on a page that was open before."""
    data = (sent or sent_with(client, set_id, "/upload")) | form
    files = {"file": ("", b"")}
    return client.post(path_of(set_id, "/upload"), data=data, files=files, headers=HTMX).text


def give_list(app: FastAPI, set_id: int, key: str, **more: Any) -> None:
    """Somebody gives the first field another list."""
    view = service_of(app).get_set(set_id)
    field = view.definition.fields[0].model_copy(update={"vocabulary": key} | more)
    changed = replace_field(view.definition, ("-", "a"), field)
    service_of(app).save(set_id, changed, view.name, "", expected_edits=view.edits)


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
        for sent in (form, {}):
            broken_form = sent | {"undo": "yes", "undo_entry": broken}
            answer = ben.post(path_of(set_id), data=broken_form)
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


def test_a_space_at_the_end_is_no_other_change(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    form = rows(ben, set_id)
    form["label"][0] = "Rosa "
    for _ in range(2):  # the same form once more
        assert "Saved." in ben.post(path_of(set_id), data=form, headers=HTMX).text
    assert entries_of(app, list_id)[0].label.get("en") == "Rosa"


def test_a_change_just_during_the_saving_is_not_replaced_unseen(
    ben: TestClient,
    anna: TestClient,
    colours: tuple[int, int],
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_id, list_id = colours
    form = rows(ben, set_id)
    form["label"][0] = "Weinrot"
    real = update_list

    def late(request: Any, number: int, change: Any) -> Any:
        monkeypatch.setattr(routes_set_lists, "update_list", real)
        change(service_of(app).get_vocabulary(list_id))
        add(anna, set_id, text="Gelb")
        return real(request, number, change)  # which has to try again

    monkeypatch.setattr(routes_set_lists, "update_list", late)
    page = ben.post(path_of(set_id), data=form, headers=HTMX).text
    after = form_in(page, "/list/upload")
    page = add(ben, set_id, after, text="Neu", replace="on")
    assert "Nothing is replaced yet." in text_of(page)


def test_a_mistake_in_one_row_does_not_undo_the_change_of_another_one(
    app: FastAPI, ben: TestClient, anna: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    mine, hers = rows(ben, set_id), rows(anna, set_id)
    hers["label"][1] = "Annas Grün"
    anna.post(path_of(set_id), data=hers, headers=HTMX)
    mine["label"][0] = mine["value"][0] = ""
    page = ben.post(path_of(set_id), data=mine, headers=HTMX).text
    again = form_in(page, "/list?at")
    assert again["label"] == ["", "Annas Grün", "Blau"]
    again["label"][0] = "Weinrot"
    assert "Saved." in ben.post(path_of(set_id), data=again, headers=HTMX).text
    names = [one.label.get("en") for one in entries_of(app, list_id)]
    assert names == ["Weinrot", "Annas Grün", "Blau"]


def test_a_mistake_beside_a_change_of_somebody_else_tells_both(
    app: FastAPI, ben: TestClient, anna: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    mine, hers = rows(ben, set_id), rows(anna, set_id)
    hers["label"][1], hers["synonyms"][1] = "Annas Grün", "Mint"
    anna.post(path_of(set_id), data=hers, headers=HTMX)
    mine["label"][0] = mine["value"][0] = ""
    mine["label"][1] = "Bens Grün"
    page = ben.post(path_of(set_id), data=mine, headers=HTMX).text
    assert "Now saved: Entry: Annas Grün; Other words for it: Mint" in text_of(page)
    assert form_in(page, "/list?at")["label"] == ["", "Bens Grün", "Blau"]
    assert [one.label.get("en") for one in entries_of(app, list_id)][1] == "Annas Grün"


@pytest.mark.parametrize("is_deleted", [True, False])
def test_what_is_typed_for_an_entry_that_is_gone_is_kept(
    app: FastAPI, ben: TestClient, anna: TestClient, colours: tuple[int, int], is_deleted: bool
) -> None:
    set_id, list_id = colours
    mine, hers = rows(ben, set_id), rows(anna, set_id)
    if is_deleted:
        hers["remove"] = "Grün"
    else:
        hers["value"][1] = "gruen"
    anna.post(path_of(set_id), data=hers, headers=HTMX)
    now = values(app, list_id)
    mine["label"][1], mine["synonyms"][1] = "Bens Grün", "Mint"
    answer = ben.post(path_of(set_id), data=mine)
    assert answer.status_code == 409
    assert "Somebody has deleted this entry or changed its value" in text_of(answer.text)
    assert "Saved." not in text_of(answer.text)
    assert values(app, list_id) == now
    again = form_in(answer.text, "/list?at")
    assert again["label"][-1] == "Bens Grün"
    # It can go, or become an entry again.
    dropped = ben.post(path_of(set_id), data=again | {"drop": "Grün"}, headers=HTMX).text
    assert "Bens Grün" not in dropped
    assert values(app, list_id) == now
    assert "Saved." in ben.post(path_of(set_id), data=again, headers=HTMX).text
    assert values(app, list_id) == [*now, "Grün"]
    assert entries_of(app, list_id)[-1].synonyms == ("Mint",)


def test_an_entry_that_somebody_has_changed_is_not_deleted_at_once(
    app: FastAPI, ben: TestClient, anna: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    mine, hers = rows(ben, set_id), rows(anna, set_id)
    hers["label"][1] = "Annas Grün"
    anna.post(path_of(set_id), data=hers, headers=HTMX)
    page = ben.post(path_of(set_id), data=mine | {"remove": "Grün"}, headers=HTMX).text
    assert "Delete it once more" in text_of(page)
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]
    again = form_in(page, "/list?at") | {"remove": "Grün"}
    assert "Bring it back" in ben.post(path_of(set_id), data=again, headers=HTMX).text
    assert values(app, list_id) == ["Rot", "Blau"]
    # What is gone already needs no second deletion, and has no place to move to.
    assert ben.post(path_of(set_id), data=again).status_code == 303
    page = ben.post(path_of(set_id), data=mine | {"up": "Grün"}, headers=HTMX).text
    assert "no longer" in text_of(page)


def test_typed_rows_are_shown_wherever_their_entries_are_now(
    app: FastAPI, ben: TestClient, anna: TestClient
) -> None:
    _, key = add_list_of(app, *(f"Wort {number}" for number in range(60)))
    set_id = add_set(app, text("a", type="vocabulary", vocabulary=key))
    mine = rows(ben, set_id, page=2)
    # Anna deletes one of the first page, so this one moves there; and she renames it.
    anna.post(path_of(set_id), data=rows(anna, set_id) | {"remove": "Wort 1"}, headers=HTMX)
    hers = rows(anna, set_id)
    hers["label"][24] = "Annas Wort"
    anna.post(path_of(set_id), data=hers, headers=HTMX)
    mine["label"][0] = "Bens Wort"
    page = ben.post(path_of(set_id), data=mine | {"go": "3"}, headers=HTMX).text
    assert "Page 2 of 3" in text_of(page)
    assert "Now saved: Entry: Annas Wort" in text_of(page)
    assert form_in(page, "/list?at")["label"][-1] == "Bens Wort"


def test_replacing_asks_again_when_somebody_has_added_values(
    app: FastAPI, ben: TestClient, anna: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    mine = sent_with(ben, set_id, "/upload")
    my_rows = rows(ben, set_id)
    add(anna, set_id, text="Gelb")
    page = add(ben, set_id, mine, text="Neu", replace="on")
    assert "Nothing is replaced yet." in text_of(page)
    assert values(app, list_id) == ["Rot", "Grün", "Blau", "Gelb"]
    again = form_in(page, "/list/upload")
    assert (again["text"], again["replace"]) == (["Neu"], ["on"])
    # Saving a row does not count as having decided about what others have added.
    my_rows["label"][0] = "Weinrot"
    page = ben.post(path_of(set_id), data=my_rows, headers=HTMX).text
    after = form_in(page, "/list/upload")
    assert "Nothing is replaced yet." in add(ben, set_id, after, text="Neu", replace="on")
    file = {"file": ("a.txt", b"Neu")}
    path = path_of(set_id, "/upload")
    answer = ben.post(path, data=mine | {"replace": "on"}, files=file)
    assert answer.status_code == 409
    assert "Choose your file again" in text_of(answer.text)
    again = form_in(answer.text, "/list/upload")
    assert "1 entry taken." in text_of(add(ben, set_id, again | {"text": "Neu"}))
    assert values(app, list_id) == ["Neu"]


def test_a_stale_page_changes_no_other_list(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    other_id, other = add_list_of(app, "Rot", "Gelb")
    mine, more = rows(ben, set_id), sent_with(ben, set_id, "/upload")
    give_list(app, set_id, other)
    mine["label"][0] = "Bens Rot"
    page = ben.post(path_of(set_id), data=mine | {"remove": "Rot"}, headers=HTMX).text
    assert "a different list now. Nothing is saved." in text_of(page)
    assert form_in(page, "/list?at")["label"] == ["Rot", "Gelb", "Bens Rot"]
    page = add(ben, set_id, more, text="Lila")
    assert "Nothing is added yet." in text_of(page)
    assert form_in(page, "/list/upload")["text"] == ["Lila"]
    assert values(app, list_id) == ["Rot", "Grün", "Blau"]
    assert values(app, other_id) == ["Rot", "Gelb"]
    # An own copy for a field whose list is its own by now makes none.
    lists = len(service_of(app).list_vocabularies())
    page = ben.post(path_of(set_id, "/copy"), data=more, headers=HTMX).text
    assert "This list belongs to this field only." in text_of(page)
    assert len(service_of(app).list_vocabularies()) == lists
    # The other list can be one that nobody changes, and the field can be gone.
    package = next(one for one in service_of(app).list_vocabularies() if one.builtin)
    give_list(app, set_id, package.vocabulary.key)
    page = ben.post(path_of(set_id), data=mine, headers=HTMX).text
    assert "You had typed: Bens Rot." in text_of(page)
    page = ben.post(path_of(set_id, at="-/gone"), data=mine, headers=HTMX).text
    assert "You had typed: Bens Rot." in text_of(page)


def test_a_repeated_own_copy_makes_one_copy(app: FastAPI, ben: TestClient) -> None:
    set_id = service_of(app).copy(2, "Mine", 1)
    at = "-/ccm:taxonid"
    lists = len(service_of(app).list_vocabularies())
    sent = sent_with(ben, set_id, "/copy", at)
    pages = [ben.post(path_of(set_id, "/copy", at), data=sent, headers=HTMX).text for _ in range(3)]
    assert len(service_of(app).list_vocabularies()) == lists + 1
    # Also the form of the field on that page learns which list it is.
    assert [one.count("hx-swap-oob") for one in pages] == [3, 3, 3]
    page = ben.post(path_of(set_id, "/copy", at), data=sent | {"seen": "older"}, headers=HTMX)
    assert "hx-swap-oob" not in page.text


def test_a_long_list_is_typed_and_saved(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    lines = "\n".join(f"Fachgebiet Würzburg {number}" for number in range(5000))
    form = {"label_en": "Area", "type": "vocabulary", "vocabulary": "+new", "new_values": lines}
    assert ben.post(f"/metadata/sets/{set_id}/field?in=-", data=form).status_code == 303
    words = tuple(f"Größenänderung {number}" for number in range(100))
    entries = [Entry(value=f"v{n}", label=Label(de=f"v{n}"), synonyms=words) for n in range(25)]
    list_id = service_of(app).create_vocabulary(Label(de="Lang"), entries)
    give_list(app, set_id, key_of(app, list_id), type="vocabulary")
    typed = rows(ben, set_id)
    typed["label"][0] = "Neu"
    assert "Saved." in ben.post(path_of(set_id), data=typed, headers=HTMX).text
    # Only there.
    answer = ben.post(f"/metadata/sets/{set_id}/groups", data={"new_group": "x" * 70_000})
    assert answer.status_code == 413
    answer = ben.post(path_of(set_id), data={"text": "x" * (MAX_TYPED_BYTES + 1)})
    assert answer.status_code == 413


def test_two_new_lists_with_one_name_at_once(
    app: FastAPI, ben: TestClient, colours: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_id, _ = colours
    real = routes_set_editor.new_list_for

    def raced(name: Label, *more: Any, **settings: Any) -> Vocabulary:
        new = real(name, *more, **settings)
        service_of(app).create_vocabulary(name)
        return new

    monkeypatch.setattr(routes_set_editor, "new_list_for", raced)
    form = {"label_en": "Shape", "type": "vocabulary", "vocabulary": "+new", "new_values": "a\nb"}
    ben.post(f"/metadata/sets/{set_id}/field?in=-", data=form)
    field = definition(app, set_id).fields[-1]
    assert (field.label.en, field.vocabulary) == ("Shape", "shape_2")


def test_a_german_name_stays_german(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    form = rows(ben, set_id)
    form["synonyms"][0] = "Purpur"
    form["label"][1] = "Hellgrün"
    form["other"][2] = "Himmelblau"
    ben.post(path_of(set_id), data=form, headers=HTMX)
    assert [one.label for one in entries_of(app, list_id)] == [
        Label(de="Rot"),
        Label(de="Hellgrün"),
        Label(de="Himmelblau", en="Blau"),
    ]


def test_a_mistake_has_its_status_without_a_script(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, _ = colours
    form = rows(ben, set_id)
    form["label"][0] = form["value"][0] = ""
    assert ben.post(path_of(set_id), data=form).status_code == 422
    sent = sent_with(ben, set_id, "/upload")
    answer = ben.post(path_of(set_id, "/upload"), data=sent, files={"file": ("", b"")})
    assert answer.status_code == 422


def test_more_values(app: FastAPI, ben: TestClient, colours: tuple[int, int]) -> None:
    set_id, list_id = colours

    def add(content: tuple[str, bytes] = ("", b""), **form: str) -> str:
        path = path_of(set_id, "/upload")
        form = sent_with(ben, set_id, "/upload") | form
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
    sent = sent_with(ben, set_id, "/copy")
    page = ben.post(path_of(set_id, "/copy"), data=sent, headers=HTMX).text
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
    form = sent_with(ben, set_id, "/copy", at) | {"remove": "x"}
    assert ben.post(path_of(set_id, at=at), data=form).status_code == 403
    go(ben, ben.post(path_of(set_id, "/copy", at), data=sent_with(ben, set_id, "/copy", at)))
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
    assert "Time & place Rename" in text_of(page)
    assert "No field in this group yet." in text_of(page)
    [group] = definition(app, set_id).groups
    # The form beside the list can choose the new group.
    assert f'<option value="{group.id}"' in page[page.index('id="field-group"') :]
    fields = f"/metadata/sets/{set_id}/fields"
    take = SHOWN | {"take": "-/a", "group": group.id}
    page = ben.post(fields, data=take | {"at": "-/a"}, headers=HTMX).text
    assert f'<option value="{group.id}" selected' in page[page.index('id="field-group"') :]
    click(add="yes", new_group="People")
    people = definition(app, set_id).groups[1].id
    ben.post(fields, data=SHOWN | {"take": "-/b", "group": people}, headers=HTMX)
    assert definition(app, set_id).fields[0].group == group.id
    assert group_names(app, set_id) == ["Time & place", "People"]
    click(up=people)
    assert group_names(app, set_id) == ["People", "Time & place"]
    people_seen = mark(definition(app, set_id).groups[0].label.model_dump())
    click(rename=people, group_en="Persons", group_de="Leute", seen=people_seen)
    assert definition(app, set_id).groups[0].label == Label(de="Leute", en="Persons")
    page = click(remove=people)
    assert group_names(app, set_id) == ["Time & place"]
    assert [one.group for one in definition(app, set_id).fields] == [group.id, ""]
    seen = mark(group.label.model_dump())
    assert "Give the group a name." in text_of(click(add="yes", new_group=" "))
    assert "at most 300 characters" in text_of(
        click(rename=group.id, group_en="x" * 301, seen=seen)
    )
    for gone in (
        {"take": "-/b", "group": "gone"},
        {"take": "-/gone"},
        {"take": "-/b", "before": "-/gone"},
        {"take": "-/b", "before": "event/a"},
    ):
        assert "no longer" in text_of(ben.post(fields, data=SHOWN | gone, headers=HTMX).text)


def test_a_group_that_somebody_else_has_renamed(
    app: FastAPI, ben: TestClient, anna: TestClient
) -> None:
    set_id = add_set(app, text("a"))
    path = f"/metadata/sets/{set_id}/groups"
    page = ben.post(path, data=SHOWN | {"add": "yes", "new_group": "Basics"}, headers=HTMX).text
    group = definition(app, set_id).groups[0].id
    mine = form_in(page, "/groups")
    hers = {"rename": group, "group_en": "Basics", "group_de": "Grundlagen"}
    anna.post(path, data=mine | hers, headers=HTMX)
    form = mine | {"rename": group, "group_en": "Basic data"}
    page = ben.post(path, data=form, headers=HTMX).text
    assert "Somebody has renamed this group in the meantime." in text_of(page)
    again = form_in(page, "/groups")
    assert again["group_en"] == ["Basic data"]
    assert definition(app, set_id).groups[0].label == Label(de="Grundlagen", en="Basics")
    answer = ben.post(path, data=form)
    assert (answer.status_code, "Basic data" in answer.text) == (409, True)
    ben.post(path, data=again | {"rename": group, "group_de": "Grundlagen"}, headers=HTMX)
    assert definition(app, set_id).groups[0].label == Label(de="Grundlagen", en="Basic data")


def test_too_many_groups(app: FastAPI, ben: TestClient) -> None:
    groups = [{"id": f"g{number}", "label": {"de": f"G{number}"}} for number in range(200)]
    full = parse_definition({"groups": groups, "fields": [text("a")]})
    set_id = service_of(app).create(full, "Voll", "", 1)
    form = SHOWN | {"add": "yes", "new_group": "Noch eine"}
    page = ben.post(f"/metadata/sets/{set_id}/groups", data=form, headers=HTMX).text
    assert "A set has at most 200 groups." in text_of(page)


def test_groups_without_a_script(app: FastAPI, ben: TestClient) -> None:
    set_id = add_set(app, text("a"))
    path = f"/metadata/sets/{set_id}/groups"
    form = {"at": "-/a", "chosen": "yes", "add": "yes"}
    page = go(ben, ben.post(path, data=SHOWN | form | {"new_group": "Ort"}))
    assert page.count('id="field-group"') == 1
    assert "Ort Rename" in text_of(page)
    answer = ben.post(path, data=SHOWN | form | {"new_group": ""})
    assert answer.status_code == 422


def test_a_group_and_the_form_of_its_field(app: FastAPI, ben: TestClient) -> None:
    """What happens to the group at the left does not stop the form at the right, nor does the
    form undo it."""
    set_id = add_set(app, text("a"))
    address, form = edit(ben, set_id, "-/a")
    new = {"add": "yes", "new_group": "Ort"}
    ben.post(f"/metadata/sets/{set_id}/groups", data=SHOWN | new, headers=HTMX)
    take = {"take": "-/a", "group": definition(app, set_id).groups[0].id}
    ben.post(f"/metadata/sets/{set_id}/fields", data=SHOWN | take, headers=HTMX)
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


URI = "https://a.example/"


@pytest.fixture
def mapped(app: FastAPI) -> tuple[int, int]:
    """A list with a code, a code that has a URI, and an entry whose value is its URI."""
    entries = [
        Entry(value="r", label=Label(de="Rot")),
        Entry(value="g", label=Label(de="Grün"), uri=f"{URI}g"),
        Entry(value=f"{URI}b", label=Label(de="Blau")),
    ]
    list_id = service_of(app).create_vocabulary(Label(de="Farben", en="Colours"), entries)
    set_id = add_set(app, text("a", type="vocabulary", vocabulary=key_of(app, list_id)))
    return set_id, list_id


def test_the_uri_of_a_value_is_seen_and_changed(
    app: FastAPI, ben: TestClient, mapped: tuple[int, int]
) -> None:
    set_id, list_id = mapped
    page = ben.get(f"/metadata/sets/{set_id}?at=-/a").text
    shown = [f'<p class="entry-uri"><a class="uri" href="{URI}{one}"' for one in "gb"]
    assert [page.count(one) for one in shown] == [1, 1]
    assert text_of(page).count("Value in the file") == 3
    form = form_in(page, "/list?at")
    assert (form["value"], form["uri"]) == (["r", "g", ""], ["", f"{URI}g", f"{URI}b"])
    form["uri"][0], form["uri"][2] = f"{URI}r", f"{URI}blue"
    page = text_of(ben.post(path_of(set_id), data=form, headers=HTMX).text)
    assert "Saved. Pages that have the old value keep it until they are computed again." in page
    assert [(one.value, one.uri) for one in entries_of(app, list_id)] == [
        ("r", f"{URI}r"),
        ("g", f"{URI}g"),
        (f"{URI}blue", ""),
    ]
    # Without a word that comes back, a slip is none that is stored.
    for name, number, slip in (("uri", 0, "a.example"), ("uri", 2, "htps://a.example/b")):
        form = rows(ben, set_id)
        form[name][number] = slip
        page = ben.post(path_of(set_id), data=form, headers=HTMX).text
        assert "A URI begins with http:// or https://." in text_of(page)
        assert form_in(page, "/list?at")[name][number] == slip
    assert values(app, list_id) == ["r", "g", f"{URI}blue"]


def test_a_uri_that_somebody_else_has_changed(
    app: FastAPI, ben: TestClient, mapped: tuple[int, int]
) -> None:
    set_id, list_id = mapped
    mine, other = rows(ben, set_id), rows(ben, set_id)
    other["uri"][0] = f"{URI}red"
    ben.post(path_of(set_id), data=other, headers=HTMX)
    mine["uri"][0] = f"{URI}rouge"
    page = ben.post(path_of(set_id), data=mine, headers=HTMX).text
    assert "Somebody has changed this entry" in text_of(page)
    assert f"Now saved: URI: {URI}red" in text_of(page)
    assert entries_of(app, list_id)[0].uri == f"{URI}red"
    ben.post(path_of(set_id), data=form_in(page, "/list?at"), headers=HTMX)
    assert entries_of(app, list_id)[0].uri == f"{URI}rouge"
    # Deleted and brought back, it is all there.
    answer = ben.post(path_of(set_id), data=rows(ben, set_id) | {"remove": "r"})
    start = answer.text.partition('class="list-undo"')[0].rpartition("<form")[0]
    undo = form_in(answer.text[len(start) :], "/list?at") | {"undo": "yes"}
    ben.post(path_of(set_id), data=undo)
    assert entries_of(app, list_id)[0].uri == f"{URI}rouge"


def test_words_and_their_uris_are_added(
    app: FastAPI, ben: TestClient, mapped: tuple[int, int]
) -> None:
    set_id, list_id = mapped
    # The one for red goes to the red that is there: a second one would be nobody's.
    page = add(ben, set_id, text=f"Rot | {URI}r\nGelb | {URI}y\nBlau | {URI}b\nLila")
    assert "2 entries taken. 1 entry has a URI now. 1 was already there." in text_of(page)
    assert [(one.label.de, one.value, one.uri) for one in entries_of(app, list_id)] == [
        ("Rot", "r", f"{URI}r"),
        ("Grün", "g", f"{URI}g"),
        ("Blau", f"{URI}b", ""),
        ("Gelb", f"{URI}y", ""),
        ("Lila", "Lila", ""),
    ]
    page = add(ben, set_id, text=f"Lila | {URI}l")
    assert "1 entry has a URI now." in text_of(page)
    assert "taken" not in text_of(page).partition("1 entry has a URI now.")[0][-40:]


def test_a_code_for_an_entry_with_a_uri(
    app: FastAPI, ben: TestClient, mapped: tuple[int, int]
) -> None:
    set_id, list_id = mapped
    form = rows(ben, set_id)
    form["value"][2] = "b"
    assert "keep it until" in ben.post(path_of(set_id), data=form, headers=HTMX).text
    assert [(one.value, one.uri) for one in entries_of(app, list_id)][2] == ("b", f"{URI}b")
    form = rows(ben, set_id)
    form["label"][2] = "Azur"
    page = text_of(ben.post(path_of(set_id), data=form, headers=HTMX).text)
    assert "Saved." in page
    assert "keep it until" not in page
    # The same URI at two entries is said where it is saved.
    form = rows(ben, set_id)
    form["uri"][0] = f"{URI}g"
    page = text_of(ben.post(path_of(set_id), data=form, headers=HTMX).text)
    assert "These entries have the same URI: Rot, Grün." in page


def test_a_page_from_before_there_were_uris(
    app: FastAPI, ben: TestClient, mapped: tuple[int, int]
) -> None:
    """Its rows have no input for them, and its marks do not count them."""
    set_id, list_id = mapped
    form = rows(ben, set_id)
    del form["uri"]
    form["value"][2] = f"{URI}b"
    form["label"][0] = "Karmin"
    form["seen"] = [
        mark(*(form[name][at] for name in ("label", "other", "synonyms", "value")))
        for at in range(3)
    ]
    before = entries_of(app, list_id)
    answer = ben.post(path_of(set_id), data=form, headers=HTMX)
    assert "Somebody has changed this entry" in text_of(answer.text)
    assert "Saved." not in text_of(answer.text)
    assert entries_of(app, list_id) == before
    again = form_in(answer.text, "/list?at")
    assert again["label"][0] == "Karmin"


def test_an_own_copy_renews_the_mark_of_the_row(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, _ = colours
    service_of(app).copy(set_id, "Another", 1)  # uses the list, too
    page = ben.get(f"/metadata/sets/{set_id}?at=-/a").text
    whole = page.partition('id="field-whole" name="whole" value="')[2].partition('"')[0]
    sent = sent_with(ben, set_id, "/copy") | {"whole": whole}
    page = ben.post(path_of(set_id, "/copy"), data=sent, headers=HTMX).text
    seen = page.partition('id="field---a-seen" name="seen" value="')[2].partition('"')[0]
    remove = {"sure": "yes", "seen": seen, "at": "-/a"}
    rows = HTMX | {"hx-target": "live-fields"}
    page = ben.post(f"/metadata/sets/{set_id}/field/remove?at=-/a", data=remove, headers=rows).text
    assert "The field is deleted." in text_of(page)


def test_bars_without_addresses_are_said(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    """The lines are taken as they are, since a word may have a bar."""
    set_id, _ = colours
    said = "no web address"
    lines = "Maths | a.example/m\nArt | http//a.example/a"
    assert said not in text_of(add(ben, set_id, text="Pink"))
    assert said in text_of(add(ben, set_id, text=lines))
    path = f"/metadata/sets/{set_id}/field?in=-"
    form = form_in(ben.get(f"/metadata/sets/{set_id}").text, "field?in=-")
    form |= {"type": "vocabulary", "vocabulary": "+new", "new_values": lines}
    page = ben.post(path, data=form | {"label_en": "Subject"}, headers=HTMX).text
    assert said in text_of(page)
    assert said in text_of(go(ben, ben.post(path, data=form | {"label_en": "Other"})))


def test_a_table_with_synonyms_and_uris_is_pasted(
    app: FastAPI, ben: TestClient, colours: tuple[int, int]
) -> None:
    set_id, list_id = colours
    table = "value;label_de;synonyms;uri\n1;Mathe;Rechnen|Zahlen;https://a.example/m"
    assert "1 entry taken" in text_of(add(ben, set_id, text=table))
    new = entries_of(app, list_id)[-1]
    assert (new.value, new.label.de) == ("1", "Mathe")
    assert (new.synonyms, new.uri) == (("Rechnen", "Zahlen"), "https://a.example/m")

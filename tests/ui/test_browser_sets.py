"""The metadata sets in a real Chromium: the table, the two panes of the editor, and what somebody
has typed and not saved."""

import re
import time
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Dialog, FilePayload, Page, Route, expect
from sqlalchemy import update

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.metadata.editing import remove_group
from harvester.records.models import Record
from harvester.sources.models import Source
from harvester.sources.service import SourceMetadata
from harvester.ui.i18n import translate
from metadata.schemata_files import FOLDER, export
from ui.source_data import add_list, add_records, compute, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, sets

__all__ = ["chromium", "clock", "sets"]

pytestmark = pytest.mark.browser

SIZES = [((1920, 1080), "de"), ((1920, 1080), "en"), ((1440, 900), "de"), ((390, 844), "de")]


def at(key: str) -> str:
    return f'[id="field---{key}"]'


def link(key: str) -> str:
    return f'[id="field---{key}-link"]'


def part(page: Page, name: str) -> None:
    """Open this part of the settings of the field."""
    page.locator(f"label[for=part-{name}]").click()


@pytest.fixture
def filled(sets: tuple[FastAPI, str], database: Database, clock: Clock) -> tuple[FastAPI, str, int]:
    """Own sets beside the templates, sources that use them, one on its way, and a model."""
    app, origin = sets
    service = app.state.metadata
    recipes = service.copy(2, "Rezepte für die Schulküche", 1)
    service.copy(3, "Veranstaltungen der Region", 1)
    for number, name in enumerate(("Kochbuch der Stadt", "Lernportal Ernährung", "Schulküche")):
        source_id = add_list(app, [f"https://a.example/{number}"], name)
        with database.write() as session:
            session.get_one(Source, source_id).metadata_set_id = recipes if number < 2 else 1
    profile = app.state.llm_profiles.create(ProfileData("OpenAI"), "sk-made-up")
    checked = CheckResult(mode="schema", seconds=1.2, tools="native")
    app.state.llm_profiles.record_check(profile.id, checked, app.state.llm_profiles.get(profile.id))
    return app, origin, recipes


@pytest.mark.parametrize(("size", "language"), SIZES)
def test_the_way_through_the_editor(
    chromium: Browser,
    filled: tuple[FastAPI, str, int],
    size: tuple[int, int],
    language: Language,
) -> None:
    app, origin, recipes = filled
    app.state.accounts.set_language(1, language)
    is_phone = size[0] < 720

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with browsing(chromium, language, size[0]) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        enter(page, app, origin)
        page.goto(f"{origin}/metadata")
        look(page, "sets")
        page.locator("#set-3-more summary").click()
        look(page, "sets-more")
        page.locator(f"#set-{recipes}-remove").click()
        expect(page.locator("main li a")).to_have_count(2)
        look(page, "set-in-use")
        page.goto(f"{origin}/metadata/new")
        look(page, "set-new")
        page.goto(f"{origin}/metadata/sets/3?at=-/ccm:taxonid")
        look(page, "set-template")

        page.goto(f"{origin}/metadata")
        page.locator("#set-2-edit").click()
        expect(page.locator(".notice-good")).to_contain_text(text("sets.note.own"))
        look(page, "set-own")
        page.evaluate("window.sameVisit = true")
        page.locator(link("cclom:general_keyword")).click()
        expect(page.locator(at("cclom:general_keyword"))).to_have_class(re.compile("is-current"))
        expect(page.locator("#field-form")).to_be_visible()
        assert page.locator(".set-list").is_visible() != is_phone
        look(page, "set-field")
        for name in ("more", "origins"):
            part(page, name)
            look(page, f"set-field-{name}")

        part(page, "basis")
        page.fill(f"#label_{language}", "Stichwörter")
        expect(page.locator("#not-saved")).to_be_visible()
        part(page, "origins")
        page.locator("#save").click()
        expect(page.locator("#saved")).to_be_visible()
        expect(page.locator("#not-saved")).to_be_hidden()
        expect(page.locator("#editor-status")).to_have_text(text("sets.note.saved"))
        expect(page.locator("#field-title")).to_have_text("Stichwörter")
        expect(page.locator(link("cclom:general_keyword"))).to_contain_text("Stichwörter")
        expect(page.locator("#part-origins")).to_be_checked()
        if is_phone:
            page.locator("#to-list").click()
            expect(page.locator(".set-list")).to_be_visible()
        page.locator("#new-- > summary").click()
        page.fill("#add---label", "Zubereitungszeit")
        page.select_option("#add---type", "vocabulary")
        expect(page.locator("#add---vocabulary")).to_be_visible()
        page.locator("#add---submit").click()
        expect(page.locator("#add---vocabulary-problem")).to_be_visible()
        look(page, "set-add-mistake")
        page.select_option("#add---type", "integer")
        page.locator("#add---submit").click()
        expect(page.locator("#field-title")).to_have_text("Zubereitungszeit")
        expect(page.locator("#add---label")).to_have_value("")
        look(page, "set-added")
        assert page.evaluate("window.sameVisit")
        assert page.url.endswith("?at=-%2Fzubereitungszeit")
        page.reload()
        expect(page.locator("#field-title")).to_have_text("Zubereitungszeit")
        page.go_back()
        if is_phone:  # it has come from the list
            expect(page.locator(".set-list")).to_be_visible()
        else:
            expect(page.locator("#field-title")).to_have_text("Stichwörter")


def scrolls(page: Page) -> tuple[float, float]:
    found: Any = page.evaluate("[scrollY, document.getElementById('live-fields').scrollTop]")
    return (found[0], found[1])


def test_the_list_keeps_its_place(chromium: Browser, filled: tuple[FastAPI, str, int]) -> None:
    app, origin, _ = filled
    own = app.state.metadata.copy(3, "Meins", 1)
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{own}")
        page.locator("#open-event").click()
        row = page.locator('[id="field-event-schema:location-link"]')
        row.click()
        part(page, "parts")
        expect(page.locator("#parts")).to_be_visible()
        look(page, "set-extension")
        before = scrolls(page)
        assert before[1] > 100
        part(page, "basis")
        page.fill("#label_de", "Wo?")
        # A tick in the list leaves alone what is typed at the right.
        tick = page.locator('[id="field-event-schema:location-tick"]')
        was = tick.get_attribute("aria-checked")
        tick.click()
        expect(tick).not_to_have_attribute("aria-checked", was or "")
        expect(tick).to_be_focused()
        expect(page.locator("#label_de")).to_have_value("Wo?")
        assert scrolls(page) == before
        # So does another extension.
        page.locator("#open-person").click()
        expect(page.locator("#label_de")).to_have_value("Wo?")
        page.locator("#save").click()
        expect(page.locator("#saved")).to_be_visible()
        expect(row).to_contain_text("Wo?")
        # A part, and the way back up.
        part(page, "parts")
        page.locator('[id="field-event-schema:location-address-link"]').click()
        expect(page.locator("#field-title")).to_contain_text("Wo?")
        look(page, "set-part")
        page.locator("#up-1").click()
        expect(page.locator("#field-title")).to_have_text("Wo?")


def test_nothing_typed_is_lost_without_a_question(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/cclom:title")
        dialog, title = page.locator("#unsaved"), page.locator("#field-title")
        name = page.locator("#label_de")
        name.fill("Überschrift")
        page.locator(link("ccm:taxonid")).click()
        expect(dialog).to_be_visible()
        look(page, "set-unsaved")
        page.keyboard.press("Escape")
        expect(name).to_have_value("Überschrift")

        page.locator(link("ccm:taxonid")).click()
        page.locator("#unsaved-save").click()
        expect(title).to_have_text("Fach")
        expect(page.locator(link("cclom:title"))).to_contain_text("Überschrift")

        # A mistake keeps the page where it is, and what was typed still counts as such.
        page.locator(link("cclom:title")).click()
        expect(title).to_have_text("Überschrift")
        name.fill("")
        part(page, "more")
        page.fill("#label_en", "")
        page.locator(link("ccm:taxonid")).click()
        page.locator("#unsaved-save").click()
        expect(page.locator("#label_de-problem")).to_be_visible()
        page.locator(link("ccm:taxonid")).click()
        page.locator("#unsaved-drop").click()
        expect(title).to_have_text("Fach")

        # Also with the button of the browser, and on the way to another page.
        page.select_option("#type", "text")
        page.go_back()
        expect(dialog).to_be_visible()
        page.locator("#unsaved-drop").click()
        expect(title).to_have_text("Überschrift")
        page.locator("#name-edit > summary").click()
        page.fill("#name", "Neu")
        asked: list[str] = []

        def stay(one: Dialog) -> None:
            asked.append(one.type)
            one.dismiss()

        page.once("dialog", stay)
        page.locator("#export").evaluate(
            "one => one.closest('main').querySelector('.lead a').click()"
        )
        page.wait_for_timeout(300)
        assert asked == ["beforeunload"]
        page.locator("#name-save").click()
        expect(page.locator("#name-saved")).to_be_visible()
        expect(page.locator("h1")).to_have_text("Neu")
        page.locator(".lead > a").click()
        expect(page.locator(f"#set-{recipes}-link")).to_have_text("Neu")
        assert app.state.metadata.get_set(recipes).name == "Neu"


def test_the_editor_without_a_script(chromium: Browser, filled: tuple[FastAPI, str, int]) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        page.locator(link("ccm:taxonid")).click()
        expect(page.locator("#field-title")).to_have_text("Fach")
        page.fill("#label_de", "Schulfach")
        page.locator("#save").click()
        expect(page.locator("#saved")).to_be_visible()
        expect(page.locator(link("ccm:taxonid"))).to_contain_text("Schulfach")
        page.locator('[id="field---cclom:title-tick"]').click()
        expect(page.locator("#field-title")).to_have_text("Schulfach")
        page.locator("#new-- > summary").click()
        page.fill("#add---label", "Dauer")
        page.locator("#add---submit").click()
        expect(page.locator("#field-title")).to_have_text("Dauer")
        page.locator("#name-edit > summary").click()
        page.fill("#name", "Kochen")
        page.locator("#name-save").click()
        expect(page.locator("h1")).to_have_text("Kochen")


@pytest.mark.parametrize(("size", "language"), SIZES)
def test_the_list_and_the_groups_beside_the_field(
    chromium: Browser,
    filled: tuple[FastAPI, str, int],
    size: tuple[int, int],
    language: Language,
) -> None:
    """What is typed at the field stays while its list and the groups are changed."""
    app, origin, recipes = filled
    service = app.state.metadata
    app.state.accounts.set_language(1, language)
    is_phone = size[0] < 720

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with browsing(chromium, language, size[0]) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        page.locator("#new-- > summary").click()
        page.fill("#add---label", "Schwierigkeit")
        page.select_option("#add---type", "vocabulary")
        expect(page.locator("#add---values")).to_be_hidden()
        page.select_option("#add---vocabulary", "+new")
        page.fill("#add---values", "leicht\nmittel\nschwer")
        look(page, "set-new-list")
        page.locator("#add---submit").click()
        expect(page.locator("#list-title")).to_contain_text("(3)")
        look(page, "set-list")

        part(page, "basis")
        page.fill(f"#label_{language}", "Wie schwer?")
        part(page, "list")
        words = page.locator(".entry-word")
        words.nth(1).fill("geht so")
        words.nth(1).press("Enter")
        expect(page.locator("#list-saved")).to_have_text(text("sets.note.saved"))
        expect(words.nth(1)).to_have_value("geht so")
        page.locator(".entry-rows > li").nth(2).locator("[name=up]").click()
        expect(words.nth(1)).to_have_value("schwer")
        page.locator(".entry-remove").first.click()
        expect(words).to_have_count(2)
        page.locator("#list-undo").click()
        expect(words).to_have_count(3)
        page.fill("#list-new", "sehr schwer\nfür Profis")
        words.nth(0).fill("ganz leicht")
        page.locator("#list-add-submit").click()  # which saves the other one, too
        expect(words).to_have_count(5)
        expect(words.nth(0)).to_have_value("ganz leicht")
        expect(page.locator("#list-new")).to_have_value("")
        page.locator(".entry-more > summary").nth(0).click()
        look(page, "set-list-open")
        # What stands at the field was not meant with any of that.
        expect(page.locator(f"#label_{language}")).to_have_value("Wie schwer?")
        assert service.get_set(recipes).definition.fields[-1].label.get(language) == "Schwierigkeit"

        if is_phone:
            page.evaluate("document.querySelector('.panes').classList.remove('is-chosen')")
        page.locator("#group-new > summary").click()
        page.fill("#group-new-name", "Für die Küche")
        page.locator("#group-new-submit").click()
        expect(page.locator(".group-empty")).to_be_visible()
        [group] = service.get_set(recipes).definition.groups[-1:]
        change = page.locator(f'[id="group-field---{group.id}-edit"]')
        change.locator("> summary").click()
        expect(change.locator("[name=rename]")).to_be_in_viewport()
        look(page, "set-group")
        page.locator(f'[id="group-field---{group.id}-up"]').click()
        expect(page.locator(f'[id="group-field---{group.id}-down"]')).to_be_visible()
        change.locator(f"[name=group_{language}]").fill("Kochen")
        change.locator("[name=rename]").click()
        expect(change.locator("h3")).to_have_text("Kochen")
        if is_phone:
            page.evaluate("document.querySelector('.panes').classList.add('is-chosen')")

        # The form beside it knows the new groups, and still has what was typed.
        expect(page.locator(f"#label_{language}")).to_have_value("Wie schwer?")
        part(page, "basis")
        page.select_option("#group", group.id)
        page.locator("#save").click()
        expect(page.locator("#field-title")).to_have_text("Wie schwer?")
        field = service.get_set(recipes).definition.fields[-1]
        assert (field.label.get(language), field.group) == ("Wie schwer?", group.id)

        # A list of a template first becomes an own one.
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid")
        page.fill(f"#label_{language}", "Schulfach")
        part(page, "list")
        look(page, "set-list-template")
        page.locator("#list-copy").click()
        expect(page.locator("#list-saved")).to_have_text(text("field_list.copied"))
        page.locator(".entry-word").first.fill("Alles")
        # Both are saved with one click.
        page.locator("#save").click()
        expect(page.locator("#field-title")).to_have_text("Schulfach")
        expect(page.locator(".entry-word").first).to_have_value("Alles")


def test_an_own_copy_keeps_what_was_refused(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    """The server sends such a word back, so it is no change on the page any more."""
    app, origin, recipes = filled
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
        page.locator("#list-copy").click()
        words = page.locator(".entry-word")
        expect(words.first).to_be_visible()
        app.state.metadata.copy(recipes, "Zweites", 1)  # uses the list, too
        page.reload()
        words.first.fill("Alles")
        words.nth(1).fill("x" * 1000)  # too long
        words.first.press("Enter")
        expect(page.locator("#list-form li[data-unsaved]")).to_have_count(2)
        page.locator("#list-copy").click()
        expect(page.locator("#list-copy")).to_have_count(0)
        expect(words.first).to_have_value("Alles")
        expect(words.nth(1)).to_have_value("x" * 1000)


def test_typed_values_are_not_lost_without_a_question(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
        page.locator("#list-copy").click()
        words, title = page.locator(".entry-word"), page.locator("#field-title")
        words.first.fill("Alles")
        page.fill("#list-new", "Kochen")
        part(page, "basis")
        page.fill("#label_de", "Schulfach")
        page.locator(link("cclom:title")).click()
        page.locator("#unsaved-save").click()
        expect(title).to_have_text("Titel")
        page.locator(link("ccm:taxonid")).click()
        expect(title).to_have_text("Schulfach")
        expect(words.first).to_have_value("Alles")
        found = app.state.metadata.list_vocabularies()
        new = next(one.vocabulary for one in found if one.vocabulary.name.de == "Fach (Kopie)")
        assert new.entries[-1].label.de == "Kochen"
        # A mistake in the list stops the way, too, and is seen from another part.
        part(page, "list")
        page.locator(".entry-more > summary").first.click()
        page.locator(".entry-more [name=other]").first.fill("")
        words.first.fill("")
        part(page, "basis")
        page.locator(link("cclom:title")).click()
        page.locator("#unsaved-save").click()
        expect(page.locator("#live-list .notice-error")).to_be_visible()
        expect(title).to_have_text("Schulfach")


@pytest.mark.parametrize(("size", "language"), SIZES)
def test_an_export_of_the_schemata_editor(
    chromium: Browser,
    filled: tuple[FastAPI, str, int],
    size: tuple[int, int],
    language: Language,
) -> None:
    app, origin, _ = filled
    app.state.accounts.set_language(1, language)
    with browsing(chromium, language, size[0]) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/new")
        file: FilePayload = {
            "name": "schemata.zip",
            "mimeType": "application/zip",
            "buffer": export(),
        }
        page.locator("#file").set_input_files(file)
        page.locator("form:has(#file) button").click()
        expect(page.locator("[name=version]").first).to_be_checked()
        look(page, "set-import")
        page.locator("main .card button").click()
        expect(page.locator("#left-out")).to_be_visible()
        look(page, "set-imported")
        page.goto(f"{origin}/metadata/new")
        page.locator("#file").set_input_files([FOLDER / "core.json", FOLDER / "event.json"])
        page.locator("form:has(#file) button").click()
        expect(page.locator("#extension-event")).to_be_visible()


def test_lists_and_groups_without_a_script(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
        page.locator("#list-copy").click()
        words = page.locator(".entry-word")
        words.first.fill("Alles")
        words.first.press("Enter")
        expect(words.first).to_have_value("Alles")
        page.locator(".entry-remove").first.click()
        expect(words.first).not_to_have_value("Alles")
        page.locator("#list-undo").click()
        expect(words.first).to_have_value("Alles")
        page.locator("#group-new > summary").click()
        page.fill("#group-new-name", "Küche")
        page.locator("#group-new-submit").click()
        part(page, "basis")
        page.select_option("#group", label="Küche")
        page.locator("#save").click()
        expect(page.locator("#field-title")).to_have_text("Fach")
        [group] = app.state.metadata.get_set(recipes).definition.groups[-1:]
        assert group.label.de == "Küche"


@pytest.mark.parametrize(("size", "language"), SIZES)
def test_the_uris_at_a_page_and_at_a_list(
    chromium: Browser,
    filled: tuple[FastAPI, str, int],
    database: Database,
    clock: Clock,
    size: tuple[int, int],
    language: Language,
) -> None:
    app, origin, recipes = filled
    app.state.accounts.set_language(1, language)
    url = "https://a.example/brueche"
    source_id = add_list(app, [url], "Mathe-Material")
    add_records(database, clock, source_id, [url])
    licence = {"id": "CC-BY-SA-4.0", "source": "json-ld", "confidence": "high"}
    with database.write() as session:
        page_data = {"license": licence, "keywords": ["Brüche", "Kürzen"]}
        query = update(Record).where(Record.source_id == source_id)
        session.execute(query.values(page_data=page_data, title="Brüche kürzen"))
    fixed = {
        "ccm:taxonid": ["Mathematik", "Physik", "Informatik"],
        "ccm:educationalcontext": ["Sekundarstufe I", "Grundschule"],
        "ccm:oeh_lrt": ["Arbeitsblatt"],
        "cclom:general_language": ["Deutsch"],
    }
    sources_of(app).change_metadata(source_id, SourceMetadata(recipes, fixed_values=fixed), 1)
    compute(app)
    with browsing(chromium, language, size[0]) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/results/1")
        subject = page.locator('[id="field-ccm:taxonid"] .uri')
        expect(subject).to_have_count(3)
        expect(subject.first).to_have_attribute("target", "_blank")
        look(page, "uri-record")

        page.goto(f"{origin}/sources/{source_id}/results")
        page.locator("#to-files").click()
        page.locator("#file-options > summary").click()
        expect(page.locator("#uris")).to_be_checked()
        page.locator("#uris").scroll_into_view_if_needed()
        look(page, "uri-files")
        page.select_option("#format", "json")  # which has them always
        expect(page.locator("#uris")).to_be_hidden()

        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
        page.locator("#list-copy").click()
        first = page.locator(".entry-rows > li").first
        expect(first.locator(".uri")).to_be_visible()
        page.fill("#list-new", "Rechnen | https://a.example/fach/rechnen\nBasteln")
        page.locator("#list-add-submit").click()
        last = page.locator(".entry-rows > li").last
        expect(last.locator(".entry-word")).to_have_value("Basteln")
        last.locator(".entry-more > summary").click()
        uri = last.locator("[name=uri]")
        uri.fill("https://a.example/fach/basteln")
        look(page, "uri-list-open")
        uri.press("Enter")
        expect(last.locator(".entry-uri")).to_have_text("a.example/fach/basteln")
        look(page, "uri-list")
        page.fill("#list-new", "Werken | https://a.example/fach/basteln/\nNähen | a.example/naehen")
        page.locator("#list-add-submit").click()
        expect(page.locator("#list-new-problem")).to_be_visible()
        look(page, "uri-list-problem")
        # A code for an entry whose value was its URI, and by a slip the URI of the next one.
        second = page.locator(".entry-rows > li").nth(1).locator("[name=uri]").input_value()
        first.locator(".entry-more > summary").click()
        expect(first.locator("[name=value]")).to_have_value("")
        first.locator("[name=value]").fill("allg")
        first.locator("[name=uri]").fill(second)
        first.locator("[name=uri]").press("Enter")
        expect(page.locator("#list-same-uri")).to_be_visible()
        first.locator(".entry-more > summary").click()
        look(page, "uri-list-same")

        subjects = max(app.state.metadata.list_vocabularies(), key=lambda one: one.id)
        page.goto(f"{origin}/metadata/lists/{subjects.id}")
        look(page, "uri-entries")
        page.locator(".entries .actions a").nth(1).click()
        expect(page.locator("#uri")).to_have_value(re.compile("^http"))
        page.locator("#more > summary").click()
        expect(page.locator("#value")).to_have_value("")
        look(page, "uri-entry")


def names(page: Page) -> list[str]:
    return page.locator("#live-fields .field-name").all_text_contents()


@pytest.mark.parametrize(("size", "language"), SIZES[:1] + SIZES[2:])
def test_a_set_from_nothing(
    chromium: Browser,
    filled: tuple[FastAPI, str, int],
    size: tuple[int, int],
    language: Language,
) -> None:
    """Fields one after the other from the keyboard, then everything in the rows themselves."""
    app, origin, _ = filled
    app.state.accounts.set_language(1, language)
    is_phone = size[0] < 720
    with browsing(chromium, language, size[0]) as page:
        page.set_viewport_size({"width": size[0], "height": size[1]})
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/new")
        page.fill("#name", "Kurse")
        page.locator("form[action='/metadata/new'] button").click()
        look(page, "set-empty")
        set_id = int(page.url.partition("/sets/")[2].partition("?")[0])
        expect(page.locator("#add---label")).to_be_focused()
        wanted = ["Titel", "Ort", "Beginn", "Preis"]
        for name in wanted:
            page.fill("#add---label", name)
            page.locator("#add---label").press("Enter")
            expect(page.locator("#field-title")).to_have_text(name)
            if is_phone:
                page.locator("#to-list").click()
            else:
                expect(page.locator("#add---label")).to_be_focused()
        assert names(page) == wanted
        page.locator("#group-new > summary").click()
        expect(page.locator("#group-new-name")).to_be_focused()
        page.keyboard.type("Wann und wo")
        page.keyboard.press("Enter")
        expect(page.locator("#add---wann_und_wo-label")).to_be_focused()
        page.keyboard.type("Ende")
        page.keyboard.press("Enter")
        expect(page.locator("#field-title")).to_have_text("Ende")
        expect(page.locator("#group")).to_have_value("wann_und_wo")
        look(page, "set-filled")
        if is_phone:
            return  # nothing is dragged there

        page.fill("#label_de", "Schluss")  # which stays all the time
        group = page.locator('.field-group[data-group="wann_und_wo"]')
        page.locator(f"{at('ort')} .grip").drag_to(
            group.locator(".field-row"), target_position={"x": 200, "y": 28}
        )
        expect(group.locator(".field-name")).to_have_text(["Ende", "Ort"])
        page.locator(f"{at('beginn')} .grip").drag_to(
            page.locator(at("ort")), target_position={"x": 200, "y": 4}
        )
        expect(group.locator(".field-name")).to_have_text(["Ende", "Beginn", "Ort"])
        page.locator('[id="field---ort-copy"]').click()
        expect(group.locator(".field-name")).to_have_text(["Ende", "Beginn", "Ort", "Ort (Kopie)"])
        expect(page.locator("#rows-said")).to_be_visible()
        expect(page.locator("#editor-status")).not_to_have_text("")
        page.locator('[id="field---ort-remove"]').click()
        look(page, "set-remove-field")
        page.locator("#confirm-yes").click()
        expect(group.locator(".field-name")).to_have_text(["Ende", "Beginn", "Ort (Kopie)"])
        expect(page.locator("#label_de")).to_have_value("Schluss")
        # The open one goes with what is typed for it, without a second question.
        page.locator('[id="field---ende-remove"]').click()
        page.locator("#confirm-yes").click()
        expect(page.locator("#field-title")).to_have_text("Titel")
        page.locator('[id="group-field---wann_und_wo-remove"]').click()
        page.locator("#confirm-yes").click()
        expect(page.locator(".group-head")).to_have_count(0)
        assert len(app.state.metadata.get_set(set_id).definition.fields) == 4


def test_from_one_set_to_another_and_from_a_template(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        page.locator("#other-sets > summary").click()
        look(page, "set-others")
        page.locator("#other-sets a", has_text=re.compile("^WLO Basis$")).click()
        page.locator(link("ccm:taxonid")).click()
        expect(page.locator("#field-title")).to_have_text("Fach")
        page.locator("#edit").click()
        expect(page.locator("#field-title")).to_have_text("Fach")
        expect(page.locator("#save")).to_be_in_viewport()
        # A new group right in the form of the field.
        page.select_option("#group", "+new")
        page.fill("#new_group", "Schule")
        page.locator("#save").click()
        expect(page.locator("#group option:checked")).to_have_text("Schule")
        # The same part of the settings, also of another field.
        part(page, "more")
        page.locator(link("cclom:title")).click()
        expect(page.locator("#field-title")).to_have_text("Titel")
        expect(page.locator("#part-more")).to_be_checked()


def answers_slowly(page: Page, path: str) -> None:
    """Every answer to this address takes a moment."""

    def later(route: Route) -> None:
        time.sleep(0.4)
        route.continue_()

    page.route(re.compile(path), later)


def test_quick_ticks_during_a_slow_answer_all_count(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    before = app.state.metadata.get_set(recipes).definition.fields
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        answers_slowly(page, "/fields$")
        ticks = page.locator("#live-fields .tick")
        keys = [ticks.nth(number).get_attribute("value") for number in range(5)]
        page.evaluate("""() => {
          for (const one of [...document.querySelectorAll("#live-fields .tick")].slice(0, 5)) {
            one.click();
          }
          document.querySelectorAll("#live-fields .field-text")[6].click();
        }""")
        expect(page.locator(".is-current")).to_have_count(1)
        seventh = page.locator("#live-fields .field-row").nth(6)
        expect(seventh).to_have_class(re.compile("is-current"), timeout=10_000)
        now = {f"-/{one.key}": one for one in app.state.metadata.get_set(recipes).definition.fields}
        was = {f"-/{one.key}": one.active for one in before}
        assert [now[key or ""].active for key in keys] == [not was[key or ""] for key in keys]


def test_what_is_typed_for_an_extension_stays(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, _ = filled
    own = next(one.id for one in app.state.metadata.list_sets() if "Region" in one.name)
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{own}")
        page.locator("#open-event").click()
        page.locator("#new-event > summary").click()
        page.fill("#add-event-label", "Eintritt")
        page.locator("#group-new > summary").click()
        page.fill("#group-new-name", "Küche")
        page.locator("#group-new-submit").click()
        expect(page.locator("#live-fields")).to_contain_text("Küche")
        expect(page.locator("#add-event-label")).to_have_value("Eintritt")
        # Nor does it go with the buttons of the open field.
        page.fill("#label_de", "Anders")
        page.locator("#save").click()
        expect(page.locator("#saved")).to_be_visible()
        expect(page.locator("#add-event-label")).to_have_value("Eintritt")


def test_what_is_typed_for_a_group_that_goes_stays(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    service = app.state.metadata
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        group = service.get_set(recipes).definition.groups[0].id
        page.locator(f'[id="new---{group}"] > summary').click()
        page.fill(f'[id="add---{group}-label"]', "Dauer")
        view = service.get_set(recipes)
        changed = remove_group(view.definition, group)
        service.save(recipes, changed, view.name, "", expected_edits=view.edits)
        page.locator("#live-fields .tick").first.click()
        expect(page.locator(f'[id="add---{group}-label"]')).to_have_count(0)
        expect(page.locator("#add---label")).to_be_visible()
        expect(page.locator("#add---label")).to_have_value("Dauer")


def test_the_word_for_what_is_not_saved_counts_the_list(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
        page.locator("#list-copy").click()
        expect(page.locator(".entry-word").first).to_be_visible()
        note = page.locator("#not-saved")
        expect(note).to_be_hidden()
        page.locator(".entry-word").first.fill("Alles")
        expect(note).to_be_visible()
        page.locator("#list-save").click()
        expect(note).to_be_hidden()
        page.fill("#list-new", "Kochen")
        expect(note).to_be_visible()
        page.locator("#list-add-submit").click()
        expect(note).to_be_hidden()


def test_no_button_without_a_script_drops_what_is_typed(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    for has_script in (False, True):
        with browsing(chromium, "de", java_script_enabled=has_script) as page:
            enter(page, app, origin)
            page.goto(f"{origin}/metadata/sets/{recipes}?at=-/ccm:taxonid&part=list")
            if not has_script:
                page.locator("#list-copy").click()
            save, alone = page.locator("#save"), page.locator("#list .saved-alone")
            if has_script:
                expect(save).to_be_visible()
                expect(alone).to_be_hidden()
                page.locator(link("cclom:title")).click()
                page.locator(link("ccm:taxonid")).click()
                expect(alone).to_be_hidden()
            else:
                expect(save).to_be_hidden()
                expect(alone).to_be_visible()
                part(page, "basis")
                expect(save).to_be_visible()


def test_the_tools_of_a_row_wait_for_the_pointer_or_the_focus(
    chromium: Browser, filled: tuple[FastAPI, str, int]
) -> None:
    app, origin, recipes = filled
    seen = "one => getComputedStyle(one).opacity === '1'"
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        page.mouse.move(0, 0)
        row = page.locator("li.field-row").nth(1)
        tools = row.locator(".row-tools")
        height = row.evaluate("one => one.offsetHeight")
        assert not tools.evaluate(seen)
        row.hover()
        assert tools.evaluate(seen)
        assert row.evaluate("one => one.offsetHeight") == height
        page.mouse.move(0, 0)
        assert not tools.evaluate(seen)
        tools.locator("button").first.focus()
        assert tools.evaluate(seen)
    with browsing(chromium, "de", 390, has_touch=True, is_mobile=True) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/sets/{recipes}")
        assert all(one.evaluate(seen) for one in page.locator(".row-tools").all())

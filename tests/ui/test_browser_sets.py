"""The metadata sets in a real Chromium: the table, the two panes of the editor, and what somebody
has typed and not saved."""

import re
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Dialog, Page, expect

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.sources.models import Source
from harvester.ui.i18n import translate
from ui.source_data import add_list
from ui.test_browser import browsing, chromium, clock, enter, look, sets

__all__ = ["chromium", "clock", "sets"]

pytestmark = pytest.mark.browser

SIZES = [((1920, 1080), "de"), ((1920, 1080), "en"), ((1440, 900), "de"), ((390, 844), "de")]


def at(key: str) -> str:
    return f'[id="field---{key}"]'


def link(key: str) -> str:
    return f'[id="field---{key}-link"]'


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
        for fold in ("#more-origins", "#more-language", "#more"):
            page.locator(f"{fold} > summary").click()
        look(page, "set-field-open")

        page.fill(f"#label_{language}", "Stichwörter")
        page.locator("#save").click()
        expect(page.locator("#saved")).to_be_visible()
        expect(page.locator("#editor-status")).to_have_text(text("sets.note.saved"))
        expect(page.locator("#field-title")).to_have_text("Stichwörter")
        expect(page.locator(link("cclom:general_keyword"))).to_contain_text("Stichwörter")
        expect(page.locator("#more-origins")).to_have_attribute("open", "")
        if is_phone:
            page.locator("#to-list").click()
            expect(page.locator(".set-list")).to_be_visible()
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
        expect(page.locator("#parts")).to_be_visible()
        look(page, "set-extension")
        before = scrolls(page)
        assert before[1] > 100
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
        page.locator("#more-language > summary").click()
        name.fill("")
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
        expect(page.locator("#name-form .saved")).to_be_visible()
        page.locator(".lead a").click()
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
        page.fill("#add---label", "Dauer")
        page.locator("#add---submit").click()
        expect(page.locator("#field-title")).to_have_text("Dauer")
        page.fill("#name", "Kochen")
        page.locator("#name-save").click()
        expect(page.locator("#name")).to_have_value("Kochen")

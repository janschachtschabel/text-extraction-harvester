"""What holds for all pages and depends on the browser: the menu of a phone, a label that ticks
its own box, high contrast, and long lists."""

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, expect

from harvester.db import Database
from queue_tools import OPTIONS, urls
from ui.queue_data import queue_of
from ui.source_data import add_website, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, school, still

__all__ = ["chromium", "clock", "school", "still"]
pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [390, 320])
def test_the_menu_of_a_phone(chromium: Browser, still: tuple[FastAPI, str], width: int) -> None:
    app, origin = still
    with browsing(chromium, "de", width, java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/queue")
        menu, nav = page.locator(".menu > summary"), page.locator("nav.navigation")
        expect(menu).to_be_visible()
        expect(nav).to_be_hidden()
        expect(page.get_by_role("button", name="Abmelden")).to_be_hidden()
        heading = page.locator("h1").bounding_box()
        assert heading
        assert heading["y"] < 110  # the page itself begins at the top
        menu.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Abmelden")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        nav.get_by_role("link", name="Nutzer").click()
        expect(page.locator("h1")).to_have_text("Nutzer")
        expect(nav).to_be_hidden()
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/queue")
        page.locator(".menu > summary").click()
        look(page, "menu")


def test_a_wide_window_has_no_menu(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    app, origin = still
    with browsing(chromium, "de", 768) as page:
        enter(page, app, origin)
        page.goto(origin)
        expect(page.locator(".menu")).to_be_hidden()
        expect(page.locator("nav.navigation")).to_be_visible()


def test_a_label_ticks_its_own_box(chromium: Browser, school: tuple[FastAPI, str, int]) -> None:
    app, origin, source_id = school
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/results")
        for kind, name in (("csv", "table_content"), ("json", "content")):  # each has its own box
            page.select_option("#format", kind)
            box = page.locator(f"input[name={name}]")
            was = box.is_checked()
            page.locator(f"label[for={name}]").click()
            expect(box).to_be_checked(checked=not was)


def test_a_step_that_is_not_possible_yet_looks_so(
    chromium: Browser, still: tuple[FastAPI, str], database: Database
) -> None:
    app, origin = still
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        source_id = add_website(app, database)
        page.goto(f"{origin}/sources/{source_id}")
        go = page.locator("#source-start")
        expect(go).to_be_disabled()
        look(page, "source-nothing-chosen")
        paint = "one => getComputedStyle(one).backgroundColor"
        grey = go.evaluate(paint)
        page.get_by_role("checkbox", name="about").first.click()
        expect(page.locator("#source-start")).to_have_text("Weiter mit 1 Seite")
        assert page.locator("#source-start").evaluate(paint) != grey


def test_high_contrast(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database
) -> None:
    """Background colours are gone there, so a tick has to be drawn."""
    app, origin, source_id = school
    sources_of(app).decide_node(source_id, "school.example/articles/old/", "", True)
    with browsing(chromium, "de", forced_colors="active") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        drawn = page.locator("#tree [role=checkbox]").evaluate_all(
            "all => all.map(one => [one.getAttribute('aria-checked'),"
            " getComputedStyle(one, '::before').content.slice(1, 2)])"
        )
        assert ["mixed", "\N{EN DASH}"] in drawn
        page.locator("summary", has_text="articles").first.click()
        ticked = page.locator("#tree [role=checkbox][aria-checked=true]").first
        assert "\N{CHECK MARK}" in ticked.evaluate(
            "one => getComputedStyle(one, '::before').content"
        )
        look(page, "high-contrast")
        page.goto(f"{origin}/queue")
        look(page, "high-contrast-queue")


@pytest.mark.parametrize(("width", "most"), [(1440, 3000), (390, 4600)])
def test_many_runs_and_many_users_stay_short(
    chromium: Browser, still: tuple[FastAPI, str], width: int, most: int
) -> None:
    app, origin = still
    for number in range(40):
        queue_of(app).create_run(f"Vorgang {number}", urls(3, f"h{number}.example"), OPTIONS)
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        for number in range(60):
            app.state.accounts.create_user(f"nutzer{number:02}", "user")
        for path in ("queue", "users"):
            page.goto(f"{origin}/{path}")
            look(page, f"{path}-many")
            height = page.evaluate("document.documentElement.scrollHeight")
            assert height < most, path


def test_a_list_that_goes_on_says_so(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    """Some systems show no scroll bar until somebody scrolls."""
    app, origin = still
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/queue")
        rows = page.locator(".list-rows").first
        assert rows.evaluate("one => one.scrollHeight > one.clientHeight")
        image = rows.evaluate("one => getComputedStyle(one).backgroundImage")
        assert image.count("linear-gradient") == 4

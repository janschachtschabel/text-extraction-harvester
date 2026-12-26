"""What holds for all pages and depends on the browser: the menu of a phone, a label that ticks
its own box, high contrast, and long lists."""

import re

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Locator, Page, Route, expect
from sqlalchemy import update

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.llm.models import LlmJob
from harvester.metadata.definition import parse_definition
from harvester.metadata.models import RecordMetadata
from harvester.records.models import Record, RecordText
from harvester.sources.models import Page as PageRow
from harvester.ui.i18n import LANGUAGES
from queue_tools import OPTIONS, urls
from speed import WAIT
from ui.queue_data import queue_of
from ui.source_data import add_discovery, add_website, compute, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, school, still

__all__ = ["chromium", "clock", "school", "still"]
pytestmark = pytest.mark.browser


@pytest.mark.parametrize("width", [390, 320])
def test_the_menu_of_a_phone(chromium: Browser, still: tuple[FastAPI, str], width: int) -> None:
    """What folds away are the pages; the menu of the user stands beside it."""
    app, origin = still
    with browsing(chromium, "de", width, java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs")
        menu, nav = page.locator(".menu > summary"), page.locator("nav.navigation")
        expect(menu).to_be_visible()
        expect(nav).to_be_hidden()
        expect(page.get_by_role("button", name="Abmelden")).to_be_hidden()
        heading = page.locator("h1").bounding_box()
        assert heading
        assert heading["y"] < 110  # the page itself begins at the top
        menu.focus()
        page.keyboard.press("Enter")
        expect(nav).to_be_visible()
        expect(page.locator("#user-menu > summary")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        nav.get_by_role("link", name="Nutzer").click()
        expect(page.locator("h1")).to_have_text("Nutzer")
        expect(nav).to_be_hidden()
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs")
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
        page.click("#to-files")
        for kind, name in (("csv", "table_content"), ("json", "content")):  # each has its own box
            page.select_option("#format", kind)
            box = page.locator(f"#files-panel input[name={name}]")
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
        page.goto(f"{origin}/jobs")
        look(page, "high-contrast-queue")


@pytest.mark.parametrize(("width", "most"), [(1440, 3000), (390, 5600)])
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
        for path in ("jobs", "users"):
            page.goto(f"{origin}/{path}")
            look(page, f"{path}-many")
            height = page.evaluate("document.documentElement.scrollHeight")
            assert height < most, path


def test_a_list_that_goes_on_says_so(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    """Some systems show no scroll bar until somebody scrolls."""
    app, origin = still
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs?view=pages")
        rows = page.locator(".list-rows").first
        assert rows.evaluate("one => one.scrollHeight > one.clientHeight")
        image = rows.evaluate("one => getComputedStyle(one).backgroundImage")
        assert image.count("linear-gradient") == 4


# How much room something takes


def screens(page: Page) -> float:
    found = page.evaluate("document.documentElement.scrollHeight / innerHeight")
    assert isinstance(found, float | int)
    return float(found)


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize(("width", "most"), [(1440, 2.2), (390, 4.5), (320, 4.5)])
def test_a_very_long_text_has_a_box(
    chromium: Browser,
    school: tuple[FastAPI, str, int],
    database: Database,
    width: int,
    most: float,
    script: bool,
) -> None:
    """The link to a place in it moves the text, and the keyboard does, too."""
    app, origin, source_id = school
    place = "Das hat Ada Weber geschrieben."
    words = "Ein Satz, der nicht viel sagt, aber Platz braucht. " * 40
    text = "\n\n".join([*[words] * 40, place, *[words] * 40])
    with database.write() as session:
        session.execute(update(RecordText).values(content=text))
    compute(app)
    values = {"cm:author": {"value": "Ada Weber", "origin": "llm", "evidence": place}}
    with database.write() as session:
        session.execute(update(RecordMetadata).values(values=values))
    with browsing(chromium, "de", width, java_script_enabled=script) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/results/1")
        if script:
            look(page, "record-long-text")
        assert screens(page) <= most
        box, mark = page.locator(".record-text"), page.locator("mark")
        assert box.evaluate("one => one.scrollTop") == 0
        expect(mark).not_to_be_in_viewport()
        page.locator("[id='to-cm:author']").click()
        expect(mark).to_be_in_viewport()
        assert box.evaluate("one => one.scrollTop") > 0
        if script and width == 1440:
            look(page, "record-long-text-place")
            box.focus()
            page.keyboard.press("Home")
            expect(mark).not_to_be_in_viewport()


@pytest.mark.parametrize(("width", "most"), [(1440, 1.6), (390, 4.6)])
def test_the_lists_of_values_stay_short(
    chromium: Browser, still: tuple[FastAPI, str], width: int, most: float
) -> None:
    app, origin = still
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/lists")
        look(page, "lists")
        assert screens(page) <= most
        if width < 720:
            page.locator("#filter-fold-summary").click()
        page.fill("#filter-text", "fach")
        page.keyboard.press("Enter")
        expect(page.get_by_role("link", name="Fach", exact=True)).to_be_visible()
        look(page, "lists-found")


@pytest.mark.parametrize("width", [390, 320])
@pytest.mark.parametrize("language", LANGUAGES)
def test_a_phone_reaches_all_tabs(
    chromium: Browser, school: tuple[FastAPI, str, int], language: Language, width: int
) -> None:
    app, origin, source_id = school
    app.state.accounts.set_language(1, language)
    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/settings")
        tabs = page.locator(".tabs a").all()

        def in_sight(tab: Locator) -> bool:
            place = tab.bounding_box()
            assert place
            return place["x"] >= 0 and place["x"] + place["width"] <= width

        # One row that scrolls: the open one is in sight, a part of another says that there is more.
        assert len({box["y"] for tab in tabs if (box := tab.bounding_box())}) == 1
        assert in_sight(page.locator(".tabs a[aria-current=page]"))
        assert not all(in_sight(tab) for tab in tabs)
        for tab in tabs:
            tab.focus()
            page.wait_for_timeout(50)
            assert in_sight(tab)
        assert page.evaluate("document.documentElement.scrollWidth") <= width


@pytest.mark.parametrize("width", [1440, 390])
def test_a_very_long_title_is_cut_in_lists(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, width: int
) -> None:
    app, origin, source_id = school
    long = "Ein Titel, der kein Ende nimmt, " * 70
    with database.write() as session:
        session.execute(update(Record).where(Record.id == 1).values(title=long))
        session.execute(update(PageRow).where(PageRow.source_id == source_id).values(title=long))
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        for path in (f"{base}/results", base):
            page.goto(path)
            rows = page.locator(".list-rows tbody tr")
            highest = rows.evaluate_all("all => Math.max(...all.map(one => one.clientHeight))")
            assert highest <= 125, path
        page.goto(f"{base}/results")
        link = page.locator("#record-1")
        look(page, "results-long-title")
        assert link.text_content() == long  # for a screen reader
        link.click()
        assert page.locator("h1").inner_text() == long.strip()


def test_back_leads_to_the_list_before_the_filter(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, clock: Clock
) -> None:
    app, origin, source_id = school
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources")
        page.locator(f"#source-{source_id}-link").click()
        title, found = page.locator("#pages-title"), page.locator("#pages .found-count")
        everything = found.inner_text()
        page.fill("#filter-text", "old")
        page.locator("#filter-submit").click()
        expect(found).to_have_text("5 Seiten")
        # A tick and a refresh are no steps to go back to.
        page.locator(".page-table .tick").first.click()
        expect(page.locator(".page-table .tick[aria-checked=true]")).to_have_count(1)
        page.locator("#pages-all").click()
        expect(found).to_have_text(everything)
        page.go_back()
        expect(found).to_have_text("5 Seiten")
        expect(page.locator("#filter-text")).to_have_value("old")
        page.go_back()
        expect(found).to_have_text(everything)
        expect(title).to_have_text("Alle Seiten")
        assert page.url == base
        page.go_forward()
        expect(found).to_have_text("5 Seiten")
        page.go_back()
        expect(found).to_have_text(everything)
        page.go_back()
        expect(page).to_have_url(f"{origin}/sources")

        # Back once more, before the page made again has its script.
        page.goto(base)
        page.fill("#filter-text", "old")
        page.locator("#filter-submit").click()
        expect(found).to_have_text("5 Seiten")
        page.goto(f"{origin}/sources")
        page.go_back()
        expect(found).to_have_text("5 Seiten")
        scripts: list[Route] = []
        page.route(re.compile(r"/static/ui\.js"), lambda route: scripts.append(route), times=1)
        page.reload(wait_until="commit")
        expect(found).to_have_text("5 Seiten")
        page.evaluate("history.back()")
        expect(page).to_have_url(base)
        scripts[0].continue_()
        expect(found).to_have_text(everything)

        # A list that is live keeps its place in the history.
        add_discovery(database, clock, source_id, state="running", finished_at=None, found=67)
        page.goto(base)
        page.fill("#filter-text", "old")
        page.locator("#filter-submit").click()
        expect(found).to_have_text("5 Seiten")
        with page.expect_response(re.compile("/view$")):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.go_back()
        expect(found).to_have_text(everything)
        with page.expect_response(re.compile("/view$")):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(found).to_have_text(everything)
        assert page.url == base


@pytest.mark.parametrize("script", [True, False])
def test_a_field_in_a_folded_group(
    chromium: Browser, still: tuple[FastAPI, str], script: bool
) -> None:
    """What was just clicked stays in sight, also when its group is off with it."""
    app, origin = still
    groups = [{"id": one, "label": {"de": one}} for one in ("eins", "zwei")]
    fields = [
        {"key": key, "label": {"de": key}, "type": "text", "group": group, "active": active}
        for key, group, active in (("a", "eins", True), ("b", "zwei", False), ("c", "zwei", False))
    ]
    definition = parse_definition({"fields": fields, "groups": groups})
    with browsing(chromium, "de", java_script_enabled=script) as page:
        enter(page, app, origin)
        set_id = app.state.metadata.create(definition, "Rezepte", "", 1)
        page.goto(f"{origin}/metadata/sets/{set_id}")
        tick = page.locator("[id='field---b-tick']")
        expect(tick).to_be_hidden()
        page.locator(".fold > summary", has_text="zwei").click()
        page.locator("[id='field---c-up']").click()
        expect(page.locator("[id='field---c-up']")).to_have_count(0)
        expect(tick).to_be_visible()
        for state in ("true", "false"):
            tick.click()
            expect(tick).to_have_attribute("aria-checked", state)
            expect(tick).to_be_visible()
        if script:
            expect(tick).to_be_focused()
            look(page, "set-group-off")


def test_the_head_says_that_the_ai_has_stopped(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, clock: Clock
) -> None:
    app, origin, source_id = school
    with database.write() as session:
        values = {"source_id": source_id, "kind": "run", "state": "active", "records": 3}
        session.add(LlmJob(**values, created_at=clock()))
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/runs")
        state = page.locator(".source-bar .state")
        expect(state).not_to_contain_text("KI angehalten")
        with database.write() as session:
            session.execute(update(LlmJob).values(state="paused", reason="cap"))
        expect(state).to_contain_text("KI angehalten", timeout=WAIT * 1000)
        look(page, "ai-stopped")

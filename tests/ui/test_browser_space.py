"""What somebody works with is in sight as soon as the page is there: nothing big stands above it,
and what belongs together stands beside each other."""

import re

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import update

from conftest import Clock
from harvester.db import Database
from harvester.records.models import RecordText
from ui.chatting import SET_CARD, add_card
from ui.source_data import SITE, add_records, add_run, compute, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look
from ui.test_browser_chat import old_chat, selection
from ui.test_browser_column import llm, origin, school
from ui.test_browser_frame import resize

__all__ = ["chromium", "clock", "llm", "origin", "school"]
pytestmark = pytest.mark.browser

FIRST_ROW = 330  # pixels from the top, on a window of 1920 x 1080


def top_of(page: Page, selector: str) -> float:
    box = page.locator(selector).first.bounding_box()
    assert box
    return box["y"]


def test_the_tree_begins_near_the_top(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    origin, source_id = school
    path = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de", 1920) as page:
        resize(page, 1920, 1080)
        enter(page, app, origin)
        page.goto(path)
        expect(page.locator("#suggestion")).not_to_have_attribute("open", "")
        assert top_of(page, "#tree-rows .node") <= FIRST_ROW
        look(page, "space-1-tree")
        # The same with the chat beside it, and with a proposal of the model.
        chat_id = old_chat(app, source_id)
        page.goto(f"{origin}/chats/{chat_id}")
        assert top_of(page, "#tree-rows .node") <= FIRST_ROW
        look(page, "space-2-tree-and-chat")
        card = add_card(app, chat_id, "selection", selection(8), source_id=source_id)
        page.goto(path)
        assert top_of(page, f"#proposal-{card}-lines-rows .node") <= FIRST_ROW
        page.goto(f"{origin}/chats/{chat_id}#chat-end")
        assert page.evaluate("scrollY") == 0
        expect(page.locator("#chat-text")).to_be_in_viewport(ratio=1)


def test_one_head_on_every_page_of_a_source(
    chromium: Browser, app: FastAPI, database: Database, clock: Clock, school: tuple[str, int]
) -> None:
    origin, source_id = school
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        # On the way to the first reading there are the steps, and no tab that says the same.
        page.goto(base)
        expect(page.locator(".steps [aria-current]")).to_have_text(re.compile("Seiten"))
        expect(page.locator("#tab-pages, #tab-metadata")).to_have_count(0)
        for name in ("results", "runs", "settings"):
            page.click(f"#tab-{name}")
            expect(page.locator(f"#tab-{name}")).to_have_attribute("aria-current", "page")
        page.click("#step-pages")
        expect(page).to_have_url(base)

        sources_of(app).decide_node(source_id, "school.example/", "", True)
        urls = [f"{SITE}aktuelles/{n}" for n in range(1, 4)]
        add_records(database, clock, source_id, urls)
        add_run(database, clock, source_id)
        tops = set()
        for tab in ("", "/metadata", "/results", "/runs", "/statistics", "/settings"):
            page.goto(base + tab)
            expect(page.locator(".steps")).to_have_count(0)
            head = page.locator("#source-head")
            expect(head.locator("h1")).to_have_text("Schule am See")
            for button in ("#source-update", "#source-more", "#open-chat"):
                expect(head.locator(button)).to_be_visible()
            tops.add(top_of(page, ".tabs"))
            tops.add(top_of(page, ".source-figures"))
        assert max(tops) - min(tops) < 12  # nothing jumps from tab to tab, and all is one line


def test_a_result_and_its_text_side_by_side(
    chromium: Browser, app: FastAPI, database: Database, clock: Clock, school: tuple[str, int]
) -> None:
    origin, source_id = school
    urls = [f"{SITE}aktuelles/{n}" for n in range(1, 4)]
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    add_records(database, clock, source_id, urls)
    add_run(database, clock, source_id)
    compute(app)
    with database.write() as session:
        session.execute(update(RecordText).values(content="Ein langer Text.\n\n" * 900))
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/results")
        # Columns without a choice, as many as there is room for.
        shown = page.locator("#records thead th").locator("visible=true")
        expect(shown).to_have_count(5)  # the page and four fields; all are new, so no state
        page.click("#to-files")
        expect(page.locator("#files-order")).to_be_in_viewport()
        page.keyboard.press("Escape")
        expect(page.locator("#files-order")).to_be_hidden()
        page.locator("[id^=record-]").first.click()
        text = page.locator(".record-text")
        page.locator("#page-data").evaluate("one => one.open = true")
        page.evaluate("scrollTo(0, 900)")
        expect(page.locator("#text-title")).to_be_in_viewport()
        assert text.evaluate("one => one.scrollHeight > one.clientHeight")
        page.evaluate("scrollTo(0, 0)")
        page.click("#record-next")
        expect(page.locator(".record-way")).to_contain_text("2 von 3")
        look(page, "space-3-record")


def test_a_new_set_opens_beside_the_chat(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    """Nobody leaves the chat to look at what it has made."""
    origin, source_id = school
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = old_chat(app, source_id)
    card = add_card(app, chat_id, "set", SET_CARD, source_id=source_id)
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        expect(page.locator("main #tree-rows")).to_be_visible()
        look(page, "space-4-set-card")
        page.click(f"#chat-proposal-{card}-confirm")
        expect(page).to_have_url(re.compile(r"/metadata/sets/\d+"))
        expect(page.locator("main input[name=name]")).to_have_value("Rezepte")
        expect(page.locator("#chat-text")).to_be_visible()
        # One click more, and the source uses it.
        page.click(f"[id^=chat-proposal-{card}-use-]")
        expect(page).to_have_url(re.compile(rf"/sources/{source_id}/metadata\?set=\d+"))
        expect(page.get_by_role("radio", name="Rezepte")).to_be_checked()
        look(page, "space-5-set-taken")

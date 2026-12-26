"""The tree in a real browser: a flat website whose sitemaps make its parts, and a proposal as the
same tree, on the page of the source and in a chat."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect

from conftest import Clock
from fakes.llm import FakeLlm
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.proposals.kinds import Line, Selection
from harvester.sources.service import FoundPage
from ui.chatting import add_card
from ui.judging import connect, selection_of
from ui.source_data import SITE, add_discovery, add_website, decisions
from ui.test_browser import browsing, chromium, clock, enter, look, served
from ui.test_chat import new_chat

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser

HOST = "school.example/"
# How a large website without folders looks: 6,247 pages in 16 files and interfaces.
KINDS: dict[str, tuple[int, str]] = {
    "sitemap:portal-sitemap.xml": (1000, "Fachportal Physik: Unterrichtsideen und Materialien"),
    "sitemap:portal-sitemap2.xml": (1000, "Themenseite Vulkane und Erdbeben"),
    "sitemap:portal-sitemap3.xml": (412, "Themenseite Demokratie"),
    "wordpress:posts": (980, "Neue Lernmaterialien im Februar"),
    "sitemap:post-sitemap2.xml": (640, "Rückblick auf die Fachtagung"),
    "sitemap:page-sitemap.xml": (214, "Über das Projekt"),
    "sitemap:lehrplan_thema-sitemap.xml": (505, "Bruchrechnung in Klasse 6"),
    "sitemap:tribe_events-sitemap.xml": (188, "Online-Seminar: Freie Bildungsmaterialien"),
    "sitemap:category-sitemap.xml": (96, "Kategorie Mathematik"),
    "sitemap:post_tag-sitemap.xml": (870, "Schlagwort Unterricht"),
    "sitemap:author-sitemap.xml": (42, "Beiträge von Erika Muster"),
    "sitemap:video-sitemap.xml": (120, "Video: So funktioniert Fotosynthese"),
    "sitemap:attachment-sitemap.xml": (75, "Bild Schulhof"),
    "sitemap:sitemap-misc.xml": (12, "Sitemap"),
    "feed": (8, "Aktuelle Meldung"),
    "link": (31, "Impressum"),
}
SAID: dict[str, tuple[str, str]] = {
    "portal": ("take", "Fach- und Themenseiten mit Inhalten für den Unterricht"),
    "post": ("take", "Redaktionelle Beiträge mit eigenem Text"),
    "lehrplan": ("unsure", "Könnten Inhalte oder nur Listen von Links sein"),
    "video": ("unsure", "Oft nur ein Video mit einem Satz Beschreibung"),
}


@pytest.fixture
def site(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[str, int]]:
    app.state.accounts.complete_setup("jan", "correct horse", None)
    pages = [
        FoundPage(f"{SITE}{n}-{m}", origin, f"{title} {m + 1}")
        for n, (origin, (count, title)) in enumerate(KINDS.items())
        for m in range(count)
    ]
    pages += [
        FoundPage(f"{SITE}{folder}/{n}", "link", f"{folder} {n}")
        for folder in ("downloads/arbeitsblaetter", "downloads/plakate", "en")
        for n in range(18)
    ]
    source_id = add_website(app, database, pages, name="Freie Bildung")
    add_discovery(database, clock, source_id, found=len(pages), stage={"complete": True})
    with served(app) as origin:
        yield origin, source_id


def proposal() -> Selection:
    lines = []
    for number, (origin, (count, title)) in enumerate(KINDS.items(), 1):
        name = origin.partition(":")[2]
        found = next((said for start, said in SAID.items() if name.startswith(start)), None)
        if name.startswith("post_tag") or found is None:
            found = ("leave", "Listen, Verwaltung oder nur kurze Hinweise")
        values: dict[str, Any] = {"node": HOST, "origin": origin, "pages": count}
        values |= {"verdict": found[0], "choice": "ask" if found[0] == "unsure" else found[0]}
        samples = tuple(f"{title} {n}" for n in (1, 2, 3))
        lines.append(Line(number=number, reason=found[1], samples=samples, **values))
    for number, folder in enumerate(("downloads/arbeitsblaetter/", "downloads/plakate/"), 17):
        more: dict[str, Any] = {"node": HOST + folder, "verdict": "take", "choice": "take"}
        lines.append(Line(number=number, reason="Material zum Herunterladen", pages=18, **more))
    return Selection(wish="Alle Inhalte für den Unterricht, keine Termine", lines=tuple(lines))


def tick(page: Page, box: str, name: str) -> Any:
    return page.locator(box).get_by_role(
        "checkbox", name=re.compile(rf"(Read )?{name}( lesen)?( \(.*\))?$")
    )


def confirm(page: Page, card: int) -> None:
    """In the head where it is in sight, else below the tree."""
    name = f"#proposal-{card}-confirm"
    page.click(name if page.locator(name).is_visible() else "#proposal-take")


WIDE = [(1920, "de"), (1920, "en"), (1440, "de"), (390, "de")]


@pytest.mark.parametrize(("width", "language"), WIDE)
def test_choose_in_the_tree(
    chromium: Browser,
    app: FastAPI,
    database: Database,
    site: tuple[str, int],
    width: int,
    language: Language,
) -> None:
    origin, source_id = site
    german = language == "de"
    with browsing(chromium, language, width) as page:
        if width == 1920:
            page.set_viewport_size({"width": 1920, "height": 1080})
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        chosen, box = page.locator("#decide-chosen"), "#tree-rows"
        expect(chosen).to_have_text(re.compile(r"^0 (von|of) 6[.,]247"))
        page.click("#decide-all")
        expect(chosen).to_have_text(re.compile(r"^6[.,]247 "))
        page.click("#decide-none")
        expect(chosen).to_have_text(re.compile("^0 "))
        only = "Nur diese" if german else "Only this"
        button = page.locator(box).get_by_role("button", name=f"{only} Portal", exact=True)
        expect(button).to_be_visible()
        button.focus()
        page.keyboard.press("Enter")
        expect(chosen).to_have_text(re.compile(r"^2[.,]412 "))
        expect(button).to_be_focused()
        expect(tick(page, box, "Portal")).to_have_attribute("aria-checked", "true")
        tick(page, box, "Beiträge" if german else "Posts").click()
        expect(chosen).to_have_text(re.compile(r"^4[.,]032 "))
        page.locator(f"{box} summary", has_text="Übersicht" if german else "Overview").click()
        expect(tick(page, box, "Schlagwörter" if german else "Tags")).to_be_visible()
        look(page, "tree-1-chosen")

        page.fill("#tree-find", "port")
        page.click("#tree-find-submit")
        expect(chosen).to_have_text(re.compile(r"^2[.,]412 (von|of) 2[.,]412"))
        look(page, "tree-2-found")
        page.click("#decide-none")
        expect(chosen).to_have_text(re.compile("^0 "))
        page.click("#tree-all")
        expect(chosen).to_have_text(re.compile(r"^1[.,]620 "))
    now = [one for one in decisions(database, source_id).values() if one == "selected"]
    assert len(now) == 1620


def test_a_button_works_as_soon_as_it_is_there(
    chromium: Browser, app: FastAPI, site: tuple[str, int]
) -> None:
    """Without a pause in which it would send the form as a new page and lose the focus."""
    origin, source_id = site
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        page.evaluate("""() => {
            window.isSamePage = true;
            const press = () => [...document.querySelectorAll(".node-only")]
                .find((one) => one.textContent.endsWith(" Portal")).click();
            document.addEventListener("htmx:afterSwap", () => setTimeout(press), { once: true });
        }""")
        page.click("#decide-all")
        expect(page.locator("#decide-chosen")).to_have_text(re.compile(r"^2\.412 "))
        assert page.evaluate("window.isSamePage") is True


@pytest.mark.parametrize(("width", "language"), WIDE)
def test_a_proposal_is_the_same_tree(
    chromium: Browser,
    app: FastAPI,
    database: Database,
    site: tuple[str, int],
    width: int,
    language: Language,
) -> None:
    origin, source_id = site
    german = language == "de"
    with database.write() as session:
        card = app.state.proposals.add(session, "selection", proposal(), source_id=source_id, by=1)
    with FakeLlm() as llm, browsing(chromium, language, width) as page:
        connect(app, llm)
        if width == 1920:
            page.set_viewport_size({"width": 1920, "height": 1080})
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        box = f"#proposal-{card}-lines-rows"
        expect(page.locator(f"{box} .node-name").nth(1)).to_have_text("Lehrplan Thema")
        expect(page.locator("#tree")).to_be_hidden()
        look(page, "tree-3-proposal")
        heading = page.locator(".proposal-heading")
        tick(page, box, "Lehrplan Thema").click()
        expect(tick(page, box, "Lehrplan Thema")).to_have_attribute("aria-checked", "true")
        expect(page.locator(f"{box} .pill-warn")).to_have_count(1)
        page.locator(f"{box}").get_by_role(
            "button", name="Nur diese downloads" if german else "Only this downloads"
        ).click()
        expect(heading).to_have_text(re.compile(": 36 "))
        page.click(f"#proposal-{card}-lines-all")
        expect(heading).to_have_text(re.compile(r": 6[.,]229 "))
        page.click(f"#proposal-{card}-lines-none")
        expect(heading).to_have_text(re.compile(r"6[.,]229 "))
        tick(page, box, "Portal").click()
        expect(heading).to_have_text(re.compile(r": 2[.,]412 "))
        confirm(page, card)
        expect(page.locator("#proposal-done")).to_be_visible()
        expect(page.locator("#decide-chosen")).to_have_text(re.compile(r"^2[.,]412 "))


@pytest.mark.parametrize("width", [1920, 390])
def test_the_tree_in_a_chat(
    chromium: Browser, app: FastAPI, site: tuple[str, int], width: int
) -> None:
    origin, source_id = site
    with FakeLlm() as llm, browsing(chromium, "de", width) as page:
        connect(app, llm)
        chat_id = new_chat(app, source_id=source_id)
        payload = proposal().model_dump()
        card = add_card(app, chat_id, "selection", payload, source_id=source_id)
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        # On a wide window the tree is beside the chat, else in the card.
        own = "" if width == 1920 else "chat-"
        rows = page.locator(f"#{own}proposal-{card}-lines-rows")
        assert rows.evaluate("one => one.clientHeight") <= 430
        look(page, "tree-4-chat")
        rows.evaluate("one => one.scrollTop = 200")
        box = f"#{own}proposal-{card}-lines-rows"
        tick(page, box, "Videos").dispatch_event("click")
        expect(tick(page, box, "Videos")).to_have_attribute("aria-checked", "true")
        assert rows.evaluate("one => one.scrollTop") == 200
        page.goto(f"{origin}/sources/{source_id}?proposal={card}")
        look(page, "tree-5-of-a-chat")
        page.click(f"#proposal-{card}-lines-none")
        expect(page.locator("main .proposal-heading")).to_contain_text("Keine der")
        confirm(page, card)
        expect(page.locator("#proposal-done")).to_contain_text("Übernommen")


def test_a_proposal_without_a_script(
    chromium: Browser, app: FastAPI, database: Database, site: tuple[str, int]
) -> None:
    origin, source_id = site
    with database.write() as session:
        card = app.state.proposals.add(session, "selection", proposal(), source_id=source_id, by=1)
    with FakeLlm() as llm, browsing(chromium, "de", java_script_enabled=False) as page:
        connect(app, llm)
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        box = f"#proposal-{card}-lines-rows"
        page.locator(box).get_by_role("button", name="Nur diese Portal", exact=True).click()
        expect(page.locator(".proposal-heading")).to_contain_text("2.412 von")
        tick(page, box, "school.example").click()
        expect(page.locator(".proposal-heading")).to_contain_text("6.229 von")
        assert {one.choice for one in selection_of(app, card).lines} == {"take"}
        confirm(page, card)
        page.click("#decide-none")
        expect(page.locator("#decide-chosen")).to_contain_text("0 von 6.247")

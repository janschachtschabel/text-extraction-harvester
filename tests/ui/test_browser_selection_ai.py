"""The suggestion of a selection in a real browser: how the card looks and how long it is, and that
nothing is lost while the page loads itself again."""

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, expect
from sqlalchemy import update

from conftest import Clock
from fakes.llm import FakeLlm, Reply
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.sources.models import Discovery, Source
from harvester.sources.service import FoundPage, note_fit
from harvester.ui.i18n import translate
from selection.oracle import answer, asks_for, between, user_text
from speed import WAIT
from ui.judging import connect, finish, judging
from ui.source_data import SITE, add_discovery, add_website, decisions, page_ids
from ui.test_browser import browsing, chromium, clock, enter, look, served
from ui.test_search import add_searcher

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser

WIDTHS = ((1440, 2000), (390, 4500))  # and how high the card may be there
FOLDERS = {
    "aktuelles": ("take", "Berichte aus dem Schulleben mit Datum und Verfasser"),
    "projekte": ("take", "Längere Texte über Projekte der Klassen"),
    "termine": ("leave", "Nur Termine ohne eigenen Text"),
    "speiseplan": ("leave", "Listen mit Mahlzeiten"),
    "archiv": ("mixed", "Artikel und alte Formulare durcheinander"),
    "ags": ("unsure", "Könnten Artikel oder nur kurze Angebote sein"),
}
TITLES = {
    "aktuelles": "Unser Tag der offenen Tür",
    "projekte": "Wir bauen ein Insektenhotel",
    "termine": "Elternabend der 5. Klassen",
    "speiseplan": "Mensa in Woche",
    "archiv": "Sommerfest",
    "ags": "Schach-AG",
}


def school_pages() -> list[FoundPage]:
    return [
        FoundPage(f"{SITE}{folder}/{n}", "sitemap:posts.xml", f"{TITLES[folder]} {n}")
        for folder in FOLDERS
        for n in range(1, 61 if folder in ("aktuelles", "archiv") else 13)
    ]


def says(body: dict[str, Any]) -> Reply:
    kind, text = asks_for(body), user_text(body)
    if kind == "groups":
        rows = []
        for line in between(text, "groups").split("\n"):
            if line[0].isdigit():
                name = line.partition(". ")[2].split(" ")[0].split("/")[-2]
                by_name = ORDER[sum(map(ord, name)) % len(ORDER)], "Das sagt der Name des Bereichs"
                verdict, reason = FOLDERS.get(name) or by_name
                n = int(line.partition(".")[0])
                rows.append({"n": n, "verdict": verdict, "reason": reason})
        return answer({"groups": rows})
    numbers = [int(line.partition(".")[0]) for line in between(text, "pages").split("\n")]
    if kind == "misfits":
        wrong = [{"n": n, "reason": "Nur ein Termin"} for n in numbers if n % 5 == 0]
        return answer({"misfits": wrong, "unsure": []})
    found = {"take": [n for n in numbers if n % 3], "leave": [n for n in numbers if not n % 3]}
    return answer(found | {"unsure": [], "why_leave": "Nur ein Formular", "why_unsure": ""})


ORDER = ("unsure", "take", "leave", "mixed")


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        fake.reply = says
        yield fake


@pytest.fixture
def site(app: FastAPI, database: Database, llm: FakeLlm, clock: Clock) -> Iterator[tuple[str, int]]:
    """A school with 156 pages and a model; its origin, and the source."""
    app.state.accounts.complete_setup("jan", "correct horse", None)
    connect(app, llm)
    source_id = add_website(app, database, school_pages(), name="Schule am See")
    add_discovery(database, clock, source_id, stage={"complete": True})
    with served(app) as origin:
        yield origin, source_id


@pytest.mark.parametrize("width", [one for one, _ in WIDTHS])
@pytest.mark.parametrize("language", ["de", "en"])
def test_from_the_wish_to_the_ticks(
    chromium: Browser,
    app: FastAPI,
    database: Database,
    clock: Clock,
    site: tuple[str, int],
    language: Language,
    width: int,
) -> None:
    origin, source_id = site
    path = f"{origin}/sources/{source_id}"
    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(path)
        look(page, "suggest-1-offer")
        page.fill("#suggest-wish", "Alle Artikel")
        page.click("#suggest-submit")
        expect(page.locator("#suggest-cancel")).to_be_visible()
        look(page, "suggest-2-works")
        with judging(app):
            # By itself: the page looks for it.
            expect(page.locator(".proposal-heading")).to_be_visible(timeout=WAIT * 1000)
        expect(page.locator("#live-status")).to_have_text(translate(language, "suggest.is_there"))
        look(page, "suggest-3-card")

        archive = page.get_by_role("checkbox", name=re.compile("archiv")).first
        expect(archive).to_have_attribute("aria-checked", "mixed")
        page.locator(".proposal-line", has_text="archiv").locator("a").click()
        first = page.locator(".page-table .tick").first
        expect(first).to_have_attribute("aria-checked", "true")
        first.click()
        expect(first).to_have_attribute("aria-checked", "false")
        look(page, "suggest-4-pages")
        page.click("#back-to-proposal")

        club = page.locator(".proposal-line", has_text="ags")
        club.get_by_role("button", name=translate(language, "proposal_choice.take")).click()
        pressed = club.locator("[aria-pressed=true]")
        expect(pressed).to_have_text(translate(language, "proposal_choice.take"))
        page.click(".proposal-end button >> nth=0")
        expect(page.locator("#proposal-done")).to_be_visible()
        look(page, "suggest-5-done")
        now = [one for one in decisions(database, source_id).values() if one == "selected"]
        assert len(now) == 60 + 12 + 12 + 39

        page.click("#suggestion-summary")
        look(page, "suggest-6-again")
        page.fill("#suggest-misfit", "Termine")
        page.click("#misfits-submit")
        with judging(app):
            expect(page.locator(".proposal-heading")).to_be_visible(timeout=WAIT * 1000)
        look(page, "suggest-7-misfits")
        page.locator(".proposal-end form button.secondary").click()

        ids = page_ids(database, source_id)
        with database.write() as session:
            doubts = {ids[f"{SITE}aktuelles/{n}"]: "Nur eine Ankündigung" for n in range(1, 4)}
            session.execute(update(Source).values(wish="Alle Artikel", check_fit=True))
            # A page that somebody has decided about gets no doubt; these are taken by the rule.
            note_fit(session, source_id, doubts, clock())
        page.goto(path)
        page.click("#show-doubtful")
        expect(page.locator(".doubt-choice")).to_have_count(3)
        look(page, "suggest-8-doubts")


def test_card_of_60_groups_and_1000_pages(
    chromium: Browser, app: FastAPI, database: Database, llm: FakeLlm, clock: Clock
) -> None:
    app.state.accounts.complete_setup("jan", "correct horse", None)
    connect(app, llm)
    # Words of their own: folders that only count something would be one group.
    names = [f"bereich-{one}{two}" for one in "abcdef" for two in "ghijklmnop"]
    pages = [
        FoundPage(f"{SITE}{names[n % 60]}/{n:04}", "link", f"Eine Seite mit Titel Nummer {n}")
        for n in range(1020)
    ]
    source_id = add_website(app, database, pages, name="Schule am See")
    app.state.judgements.begin(source_id, 1, "Alle Artikel")
    finish(app, source_id)
    with served(app) as origin:
        for width, most in WIDTHS:
            with browsing(chromium, "de", width) as page:
                enter(page, app, origin)
                page.goto(f"{origin}/sources/{source_id}")
                assert page.locator(".proposal-line").count() == 60
                assert page.locator(".proposal-part").count() == 3
                box = page.locator("#suggestion").bounding_box()
                assert box
                assert box["height"] <= most
                look(page, "suggest-9-large")


def test_nothing_is_lost_while_the_page_loads_itself(
    chromium: Browser, app: FastAPI, database: Database, clock: Clock, site: tuple[str, int]
) -> None:
    origin, source_id = site
    path = f"{origin}/sources/{source_id}"
    with database.write() as session:
        session.execute(update(Discovery).values(state="running", finished_at=None))

    def polled() -> None:
        with page.expect_response(re.compile("/view$"), timeout=WAIT * 1000):
            pass
        page.wait_for_timeout(300)  # what the answer would change

    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(path)
        page.fill("#suggest-wish", "Alles über Bienen")
        polled()
        expect(page.locator("#suggest-wish")).to_be_focused()
        page.locator("#filter-text").evaluate("one => one.blur()")
        page.locator("#suggest-wish").evaluate("one => one.blur()")
        with database.write() as session:
            session.execute(update(Discovery).values(found=77))
        polled()
        expect(page.locator(".source-news").first).to_contain_text("77")
        expect(page.locator("#suggest-wish")).to_have_value("Alles über Bienen")

        app.state.judgements.begin(source_id, 1, "Alle Artikel")
        with database.write() as session:
            session.execute(update(Discovery).values(state="finished", finished_at=clock()))
        finish(app, source_id)
        with database.write() as session:
            session.execute(update(Discovery).values(state="running", finished_at=None))
        page.goto(path)
        club = page.locator(".proposal-line", has_text="ags")
        club.locator("button").first.click()
        expect(club.locator("[aria-pressed=true]")).to_have_text("nehmen")
        fit = page.locator("[name=check_fit]")
        fit.check()
        polled()
        page.locator("body").evaluate("() => document.activeElement.blur()")
        with database.write() as session:
            session.execute(update(Discovery).values(found=88))
        polled()
        expect(page.locator(".source-news").first).to_contain_text("88")
        expect(club.locator("[aria-pressed=true]")).to_have_text("nehmen")
        expect(fit).to_be_checked()


def test_without_a_script(
    chromium: Browser, app: FastAPI, database: Database, site: tuple[str, int]
) -> None:
    origin, source_id = site
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        page.click("#suggest-submit")
        finish(app, source_id)
        page.reload()
        page.locator(".proposal-line", has_text="ags").locator("button").first.click()
        expect(
            page.locator(".proposal-line", has_text="ags").locator("[aria-pressed=true]")
        ).to_have_text("nehmen")
        page.locator(".proposal-line", has_text="archiv").locator("a").click()
        page.locator(".page-table .tick").first.click()
        page.click("#back-to-proposal")
        page.click(".proposal-end button >> nth=0")
        expect(page.locator("#proposal-done")).to_contain_text("Übernommen")
    assert json.dumps(sorted(set(decisions(database, source_id).values()))) == (
        '["rejected", "selected"]'
    )


@pytest.mark.parametrize("width", [one for one, _ in WIDTHS])
def test_a_search_that_takes_what_fits(
    chromium: Browser, app: FastAPI, site: tuple[str, int], width: int
) -> None:
    add_searcher(app)
    with browsing(chromium, "de", width) as page:
        enter(page, app, site[0])
        page.goto(f"{site[0]}/sources/new")
        page.click("#with-search > summary")
        page.click("#search-more > summary")
        expect(page.locator("#wish")).to_be_hidden()
        page.check("#take-fitting")
        page.fill("#wish", "Artikel für die Schule")
        look(page, "suggest-10-search")

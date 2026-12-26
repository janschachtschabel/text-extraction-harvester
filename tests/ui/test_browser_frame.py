"""The frame of all pages: one width for the header, the content and the footer, a layout that fills
a wide window, lines that can be read, and titles of one line."""

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Final
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import select, update

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.exports.writers import ExportOptions
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.metadata.definition import Label
from harvester.records.models import Record, RecordText
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceDraft
from harvester.ui.chat_column import CHAT_COOKIE
from ui.chatting import SET_CARD, add_card, add_message, chats_of, set_chat
from ui.queue_data import fill
from ui.source_data import (
    SITE,
    add_discovery,
    add_records,
    add_run,
    add_update,
    add_website,
    article,
    compute,
    sources_of,
)
from ui.test_browser import AXE, browsing, chromium, clock, enter, look, served

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser

type Paths = dict[str, str]

GUTTER: Final = 32
WISH: Final = "Ich suche Unterrichtsmaterial zur Optik für die Klassen sieben bis zehn. " * 6
TEXT: Final = "Licht breitet sich geradlinig aus. Trifft es auf einen Spiegel, wird es gespiegelt. "
KINDS: Final = ("artikel", "aufgaben", "themen", "termine", "personen", "videos")


@pytest.fixture
def full(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str, Paths]]:
    """Something of everything, so that every page has what it is there for."""
    app.state.accounts.complete_setup("jan", "correct horse", None)
    for name in ("anna", "ben.schuster", "redaktion"):
        app.state.accounts.create_user(name, "user")
    fill(app, database, clock)
    pages = [
        FoundPage(
            f"{SITE}{KINDS[n % 6]}/klasse-{n % 13}/seite-{n}.html",
            "sitemap:posts.xml" if n % 3 else "link",
            f"Eine Seite mit einem etwas längeren Titel, wie es ihn oft gibt: {n}",
        )
        for n in range(240)
    ]
    source_id = add_website(app, database, pages, name="Lernportal Physik und Mathematik")
    sources = sources_of(app)
    for kind in KINDS[:3]:
        sources.decide_node(source_id, f"school.example/{kind}/", "", True)
    add_records(database, clock, source_id, [one.url for one in pages if "personen" not in one.url])
    for n in range(12):
        add_website(app, database, [article(n)], name=f"Quelle {n}: Material für die Schule")
    draft = SourceDraft("list", name="Leseliste Klasse 7: Brüche und Prozente", purpose="once")
    order_id = sources.create(draft, 1)
    wanted = [f"{SITE}aufgaben/klasse-7/{n}" for n in range(30)]
    sources.replace_list(order_id, [FoundPage(url, "file") for url in wanted], 1)
    add_records(database, clock, order_id, wanted)

    # A set and a list of its own, a model, a chat.
    metadata = app.state.metadata
    template = next(one for one in metadata.list_sets() if one.builtin_key == "wlo_base")
    set_id = metadata.copy(template.id, "Physik im Unterricht", 1)
    subjects = next(
        one for one in metadata.list_vocabularies() if one.vocabulary.key == "wlo:taxonid"
    )
    list_id = metadata.copy_vocabulary(subjects.id, Label(de="Meine Fächer", en="My subjects"))
    profiles = app.state.llm_profiles
    profile = profiles.create(ProfileData("OpenAI"), "sk-made-up")
    checked = CheckResult(mode="schema", seconds=1.2, tools="native")
    profiles.record_check(profile.id, checked, profiles.get(profile.id))
    with database.write() as session:
        values = {"llm_enabled": True, "llm_cap": Decimal(5), "metadata_set_id": set_id}
        session.execute(update(Source).where(Source.id == source_id).values(**values))
        session.execute(update(Record).values(warnings=[], language="de"))
        session.execute(update(RecordText).values(content=(TEXT * 12 + "\n\n") * 6))
        record_id = session.scalars(select(Record.id).order_by(Record.id)).first()
    compute(app)
    add_discovery(database, clock, source_id, found=240, added=240)
    for number in range(4):
        run_id = add_run(database, clock, source_id, title="Lernportal")
        counts = {"new": number, "changed": 2, "gone": 1, "unchanged": 230}
        add_update(database, clock, source_id, counts=counts, run_id=run_id, discovery_id=1)
    app.state.updates.set_schedule(source_id, "weekly", "06:00", 0, 1)
    app.state.feeds.create(source_id, "Suche im Portal", "json", ExportOptions(), 1)

    chat_id = chats_of(app).create(1, source_id)
    chats_of(app).send(chat_id, 1, WISH, "first")
    add_message(app, chat_id, "assistant", "Es gibt sechs Bereiche. " + "Noch ein Satz dazu. " * 20)
    add_card(app, chat_id, "set", SET_CARD)
    set_chat(app, chat_id, state="idle")
    for number in range(6):
        other = chats_of(app).create(1, None)
        chats_of(app).send(other, 1, f"Material für Klasse {number + 5}", f"other-{number}")
        set_chat(app, other, state="idle")

    source, entry = f"/sources/{source_id}", metadata.get_vocabulary(list_id).vocabulary.entries[0]
    paths = {
        "start": "/",
        "chats": "/chats",
        "chat": f"/chats/{chat_id}",
        "sources": "/sources",
        "source-new": "/sources/new",
        "source": source,
        "orders": "/orders",
        "order-new": "/orders/new",
        "order": f"/sources/{order_id}/results",
        "order-keep": f"/sources/{order_id}/keep",
        "source-start": f"{source}/start",
        "source-metadata": f"{source}/metadata",
        "source-rules": f"{source}/rules",
        "source-results": f"{source}/results",
        "source-recompute": f"{source}/recompute",
        "source-runs": f"{source}/runs",
        "source-statistics": f"{source}/statistics",
        "source-settings": f"{source}/settings",
        "source-feeds": f"{source}/feeds",
        "source-chat": f"{source}/chat",
        "record": f"{source}/results/{record_id}",
        "jobs": "/jobs",
        "job-pages": "/jobs?view=pages",
        "sets": "/metadata",
        "set": f"/metadata/sets/{set_id}",
        "set-new": "/metadata/new",
        "set-template": f"/metadata/sets/{template.id}",
        "field": f"/metadata/sets/{set_id}?at=-/cclom:title",
        "lists": "/metadata/lists",
        "list": f"/metadata/lists/{list_id}",
        "list-new": "/metadata/lists/new",
        "list-more": f"/metadata/lists/{list_id}/upload",
        "list-settings": f"/metadata/lists/{list_id}/settings",
        "entry": f"/metadata/lists/{list_id}/entry?{urlencode({'value': entry.value})}",
        "workers": "/workers",
        "worker-new": "/workers/new",
        "worker-edit": "/workers/1/edit",
        "llm": "/llm",
        "llm-new": "/llm/new",
        "llm-edit": f"/llm/{profile.id}/edit",
        "users": "/users",
        "account": "/account",
        "statistics": "/statistics",
        "check": f"/statistics/check?source={source_id}&shown=1",
        "error": "/nowhere",
    }
    with served(app) as origin:
        yield app, origin, paths


_EDGES: Final = """() => {
  const of = one => {
    const box = one.getBoundingClientRect(), style = getComputedStyle(one);
    return [box.left + parseFloat(style.paddingLeft), box.right - parseFloat(style.paddingRight)];
  };
  return [".workspace", ".masthead-inner", ".footer"].map(one => of(document.querySelector(one)));
}"""
# How much of the content's width is taken by what stands in it, from 0 to 1.
_FILLED: Final = """() => {
  const main = document.querySelector("main"), width = main.getBoundingClientRect().width;
  const cards = [...main.querySelectorAll(".card, .list-rows")]
    .map(one => one.getBoundingClientRect()).filter(one => one.width);
  if (!cards.length) return 0;
  const left = Math.min(...cards.map(one => one.left));
  return (Math.max(...cards.map(one => one.right)) - left) / width;
}"""
_LONG_LINES: Final = """() => [...document.querySelectorAll("main p, main .hint, main .aside-line")]
  .filter(one => one.checkVisibility() && getComputedStyle(one).display !== "flex")
  .filter(one => {
    const text = document.createRange();
    text.selectNodeContents(one);
    return text.getBoundingClientRect().width > 760;
  }).map(one => one.textContent.trim().slice(0, 60))"""
# A field that is much longer than what somebody writes in it.
_LONG_FIELDS: Final = """() => [...document.querySelectorAll("main input, main select")]
  .filter(one => one.getBoundingClientRect().width > 561).map(one => one.id || one.name)"""


def resize(page: Page, width: int, height: int) -> None:
    page.set_viewport_size({"width": width, "height": height})


@pytest.mark.parametrize("size", [(1920, 1080), (2200, 1100)])
def test_every_page_fills_the_same_frame(
    chromium: Browser, full: tuple[FastAPI, str, Paths], size: tuple[int, int]
) -> None:
    app, origin, paths = full
    width, height = size
    seen, wrong = set(), []
    with browsing(chromium, "de") as page:
        resize(page, width, height)
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)  # test_browser_column.py has them with it
            page.goto(origin + path)
            edges = page.evaluate(_EDGES)
            if name in ("chat", "source-chat", "chats"):  # the footer is below the page beside it
                edges[2][0] = edges[0][0]
            if edges[0] != edges[1] or edges[0] != edges[2]:
                wrong.append((name, "edges", edges))
            seen.add(tuple(edges[0]))
            if (filled := page.evaluate(_FILLED)) < 0.98:
                wrong.append((name, "empty", filled))
            for what, script in (("lines", _LONG_LINES), ("fields", _LONG_FIELDS)):
                if found := page.evaluate(script):
                    wrong.append((name, what, found))
            look(page, f"frame-{name}")
    assert wrong == []
    ((left, right),) = seen
    assert 0 < left <= GUTTER
    assert width - right <= GUTTER


@pytest.mark.parametrize("width", [1440, 390, 320])
@pytest.mark.parametrize("has_script", [True, False])
def test_the_menu_of_the_user(
    chromium: Browser, full: tuple[FastAPI, str, Paths], width: int, has_script: bool
) -> None:
    """The languages, the account and the way out are behind the name, also by keyboard."""
    app, origin, _ = full
    with browsing(chromium, "de", width, java_script_enabled=has_script) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources")
        expect(page.locator(".masthead [aria-current]:visible")).to_have_count(int(width > 720))
        expect(page.locator("#logout")).to_be_hidden()
        page.locator("#user-menu > summary").focus()
        page.keyboard.press("Enter")
        expect(page.locator("#logout")).to_be_in_viewport(ratio=1)
        if has_script:
            look(page, "header-menu")
            page.keyboard.press("Escape")
            expect(page.locator("#logout")).to_be_hidden()
            page.locator("#user-menu > summary").click()
        page.get_by_role("button", name="English").click()
        expect(page.locator("h1")).to_have_text("Sources")
        expect(page).to_have_url(f"{origin}/sources")
        page.locator("#user-menu > summary").click()
        page.get_by_role("link", name="My account").click()
        expect(page).to_have_url(f"{origin}/account")
        page.locator("#user-menu > summary").click()
        page.click("#logout")
        expect(page).to_have_url(f"{origin}/login")
        expect(page.get_by_role("button", name="Deutsch")).to_be_visible()


def test_a_very_wide_window_stops_growing(
    chromium: Browser, full: tuple[FastAPI, str, Paths]
) -> None:
    app, origin, _ = full
    with browsing(chromium, "de") as page:
        resize(page, 3400, 1200)
        enter(page, app, origin)
        page.goto(f"{origin}/sources")
        (left, right), *others = page.evaluate(_EDGES)
        assert all(one == [left, right] for one in others)
        assert 2480 < right - left <= 2560
        assert left == pytest.approx(3400 - right, abs=1)


@pytest.mark.parametrize(
    ("size", "language"),
    [((1440, 900), "de"), ((1024, 768), "de"), ((390, 844), "de"), ((1440, 900), "en")],
)
def test_every_page_at_other_sizes(
    chromium: Browser,
    full: tuple[FastAPI, str, Paths],
    size: tuple[int, int],
    language: Language,
) -> None:
    app, origin, paths = full
    app.state.accounts.set_language(1, language)
    with browsing(chromium, language, size[0]) as page:
        resize(page, *size)
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)  # test_browser_column.py has them with it
            page.goto(origin + path)
            if not (name in ("chat", "source-chat") and size[0] < 1200):  # there the chat is alone
                assert page.evaluate(_FILLED) > 0.98, name
            look(page, f"frame-{name}")


def test_a_title_of_a_user_takes_one_line(
    chromium: Browser, full: tuple[FastAPI, str, Paths], database: Database
) -> None:
    """All of it is in the title of the window, and the message in the conversation."""
    app, origin, paths = full
    chat_id = chats_of(app).create(1, None)
    first = ("Bitte suche alles über Vulkane.\n" + "Ich brauche es für den Unterricht. " * 12)[:400]
    chats_of(app).send(chat_id, 1, first, "long")
    set_chat(app, chat_id, state="idle")
    with database.write() as session:
        session.execute(update(Source).values(name="Lernportal " * 18))
        session.execute(update(Record).values(title="Licht und Schatten " * 40))
    for width in (1920, 390):
        with browsing(chromium, "de", width) as page:
            enter(page, app, origin)
            places = {paths["source"]: "h1", paths["record"]: "h1"}
            places[f"/chats/{chat_id}"] = "#chat-title"
            for path, title in places.items():
                page.goto(origin + path)
                heading = page.locator(title).bounding_box()
                assert heading
                assert heading["height"] <= 40, path
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path
                if "/chats/" not in path:
                    cut = "one => one.scrollWidth > one.clientWidth"
                    assert page.locator(title).evaluate(cut), path
            page.goto(f"{origin}/chats/{chat_id}")
            expect(page.locator("#chat-title")).to_have_text(re.compile("^Bitte suche .*…$"))
            expect(page.locator(".message-user p").first).to_have_text(first.strip())


def test_sign_in_stays_a_small_card(chromium: Browser, full: tuple[FastAPI, str, Paths]) -> None:
    _, origin, _ = full
    with browsing(chromium, "de", 1920) as page:
        page.goto(f"{origin}/login")
        box = page.locator("main").bounding_box()
        assert box
        assert box["width"] <= 480
        assert box["x"] == pytest.approx(1920 - box["x"] - box["width"], abs=1)


@pytest.mark.parametrize("width", [728, 950])
def test_the_pages_have_room_for_a_column_beside_them(
    chromium: Browser, full: tuple[FastAPI, str, Paths], width: int
) -> None:
    """Columns depend on the width of the content and not of the window: here the content is as
    wide as it is beside a chat in a window of 1,200 and of 1,440 px."""
    app, origin, paths = full
    wrong = []
    with browsing(chromium, "de") as page:
        resize(page, 1440, 900)
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)  # test_browser_column.py has them with it
            page.goto(origin + path)
            page.locator("main").evaluate(
                "(one, width) => { one.style.width = `${width}px`; }", width
            )
            box = page.locator("main").bounding_box()
            assert box
            assert box["width"] == width
            out = page.evaluate(
                """() => {
                  const most = document.querySelector("main").getBoundingClientRect().right + 1;
                  return [...document.querySelectorAll("main :is(.card, button, input, select, p)")]
                    .filter(one => !one.closest(".list-rows, .scroll-x, .visually-hidden"))
                    .filter(one => one.getBoundingClientRect().right > most)
                    .map(one => one.outerHTML.slice(0, 80));
                }"""
            )
            if out:
                wrong.append((name, out))
    assert wrong == []


# What a finger presses: at least 44 px high. The small ones in the rows of a tree and of the editor
# have 32 px, and a link in a text has the height of its line.
_SMALL_FOR_A_FINGER: Final = """() => [...document.querySelectorAll(
    "main :is(button, .button, select, input:not([type=checkbox], [type=radio], [type=hidden]))")]
  .filter(one => one.checkVisibility() && !one.closest(".visually-hidden"))
  .filter(one => one.getBoundingClientRect().height
    < (one.matches(".link, .tick, .arrow, .node-only") ? 24 : 44))
  .map(one => one.outerHTML.slice(0, 90))"""


# For a mouse 24 px, or as much space around it. It is not in ``look``, since a head that stays in
# sight covers a part of what is below it.
_SMALL_FOR_A_MOUSE: Final = """async () => {
  const result = await axe.run(document, {runOnly: {type: "rule", values: ["target-size"]}});
  return result.violations.flatMap(one => one.nodes.map(node => node.html.slice(0, 90)));
}"""


@pytest.mark.parametrize("width", [1440, 390])
def test_a_mouse_has_room(chromium: Browser, full: tuple[FastAPI, str, Paths], width: int) -> None:
    app, origin, paths = full
    small = {}
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)
            page.goto(origin + path)
            page.evaluate(AXE.read_text("utf-8"))
            if found := page.evaluate(_SMALL_FOR_A_MOUSE):
                small[name] = found
    assert small == {}


def test_a_finger_has_room(chromium: Browser, full: tuple[FastAPI, str, Paths]) -> None:
    app, origin, paths = full
    small = {}
    with browsing(chromium, "de", 390, has_touch=True, is_mobile=True) as page:
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)
            page.goto(origin + path)
            if found := page.evaluate(_SMALL_FOR_A_FINGER):
                small[name] = found
            look(page, f"touch-{name}")
        page.goto(origin + paths["source-new"])
        page.check("#goal-topic")
        size = page.locator("#topic").evaluate("one => parseFloat(getComputedStyle(one).fontSize)")
        assert size >= 16  # phones zoom into a field with smaller letters
    assert small == {}


@pytest.mark.parametrize("size", [(720, 450), (320, 568)])
def test_a_page_that_is_zoomed(
    chromium: Browser, full: tuple[FastAPI, str, Paths], size: tuple[int, int]
) -> None:
    """A window of 1440 x 900 at 200 %, and the narrowest one that has to work: nothing scrolls to
    the side (in ``look``)."""
    app, origin, paths = full
    with browsing(chromium, "de", size[0]) as page:
        resize(page, *size)
        enter(page, app, origin)
        for name, path in paths.items():
            page.context.clear_cookies(name=CHAT_COOKIE)
            page.goto(origin + path)
            look(page, f"zoom-{name}")


def test_letters_follow_the_setting_of_the_browser(
    chromium: Browser, full: tuple[FastAPI, str, Paths]
) -> None:
    """Whoever has chosen larger letters in the browser gets them, and nothing is cut off."""
    app, origin, paths = full
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(origin)
        letters = "getComputedStyle(document.body).fontSize"
        assert page.evaluate(letters) == "14px"
        for name in ("start", "sources", "source", "source-results", "jobs", "field", "record"):
            page.context.clear_cookies(name=CHAT_COOKIE)
            page.goto(origin + paths[name])
            page.evaluate("document.documentElement.style.fontSize = '24px'")
            assert page.evaluate(letters) == "21px"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name

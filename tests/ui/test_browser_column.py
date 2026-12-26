"""The chat as a column in a real browser: it stands beside every page and keeps its place, and what
stands beside it is what the conversation is about."""

import re
from collections.abc import Iterator
from typing import Any, Final

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Locator, Page, expect
from sqlalchemy import select, update

from conftest import Clock
from fakes.chat import Sent, say, use
from fakes.llm import FakeLlm
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.metadata.models import RecordMetadata
from harvester.queue.models import Task
from harvester.records.models import Record
from harvester.sources.models import Discovery
from harvester.sources.models import Page as PageRow
from harvester.ui.i18n import LANGUAGES
from ui.chatting import add_card, add_message, chats_of, chatting, set_chat
from ui.judging import connect
from ui.source_data import add_discovery, add_records, add_website, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, served
from ui.test_browser_chat import Held, old_chat, selection
from ui.test_browser_frame import full, resize
from ui.test_browser_selection_ai import school_pages
from ui.test_search import HITS, add_search, add_searcher

__all__ = ["chromium", "clock", "full"]
pytestmark = pytest.mark.browser

COLUMN: Final = "#chat-column .chat-body"
THERE: Final = "#chat-column .chat-body > .chat"
DRAFT: Final = "Und danach noch\ndie Termine"
_CUT: Final = """() => {
  const [chat, main] = ["#chat-column", "main"].map(one => document.querySelector(one));
  const out = [];
  for (const [part, name] of [[chat, "chat"], [main, "main"]]) {
    const {left, right} = part.getBoundingClientRect();
    for (const one of part.querySelectorAll(".card, button, input, select, textarea, p, h1, h2, a"))
      if (!one.closest(".list-rows, .scroll-x, .visually-hidden, .one-line, .tree-rows")
          && one.checkVisibility()) {
        const box = one.getBoundingClientRect();
        if (box.width && (box.right > right + 1 || box.left < left - 1))
          out.push(name + ": " + one.outerHTML.slice(0, 90));
      }
  }
  for (const one of main.querySelectorAll(".list-rows"))
    if (one.scrollWidth > one.clientWidth + 1) out.push("a list is " + one.scrollWidth);
  return out;
}"""


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def origin(app: FastAPI, llm: FakeLlm, clock: Clock) -> Iterator[str]:
    """With a model and a worker, and nothing else yet."""
    app.state.accounts.complete_setup("jan", "correct horse", None)
    connect(app, llm)
    add_searcher(app)
    with served(app) as address:
        yield address


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock, origin: str) -> tuple[str, int]:
    source_id = add_website(app, database, school_pages(), name="Schule am See")
    add_discovery(database, clock, source_id, stage={"complete": True})
    return origin, source_id


def in_column(page: Page, height: int = 1080) -> None:
    """The chat stands at the left, its field in sight, and is not higher than the window."""
    column, main = page.locator("#chat-column").bounding_box(), page.locator("main").bounding_box()
    assert column
    assert main
    if page.locator(".chat-wide").count():  # about no source yet: the chat has the room
        assert column["width"] > main["width"]
    else:
        assert 400 <= column["width"] <= 560
    assert column["x"] + column["width"] < main["x"]
    assert column["height"] <= height
    expect(page.locator(f"{COLUMN} #chat-text")).to_be_in_viewport(ratio=1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def above(page: Page, message: Locator) -> float:
    """How far below the top of the conversation it begins."""
    box, whole = message.bounding_box(), page.locator("#chat-scroll").bounding_box()
    assert box
    assert whole
    return box["y"] - whole["y"]


def is_same_page(page: Page) -> bool:
    """Whether the browser has not loaded a page since `mark`."""
    return bool(page.evaluate("window.isMarked === true"))


def mark(page: Page) -> None:
    page.evaluate("window.isMarked = true")


def pages_are_found(app: FastAPI, database: Database, source_id: int) -> None:
    with database.write() as session:
        sources_of(app).add_found(session, source_id, school_pages())
        session.execute(
            update(Discovery)
            .where(Discovery.source_id == source_id)
            .values(state="finished", finished_at=app.state.now(), found=156, added=156)
        )


def test_the_whole_way_without_leaving_the_chat(
    chromium: Browser, app: FastAPI, database: Database, llm: FakeLlm, clock: Clock, origin: str
) -> None:
    def the_set(sent: Sent) -> dict[str, Any]:
        number = sent.number("WLO Basis")
        return {"set": number, "extension": None, "with_ai": None, "cap": None}

    whole: dict[str, Any] = {
        "kind": "website",
        "address": "school.example",
        "extent": "whole",
        "terms": None,
    }
    whole |= {"purpose": "keep", "texts_only": False}
    held = Held(
        llm,
        say("Die ganze Website, einen Bereich oder ein Thema?"),
        use("suggest_source", whole | {"wish": "alle Artikel"}),
        say("Mit dieser Karte suche ich die Seiten."),
        use("suggest_selection", {"wish": "alle Artikel", "among": "all"}),
        say("Rechts siehst du die Auswahl."),
        use("list_sets"),
        use("suggest_metadata", the_set),
        say("Das passende Set."),
        use("suggest_reading", {"what": "new", "file": "csv"}),
        say("Damit wird gelesen."),
        say("Es läuft."),
    )
    held.free.set()
    app.state.exports.start()
    try:
        with chatting(app), browsing(chromium, "de", 1920) as page:
            resize(page, 1920, 1080)
            enter(page, app, origin)
            page.goto(f"{origin}/chats")
            in_column(page)
            expect(page.locator("main #examples")).to_be_visible()
            look(page, "column-1-new")
            field, last = page.locator("#chat-text"), page.locator(".message").last
            field.fill("Ich möchte school.example erschließen")
            field.press("Enter")
            expect(last).to_contain_text("einen Bereich oder ein Thema?")
            in_column(page)
            field.fill("Erst mal alles")
            field.press("Enter")
            expect(last).to_contain_text("suche ich die Seiten")
            look(page, "column-2-source")

            # The source takes the place at the right, and the chat stays where it is.
            mark(page)
            first = page.locator("#chat-column").bounding_box()
            page.locator(f"{COLUMN} .proposal-buttons button").first.click()
            expect(page).to_have_url(f"{origin}/sources/1")
            expect(page.locator("main h1")).to_have_text("school.example")
            assert is_same_page(page)
            now = page.locator("#chat-column").bounding_box()
            assert first
            assert now
            assert now["x"] == first["x"]
            in_column(page)
            expect(page.locator(f"{COLUMN} .job-line")).to_contain_text("Seiten suchen")
            look(page, "column-3-searching")

            # The tree of the proposal arrives beside its card.
            pages_are_found(app, database, 1)
            tree = page.locator("main .proposal-tree")
            expect(tree).to_be_visible(timeout=20_000)
            expect(last).to_contain_text("Rechts siehst du")
            assert is_same_page(page)
            card = page.locator(f"{COLUMN} .proposal-heading").last
            expect(page.locator(f"{COLUMN} .proposal-tree")).to_have_count(0)
            look(page, "column-4-tree")
            before = card.inner_text()
            leaf = tree.locator(".node:not(:has(.node))", has_text="ags")
            leaf.locator(".tick").click()
            expect(leaf.locator(".tick")).to_have_attribute("aria-checked", "true")
            expect(card).not_to_have_text(before)
            expect(page.locator("main .proposal-heading")).to_contain_text(card.inner_text())
            in_column(page)
            page.locator(f"{COLUMN} .proposal-end button").first.click()
            expect(page.locator("#count-selected")).not_to_have_text("0")
            expect(tree).to_have_count(0)
            expect(last).to_contain_text("Das passende Set.")
            look(page, "column-5-metadata")

            # Its link opens the page beside it, where the card changes what is there.
            page.locator(f"{COLUMN} .proposal-hand").last.click()
            expect(page).to_have_url(f"{origin}/sources/1/metadata")
            assert is_same_page(page)
            in_column(page)
            page.locator(f"{COLUMN} .proposal-buttons button").first.click()
            expect(last).to_contain_text("Damit wird gelesen.")
            expect(page.locator("#work-outdated")).to_be_hidden()

            # Another page: the chat is there at once, with what was typed.
            field.fill(DRAFT)
            page.locator(".navigation a[href='/sources']").click()
            expect(page).to_have_url(f"{origin}/sources")
            assert not is_same_page(page)
            expect(page.locator(THERE)).to_be_visible()
            expect(field).to_have_value(DRAFT)
            expect(last).to_be_in_viewport()
            in_column(page)
            field.fill("")
            mark(page)
            page.locator(f"{COLUMN} .proposal-buttons button").first.click()
            row = page.locator(f"{COLUMN} .job")
            expect(row).to_contain_text("Seiten lesen")
            expect(last).to_contain_text("Es läuft.")
            row.get_by_role("button", name="Anhalten").click()
            expect(row).to_contain_text("Angehalten")
            row.get_by_role("button", name="Weiter").click()
            expect(row.get_by_role("button", name="Anhalten")).to_be_visible()
            with database.write() as session:
                some = select(Task.id).order_by(Task.id).limit(3)
                done = {"state": "done", "finished_at": app.state.now()}
                session.execute(update(Task).where(Task.id.in_(some)).values(**done))
                urls = session.scalars(select(PageRow.url).order_by(PageRow.id).limit(3)).all()
            add_records(database, clock, 1, urls)
            with database.write() as session:  # a file waits for them
                session.execute(update(RecordMetadata).values(state="done"))
            look(page, "column-6-reading")
            row.get_by_role("button", name="Stoppen").click()
            page.click("#confirm-yes")
            expect(row).to_have_count(0)
            assert is_same_page(page)
            in_column(page)
            get = page.locator(f"{COLUMN} a[download]")
            expect(get).to_be_visible(timeout=20_000)
            with page.expect_download() as download:
                get.click()
            assert download.value.suggested_filename.endswith(".csv")
            assert is_same_page(page)
            in_column(page)
            look(page, "column-7-file")
    finally:
        app.state.exports.stop()
    held.script.done()


def test_the_place_and_the_draft_stay(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    origin, source_id = school
    chat_id = old_chat(app, source_id)
    for number in range(70):
        add_message(app, chat_id, "assistant", f"Antwort {number}. " + "Noch ein Satz. " * 9)
    other = old_chat(app)
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        page.fill("#chat-text", DRAFT)
        page.click("#chat-older-link")
        expect(page.locator(".message")).to_have_count(60)
        shown = page.locator(".message", has_text="Antwort 22.")
        shown.evaluate("one => one.scrollIntoView()")
        place = above(page, shown)
        for path in (f"/sources/{source_id}/settings", "/jobs", "/metadata"):
            page.locator(f"a[href='{path}']").first.click()
            expect(page).to_have_url(origin + path)
            expect(page.locator(THERE)).to_be_visible()
            expect(shown).to_be_in_viewport()
            assert abs(above(page, shown) - place) <= 2
            expect(page.locator("#chat-text")).to_have_value(DRAFT)
        # Each chat has a draft of its own.
        page.goto(f"{origin}/chats/{other}")
        expect(page.locator("#chat-text")).to_have_value("")
        page.goto(f"{origin}/chats/{chat_id}")
        expect(page.locator("#chat-text")).to_have_value(DRAFT)
        page.locator("#user-menu > summary").click()
        page.locator("#logout").click()
        expect(page).to_have_url(f"{origin}/login")
        page.wait_for_load_state()  # its script empties the storage
        assert page.evaluate("sessionStorage.length") == 0


# As in a browser that does not let a field grow by itself.
_OLD_BROWSER: Final = """() => {
  const real = CSS.supports.bind(CSS);
  CSS.supports = (...asked) => asked[0] !== "field-sizing" && real(...asked);
  addEventListener("DOMContentLoaded", () => {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync("#chat-text { field-sizing: fixed !important }");
    document.adoptedStyleSheets = [sheet];
  });
}"""


@pytest.mark.parametrize("is_old", [False, True])
@pytest.mark.parametrize(("width", "path"), [(1440, "/"), (1440, "/chats"), (390, "/chats")])
def test_the_field_grows_with_its_text(
    chromium: Browser, app: FastAPI, llm: FakeLlm, origin: str, width: int, path: str, is_old: bool
) -> None:
    """On the start page and in a new chat, too. Enter sends, Shift+Enter begins a new line."""
    held = Held(llm, say("Gern."), say("Auch gern."))
    held.free.set()
    with chatting(app), browsing(chromium, "de", width) as page:
        if is_old:
            page.add_init_script(f"({_OLD_BROWSER})()")
        enter(page, app, origin)
        field = page.locator("#chat-text")

        def height() -> float:
            expect(field).to_be_visible()
            box = field.bounding_box()
            assert box
            return box["height"]

        page.goto(origin + path)
        two = height()
        assert 54 <= two <= 66  # two lines
        field.press_sequentially("Eins")
        for line in ("zwei", "drei", "vier"):
            field.press("Shift+Enter")
            field.press_sequentially(line)
        expect(field).to_have_value("Eins\nzwei\ndrei\nvier")
        four = height()
        assert four == pytest.approx(two + 41, abs=3)
        look(page, f"field-{'start' if path == '/' else 'chat'}")
        page.reload()  # with the draft
        expect(field).to_have_value("Eins\nzwei\ndrei\nvier")
        assert height() == four
        field.fill("\n".join("viele Zeilen" for _ in range(30)))
        assert height() == pytest.approx(two + 81, abs=3)  # six lines, then it scrolls
        field.fill("Eins\nzwei")
        assert height() == two
        field.press("Enter")
        expect(page.locator(".message-user > p")).to_have_text("Eins\nzwei")
        expect(page.locator(".message").last).to_contain_text("Gern.")
        field.fill("a\nb\nc\nd")
        assert height() == four
        if width == 1440:  # the column is kept over a change of page, without a style attribute
            page.goto(f"{origin}/jobs")
            expect(page.locator(THERE)).to_be_visible()
            expect(field).to_have_value("a\nb\nc\nd")
            assert height() == four
        field.press("Enter")
        expect(field).to_have_value("")
        assert height() == two


def test_a_new_chat_begins_at_the_top(chromium: Browser, app: FastAPI, origin: str) -> None:
    with browsing(chromium, "de", 1920) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats")
        title, field = page.locator("#chat-title").bounding_box(), page.locator("#chat-text")
        column, box = page.locator(COLUMN).bounding_box(), field.bounding_box()
        assert title
        assert column
        assert box
        assert box["y"] - title["y"] < 200
        assert column["height"] < 350


def test_a_chat_begins_beside_a_form_that_was_refused(
    chromium: Browser, app: FastAPI, database: Database, origin: str
) -> None:
    """The address of the form cannot be opened: 405."""
    source_id = add_search(app, database, *HITS, allowed=("a.example",))
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        form = page.locator(f'form[action="/sources/{source_id}/terms"]')
        form.evaluate("one => { one.noValidate = true; one.terms.value = ' '; one.submit(); }")
        page.wait_for_url(f"**/sources/{source_id}/terms")
        page.click("#open-chat")
        page.fill("#chat-text", "Alle Artikel")
        page.press("#chat-text", "Enter")
        expect(page.locator(THERE)).to_be_visible()
        expect(page.locator("#tree, #pages-table").first).to_be_attached()
        page.reload()
        assert "405" not in page.content()


def test_open_and_close_keep_what_is_typed(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    origin, source_id = school
    path = f"{origin}/sources/{source_id}/settings"
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(path)
        name = page.locator("main input[name=name]")
        name.fill("Schule am Berg")
        expect(page.locator("#open-chat-page")).to_be_hidden()
        page.click("#open-chat")
        expect(page.locator("#chat-text")).to_be_focused()
        in_column(page)
        expect(page.locator("#open-chat")).to_be_hidden()
        # A card that changes the source tells whoever has something unsaved there.
        chat_id = old_chat(app, source_id)
        card = add_card(app, chat_id, "settings", {"pages_per_minute": 20}, source_id=source_id)
        page.click("#chat-close")
        expect(page.locator("#chat-column")).to_have_count(0)
        expect(page.locator("main")).to_be_focused()
        assert page.locator("main").evaluate("one => one.getBoundingClientRect().left") < 30
        page.click("#open-chat")
        page.click(f"#chat-proposal-{card}-confirm")
        expect(page.locator("#work-outdated")).to_be_visible()
        expect(name).to_have_value("Schule am Berg")
        assert page.url == path
        page.click("#work-outdated a")
        expect(name).to_have_value("Schule am See")
        expect(page.locator("main input[name=pages_per_minute]")).to_have_value("20")
        # Now nothing is unsaved, so the next card shows there at once.
        mark(page)
        card = add_card(app, chat_id, "settings", {"pages_per_minute": 30}, source_id=source_id)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.click(f"#chat-proposal-{card}-confirm")
        expect(page.locator("main input[name=pages_per_minute]")).to_have_value("30")
        assert is_same_page(page)
        page.reload()
        expect(page.locator(THERE)).to_be_visible()  # it is still open


def test_a_chat_is_deleted_beside_a_page(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    origin, source_id = school
    chat_id = old_chat(app, source_id)
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        page.goto(f"{origin}/jobs?state=failed")
        page.click("#chat-menu-summary")
        look(page, "column-menu")
        page.click("#chat-remove")
        page.click("#confirm-yes")
        expect(page).to_have_url(f"{origin}/jobs?state=failed")
        expect(page.locator("#chat-column")).to_have_count(0)
        assert chats_of(app).list(1).total == 0


@pytest.mark.parametrize("language", LANGUAGES)
def test_on_a_phone(
    chromium: Browser, app: FastAPI, school: tuple[str, int], language: Language
) -> None:
    origin, source_id = school
    chat_id = old_chat(app, source_id)
    card = add_card(app, chat_id, "selection", selection(8), source_id=source_id)
    with browsing(chromium, language, 390) as page:
        asked: list[str] = []
        page.on("request", lambda request: asked.append(request.url))
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        page.click("#open-chat-page")
        expect(page).to_have_url(re.compile(rf"/chats/{chat_id}\?from="))
        expect(page.locator("main .tabs")).to_be_hidden()
        # There is no page beside it, so the card has the tree.
        rows = page.locator(f"#chat-proposal-{card}-lines-rows")
        expect(rows).to_be_visible()
        look(page, "column-phone-chat")
        page.locator(f"#chat-line-{card}-2-tick").click()
        expect(page.locator(f"#chat-line-{card}-2-tick")).to_have_attribute("aria-checked", "false")
        expect(rows).to_be_visible()
        page.click("#chat-back")
        expect(page).to_have_url(f"{origin}/sources/{source_id}")
        ways = {"/": "#to-chat", "/jobs": "#to-chat"}
        ways[f"/sources/{source_id}/settings"] = "#open-chat-page"  # one button, not two
        for path, way in ways.items():
            page.goto(origin + path)
            expect(page.locator("#to-chat, #open-chat-page").locator("visible=true")).to_have_count(
                1
            )
            expect(page.locator(way)).to_be_visible()
            expect(page.locator(COLUMN)).to_be_hidden()
            look(page, f"column-phone-{path.rpartition('/')[2] or 'start'}")
        page.click("#open-chat-page")
        expect(page.locator("#chat-text")).to_be_visible()
        assert not [one for one in asked if one.endswith("/column")]


def test_without_a_script(chromium: Browser, app: FastAPI, school: tuple[str, int]) -> None:
    origin, source_id = school
    chat_id = old_chat(app, source_id)
    card = add_card(app, chat_id, "selection", selection(8), source_id=source_id)
    with browsing(chromium, "de", 1440, java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/settings")
        page.click("#open-chat")
        expect(page).to_have_url(f"{origin}/sources/{source_id}/settings")
        page.click("#to-chat-page")
        expect(page.locator(".message-user")).to_be_visible()
        expect(page.locator(f"main #proposal-{card}-lines-rows")).to_be_visible()
        page.click(f"#chat-proposal-{card}-decline")
        expect(page).to_have_url(re.compile(rf"/chats/{chat_id}"))
        page.click("#chat-close")
        expect(page).to_have_url(f"{origin}/sources/{source_id}")
        expect(page.locator("#chat-column")).to_have_count(0)


def test_the_keyboard_and_the_landmarks(
    chromium: Browser, app: FastAPI, school: tuple[str, int]
) -> None:
    origin, source_id = school
    chat_id = old_chat(app, source_id)
    with browsing(chromium, "de", 1440) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        page.goto(f"{origin}/jobs")
        expect(page.locator(THERE)).to_be_visible()
        expect(page.get_by_role("complementary", name="Chat")).to_be_visible()
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        expect(page.locator("main")).to_be_focused()
        set_chat(app, chat_id, state="working")
        page.reload()
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        expect(page.locator(".skip-link:focus")).to_have_attribute("href", "#chat-column")
        expect(page.locator("#chat-stop")).to_be_visible()
        add_message(app, chat_id, "assistant", "Fertig.")
        set_chat(app, chat_id, state="idle")
        expect(page.locator("#chat-status")).to_have_text("Antwort: Fertig.")


@pytest.mark.parametrize("size", [(1200, 800), (1440, 900), (1920, 1080)])
def test_every_page_beside_the_chat(
    chromium: Browser, full: tuple[FastAPI, str, dict[str, str]], size: tuple[int, int]
) -> None:
    app, origin, paths = full
    wrong = []
    with browsing(chromium, "de", size[0]) as page:
        resize(page, *size)
        enter(page, app, origin)
        page.goto(origin + paths["chat"])
        for name, path in paths.items():
            page.goto(origin + path)
            expect(page.locator(THERE)).to_be_visible()
            in_column(page, size[1])
            if found := page.evaluate(_CUT):
                wrong.append((name, found))
            look(page, f"beside-{name}")
    assert wrong == []


_LINES: Final = """() => [...document.querySelectorAll("#tree-rows summary")].map(one => {
  const mid = box => box.top + box.height / 2;
  const name = one.querySelector(".node-name").getClientRects()[0];
  const node = one.closest(".node"), top = one.getBoundingClientRect().top;
  const arrow = getComputedStyle(one, "::before"), style = getComputedStyle(one);
  const middle = top + parseFloat(style.paddingTop) + parseFloat(arrow.marginTop) + 4.5;
  const parts = [".tick", ".node-count"].map(which =>
    mid(node.querySelector(`:scope > div ${which}`).getBoundingClientRect()) - mid(name));
  return [style.alignItems, middle - mid(name), ...parts];
})"""


@pytest.mark.parametrize("width", [1200, 1440, 1920])
def test_a_narrow_tree_and_a_narrow_set(
    chromium: Browser, full: tuple[FastAPI, str, dict[str, str]], width: int
) -> None:
    app, origin, paths = full
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(origin + paths["chat"])
        page.goto(origin + paths["source"])
        expect(page.locator(THERE)).to_be_visible()
        rows = page.evaluate(_LINES)
        assert len(rows) > 5
        for align, *away in rows:  # the arrow, the tick and the number are in line with the name
            assert align != "center"
            assert max(map(abs, away)) <= 4, away
        page.goto(origin + paths["set"])
        page.locator("#new-- > summary").click()
        kinds = page.locator("#add---type")
        # Room for the longest kind: as wide as it would be by itself.
        there, wanted = kinds.evaluate("""one => {
          const copy = one.cloneNode(true);
          copy.style.cssText = "position: absolute; width: auto; max-width: none";
          one.parentElement.append(copy);
          const wanted = copy.offsetWidth;
          copy.remove();
          return [one.offsetWidth, wanted];
        }""")
        assert there >= wanted


def test_a_new_record_page_is_opened_beside_the_chat(
    chromium: Browser, full: tuple[FastAPI, str, dict[str, str]], database: Database
) -> None:
    """The way back leads through the pages as if each had been loaded."""
    app, origin, paths = full
    with browsing(chromium, "de", 1920) as page:
        enter(page, app, origin)
        page.goto(origin + paths["chat"])
        expect(page.locator("#chat-source")).to_be_visible()
        page.goto(f"{origin}/jobs")
        expect(page.locator(THERE)).to_be_visible()
        mark(page)
        page.click("#chat-source")
        expect(page).to_have_url(origin + paths["source"])
        expect(page.locator("main")).to_be_focused()
        expect(page.locator(".navigation [aria-current]")).to_have_text("Quellen")
        assert is_same_page(page)
        # What is there works as on a page that was loaded.
        page.locator("#tree-rows .tick").first.click()
        page.wait_for_load_state("networkidle")
        page.go_back()
        expect(page).to_have_url(f"{origin}/jobs")
        expect(page.locator("main h1")).to_have_text("Vorgänge")
        with database.read() as session:
            assert session.scalar(select(Record.id).limit(1))


def test_another_part_of_a_field_is_nothing_unsaved(
    chromium: Browser, full: tuple[FastAPI, str, dict[str, str]]
) -> None:
    """The page beside the chat follows it, and the part that is open stays open."""
    app, origin, paths = full
    with browsing(chromium, "de", 1920) as page:
        enter(page, app, origin)
        page.goto(origin + paths["chat"])
        page.goto(origin + paths["set"])
        expect(page.locator(THERE)).to_be_visible()
        page.locator("label[for=part-origins]").click()
        title = page.locator("#field-title").inner_text()
        page.evaluate("document.querySelector('#field-title').textContent = 'old'")
        page.evaluate("document.dispatchEvent(new Event('selection-changed'))")
        expect(page.locator("#field-title")).to_have_text(title)
        expect(page.locator("#part-origins")).to_be_checked()
        expect(page.locator("#work-outdated")).to_be_hidden()

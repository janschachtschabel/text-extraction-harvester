"""The chat in a real browser: that it can be written in while an answer comes, that no card is
replaced while somebody corrects it, and how it looks beside the pages and on a phone."""

import re
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import select, update

from conftest import Clock
from fakes.chat import Script, Step, say, use
from fakes.llm import FakeLlm, Reply
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.queue.models import Task
from harvester.sources.service import SourceMetadata
from harvester.ui.i18n import LANGUAGES, translate
from ui.chatting import (
    SET_CARD,
    SOURCE_CARD,
    WISH,
    add_card,
    add_message,
    calls,
    chats_of,
    chatting,
    set_chat,
)
from ui.judging import connect
from ui.source_data import add_discovery, add_website, decisions, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, served
from ui.test_browser_selection_ai import says, school_pages
from ui.test_search import add_searcher

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser

ARTICLES = {"wish": "alle Artikel", "among": "all"}


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def site(app: FastAPI, database: Database, llm: FakeLlm, clock: Clock) -> Iterator[tuple[str, int]]:
    """A school with 156 pages and a model; its origin, and the source."""
    app.state.accounts.complete_setup("jan", "correct horse", None)
    connect(app, llm)
    add_searcher(app)
    source_id = add_website(app, database, school_pages(), name="Schule am See")
    add_discovery(database, clock, source_id, stage={"complete": True})
    with served(app) as origin:
        yield origin, source_id


class Held:
    """Both models. The chat answers when the test lets it."""

    def __init__(self, llm: FakeLlm, *steps: Step) -> None:
        self.script, self.free = Script(*steps), threading.Event()
        llm.reply = self

    def __call__(self, body: dict[str, Any]) -> Reply:
        if "You are the assistant" not in body["messages"][0]["content"]:
            return says(body)
        assert self.free.wait(30)
        return self.script(body)


def old_chat(app: FastAPI, source_id: int | None = None) -> int:
    chat_id = chats_of(app).create(1, source_id)
    chats_of(app).send(chat_id, 1, "Welche Bereiche hat diese Website?", "first")
    add_message(app, chat_id, "assistant", calls=calls(("list_groups", {})))
    add_message(app, chat_id, "tool", "x", tool="list_groups")
    add_message(app, chat_id, "assistant", "Es gibt sechs Bereiche: Aktuelles, Projekte, Termine.")
    set_chat(app, chat_id, state="idle")
    return chat_id


def text_in(language: Language) -> Callable[..., str]:
    return lambda key, **params: translate(language, key, **params)


# To write


def test_somebody_writes_while_an_answer_comes(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int]
) -> None:
    origin, _ = site
    held = Held(llm, say("Zwei."), say("Drei."))
    chat_id = old_chat(app)
    with chatting(app), browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        field = page.locator("#chat-text")
        field.click()
        page.keyboard.type("Wie viele")
        page.keyboard.press("Shift+Enter")
        page.keyboard.type("Artikel?")
        expect(field).to_have_value("Wie viele\nArtikel?")
        page.keyboard.press("Enter")
        expect(field).to_have_value("")
        expect(field).to_be_focused()
        expect(page.locator(".message-user").last).to_have_text(re.compile("Wie viele\nArtikel"))
        expect(page.locator("#chat-stop")).to_be_visible()

        page.keyboard.type("Und noch etwas")
        page.keyboard.press("Enter")  # it still answers
        expect(page.locator("#chat-problem")).to_contain_text("noch eine Antwort unterwegs")
        expect(field).to_have_value("Und noch etwas")
        held.free.set()
        expect(page.locator(".message").last).to_have_text("Zwei.")
        expect(page.locator("#chat-status")).to_have_text("Antwort: Zwei.")
        expect(field).to_have_value("Und noch etwas")
        expect(field).to_be_focused()
        expect(page.locator("#chat-stop")).to_have_count(0)
        page.keyboard.press("Enter")
        expect(page.locator(".message").last).to_have_text("Drei.")
        expect(page.locator("#chat-problem")).to_be_hidden()
        expect(page.locator(".message")).to_have_count(6)
    held.script.done()


def test_two_tabs_show_the_same(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int]
) -> None:
    origin, _ = site
    held = Held(llm, say("Das Set ist angelegt."))
    held.free.set()
    chat_id = old_chat(app)
    card = add_card(app, chat_id, "set", SET_CARD)
    with chatting(app), browsing(chromium, "de") as one:
        enter(one, app, origin)
        two = one.context.new_page()
        for page in (one, two):
            page.goto(f"{origin}/chats/{chat_id}")
        one.bring_to_front()
        one.click(f"#chat-proposal-{card}-confirm")
        # The chat goes on by itself, and nothing is there twice.
        expect(one.locator(".message").last).to_have_text("Das Set ist angelegt.")
        two.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(two.locator(".message").last).to_have_text("Das Set ist angelegt.")
        for page in (one, two):
            expect(page.locator(f"#chat-proposal-{card}-result")).to_be_visible()
            ids = page.eval_on_selector_all(".message", "all => all.map(one => one.id)")
            assert len(ids) == len(set(ids)) == 4
        two.close()


def test_a_message_that_is_there_is_not_added_again(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int]
) -> None:
    """Two answers that were on their way at once."""
    origin, _ = site
    chat_id = old_chat(app)
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        add_message(app, chat_id, "assistant", "Neu.")
        page.evaluate(
            """() => {
              const now = document.getElementById("chat-now");
              const url = now.getAttribute("hx-get") + "?after="
                + document.getElementById("chat-after").value;
              for (const _ of [1, 2, 3]) htmx.ajax("GET", url, {target: "#chat-now"});
            }"""
        )
        expect(page.locator(".message").last).to_have_text("Neu.")
        page.wait_for_load_state("networkidle")
        expect(page.locator(".message")).to_have_count(3)


# Beside the pages


@pytest.mark.parametrize("language", LANGUAGES)
def test_from_a_sentence_to_the_ticks_beside_the_chat(
    chromium: Browser,
    app: FastAPI,
    database: Database,
    llm: FakeLlm,
    site: tuple[str, int],
    language: Language,
) -> None:
    origin, source_id = site
    text = text_in(language)
    held = Held(
        llm,
        use("suggest_selection", ARTICLES),
        say("Der Vorschlag ist da. Bitte sieh dir die unsicheren Bereiche an."),
        say("Als Nächstes kommen die Metadaten."),
    )
    held.free.set()
    with browsing(chromium, language) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        page.click("#suggestion-summary")
        page.click(".to-chat a")
        expect(page.locator("#chat-text")).to_be_visible()
        look(page, "chat-source-1-new")
        page.click(f"text={text('chat_first.articles')}")
        expect(page).to_have_url(re.compile(r"/chats/1#chat-end"))
        look(page, "chat-source-2-works")
        with chatting(app):
            expect(page.locator("main .proposal-tree")).to_be_visible(timeout=20_000)
            expect(page.locator(".message").last).to_contain_text("Der Vorschlag ist da")
            # A correction stays, whatever comes in the meantime.
            leaf = page.locator(".proposal-tree .node:not(:has(.node))", has_text="ags")
            club = leaf.locator(".tick")
            club.click()
            expect(club).to_have_attribute("aria-checked", "true")
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_load_state("networkidle")
            expect(club).to_have_attribute("aria-checked", "true")
            look(page, "chat-source-3-card")
            selected = page.locator("#count-selected")
            expect(selected).to_have_text("0")
            tree = page.locator("#tree-rows [aria-checked=true]")
            expect(tree).to_have_count(0)
            url = page.url
            page.locator(".message-card .proposal-end button").first.click()
            # The tree and the numbers beside it change without loading the page.
            expect(selected).not_to_have_text("0")
            expect(tree.first).to_be_visible()
            expect(page.locator(".message").last).to_contain_text("Metadaten")
            assert page.url == url
            look(page, "chat-source-4-done")
            # A tick in the tree leaves the chat where it is.
            page.locator("#tree-rows .tick").nth(1).click()
            page.wait_for_load_state("networkidle")
            assert page.url == url
    held.script.done()
    assert "selected" in decisions(database, source_id).values()


def test_an_open_card_is_corrected_while_the_next_answer_comes(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int]
) -> None:
    origin, source_id = site
    held = Held(llm, say("Das dauert nicht lange."))
    chat_id = old_chat(app, source_id)
    card = add_card(app, chat_id, "selection", selection(3), source_id=source_id)
    with chatting(app), browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/chat")
        page.fill("#chat-text", "Wie lange dauert das?")
        page.locator("#chat-text").press("Enter")
        expect(page.locator("#chat-stop")).to_be_visible()
        page.check(f"#proposal-{card}-fit")  # which nothing stores before the click
        expect(page.locator(f"#chat-proposal-{card}-fit")).to_be_checked()
        tick = page.locator(f"#line-{card}-2-tick")
        tick.click()
        expect(tick).to_have_attribute("aria-checked", "false")
        held.free.set()
        expect(page.locator(".message").last).to_have_text("Das dauert nicht lange.")
        expect(tick).to_have_attribute("aria-checked", "false")
        expect(page.locator(f"#proposal-{card}-fit")).to_be_checked()


def is_above_the_field(page: Page) -> bool:
    """The last message, which the field could hide on a narrow screen.

    Both places are asked for at once: a page that comes beside the chat moves them.
    """
    above: bool = page.evaluate(
        """() => {
          const message = [...document.querySelectorAll(".message")].at(-1);
          const field = document.getElementById("chat-end");
          return message.getBoundingClientRect().bottom <= field.getBoundingClientRect().top + 1;
        }"""
    )
    return above


@pytest.mark.parametrize("width", [1440, 390])
def test_what_comes_of_a_card_further_up_is_in_sight(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int], width: int
) -> None:
    origin, _ = site
    held = Held(llm, say("Das Set ist angelegt."))
    held.free.set()
    chat_id = old_chat(app)
    add_card(app, chat_id, "set", SET_CARD)
    for number in range(12):
        add_message(app, chat_id, "assistant", f"Hinweis {number}. " + "Noch ein Satz. " * 6)
    with chatting(app), browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        page.locator(".proposal-buttons button").first.click()
        expect(page.locator(".message").last).to_have_text("Das Set ist angelegt.")
        expect(page.locator(".message").last).to_be_in_viewport()
        assert is_above_the_field(page)


@pytest.mark.parametrize("width", [1010, 390])
def test_where_a_chat_begins(
    chromium: Browser, app: FastAPI, site: tuple[str, int], width: int
) -> None:
    """At its end; only a card that waits and does not fit there is read from its beginning."""
    origin, source_id = site
    chat_id = old_chat(app)
    card = add_card(app, chat_id, "selection", selection(9), source_id=source_id)
    add_message(app, chat_id, "assistant", "Hier ist der Vorschlag.")
    with browsing(chromium, "de", width) as page:
        if width < 720:
            page.set_viewport_size({"width": width, "height": 640})  # where it does not fit
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        expect(page.locator(f"#chat-proposal-{card}-title")).to_be_in_viewport()
        expect(page.locator(".message").last).not_to_be_in_viewport()
        add_message(app, chat_id, "user", "Und die Termine?")
        add_message(app, chat_id, "assistant", "Die sind dabei.")
        page.goto(f"{origin}/chats/{chat_id}")
        expect(page.locator(".message").last).to_be_in_viewport()
        assert is_above_the_field(page)
        expect(page.locator(f"#chat-proposal-{card}-title")).not_to_be_in_viewport()


# How it looks


def selection(lines: int) -> dict[str, Any]:
    return {
        "wish": WISH,
        "lines": [
            {
                **{"number": n, "node": f"school.example/bereich-{n}/", "pages": 12},
                **{"verdict": "take", "choice": "take", "reason": "Berichte aus der Schule"},
                "samples": ["Unser Tag der offenen Tür", "Wir bauen ein Insektenhotel"],
            }
            for n in range(1, lines + 1)
        ],
    }


@pytest.mark.parametrize("width", [1440, 1010, 390])
@pytest.mark.parametrize("language", LANGUAGES)
def test_a_long_chat(
    chromium: Browser,
    app: FastAPI,
    site: tuple[str, int],
    language: Language,
    width: int,
) -> None:
    """A thousand messages, and a card with 60 lines, which is read from its beginning."""
    origin, source_id = site
    text = text_in(language)
    chat_id = old_chat(app, source_id)
    for number in range(500):
        add_message(app, chat_id, "user", f"Frage {number}")
        add_message(app, chat_id, "assistant", f"Antwort {number}. " + "Noch ein Satz. " * 6)
    add_card(app, chat_id, "selection", selection(60), source_id=source_id)
    add_message(app, chat_id, "assistant", "Hier ist der Vorschlag.")
    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        settings = f"/sources/{source_id}/settings"
        for path, name in ((settings, "beside"), (f"/chats/{chat_id}", "chat")):
            page.goto(f"{origin}/chats/{chat_id}")
            if name == "beside" and width >= 1200:  # else the chat is a page of its own
                page.goto(origin + path)
            expect(page.locator(".message")).to_have_count(30)
            expect(page.locator(".message-card .proposal-heading")).to_be_in_viewport()
            expect(page.locator("#chat-text")).to_be_in_viewport()
            look(page, f"chat-long-{name}")
            first = page.locator(".message").first.get_attribute("id")
            page.locator("#chat-older-link").click()
            expect(page.locator(".message")).to_have_count(60)
            expect(page.locator(f"#{first}")).to_be_in_viewport()  # the reader's place stays
            expect(page.locator("#chat-older-link")).to_have_text(text("chat.older"))


@pytest.mark.parametrize(
    ("width", "language"), [(1920, "de"), (1920, "en"), (1440, "de"), (390, "de")]
)
def test_a_card_switches_how_much_of_the_website(
    chromium: Browser, app: FastAPI, site: tuple[str, int], language: Language, width: int
) -> None:
    text = text_in(language)
    with browsing(chromium, language, width) as page:
        enter(page, app, site[0])
        chat_id = chats_of(app).create(1, None)
        chats_of(app).send(chat_id, 1, "Ich will www.neu.example erschließen", "first")
        add_message(app, chat_id, "assistant", "Die ganze Website, ein Bereich oder ein Thema?")
        add_message(app, chat_id, "user", "Erst mal alles")
        payload = {"kind": "website", "start_url": "https://www.neu.example/"}
        card = add_card(app, chat_id, "source", payload)
        add_message(app, chat_id, "assistant", "Mit dieser Karte wird die Website zur Quelle.")
        set_chat(app, chat_id, state="idle")
        page.goto(f"{site[0]}/chats/{chat_id}")
        look(page, "extent-whole")
        page.click(f"#chat-proposal-{card}-topic-summary")
        look(page, "extent-asks")
        page.fill(f"#chat-proposal-{card}-topic-field", "Vulkane, Erdbeben")
        page.keyboard.press("Enter")
        chosen = page.locator(f"#chat-proposal-{card}-topic")
        expect(chosen).to_have_attribute("aria-pressed", "true")
        expect(page.locator(f"#chat-proposal-{card}")).to_contain_text(text("change.words"))
        look(page, "extent-topic")
        page.click(f"#chat-proposal-{card}-area-summary")
        page.fill(f"#chat-proposal-{card}-area-field", "www.neu.example/geografie")
        page.click(f"#chat-proposal-{card}-area-submit")
        expect(page.locator(f"#chat-proposal-{card}-area")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator(f"#chat-proposal-{card}")).to_contain_text("www.neu.example/geografie/")
        look(page, "extent-area")
        page.click(f"#chat-proposal-{card}-confirm")
        expect(page.locator(f"#chat-proposal-{card}-result")).to_be_visible()
    assert app.state.sources.get(site[1] + 1).scope == "path"


@pytest.mark.parametrize(
    ("language", "width"), [("de", 1920), ("de", 1440), ("de", 390), ("en", 1920)]
)
def test_nobody_has_to_leave_the_chat(
    chromium: Browser,
    app: FastAPI,
    site: tuple[str, int],
    language: Language,
    width: int,
) -> None:
    """What runs is stopped, a set is changed and a file is loaded down on the same page."""
    # The next card is confirmed while the page beside the chat is still being brought up to date.
    overtaken = "htmx:(afterRequest|sendAbort)"
    origin, source_id = site
    state, text = app.state, text_in(language)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = old_chat(app, source_id)
    run_id = sources_of(app).start_run(source_id, 1, only_unread=False)
    with state.database.write() as session:
        some = select(Task.id).where(Task.run_id == run_id).limit(60)
        session.execute(update(Task).where(Task.id.in_(some)).values(state="done"))
    template = next(one for one in state.metadata.list_sets() if one.name == "WLO Basis")
    own = state.metadata.copy(template.id, "Unterrichtsmaterial", 1)
    sources_of(app).change_metadata(source_id, SourceMetadata(own), 1)
    first, second, third = state.metadata.get_set(own).definition.fields[:3]
    renamed = {"label": {"de": "Kurztext", "en": "Short text"}, "required": True}
    changes: list[dict[str, Any]] = [
        {
            "key": "klassenstufe",
            "field": {
                **{"key": "klassenstufe", "label": {"de": "Klassenstufe", "en": "Grade"}},
                **{"type": "integer", "multiple": True},
            },
        },
        {"key": second.key, "field": second.model_dump() | renamed},
        {"key": third.key},
    ]
    stop = add_card(
        *(app, chat_id, "stop"),
        {"jobs": [{"kind": "reading", "id": run_id, "name": "Schule am See"}]},
    )
    change = add_card(app, chat_id, "set_change", {"set_id": own, "changes": changes})
    copied = {"set_id": template.id, "name": "Mein Set", "changes": changes[:1]}
    copy = add_card(app, chat_id, "set_change", copied)
    file = add_card(app, chat_id, "file", {"format": "csv"}, source_id=source_id)
    state.exports.start()
    try:
        with browsing(chromium, language, width, expected=overtaken) as page:
            enter(page, app, origin)
            page.goto(f"{origin}/chats/{chat_id}")
            line = page.locator(f"#chat-reading-{run_id}")
            expect(line).to_contain_text(text("chat_job.done", done="60", total="168"))
            line.scroll_into_view_if_needed()
            look(page, "chat-does-1")
            page.locator(f"#chat-proposal-{stop}").scroll_into_view_if_needed()
            look(page, "chat-does-2")
            page.click(f"#chat-reading-{run_id}-stop")
            page.click("#confirm-yes")
            expect(line).to_have_count(0)
            # What the card would have stopped has ended in its row, so it closes by itself.
            over = page.locator(f"#chat-proposal-{stop}")
            expect(over).to_contain_text(text("proposal_problem.job_over"))
            expect(over.locator("button")).to_have_count(0)
            for card in (change, copy):
                page.click(f"#chat-proposal-{card}-confirm")
                expect(page.locator(f"#chat-proposal-{card} .pill-good")).to_be_visible()
            page.click(f"#chat-proposal-{file}-confirm")
            expect(page.locator(f"#chat-proposal-{file}-get")).to_be_visible(timeout=20_000)
            with page.expect_download() as download:
                page.click(f"#chat-proposal-{file}-get")
            assert download.value.suggested_filename.endswith(".csv")
            assert page.url == f"{origin}/chats/{chat_id}"
            page.locator(f"#chat-proposal-{file}").scroll_into_view_if_needed()
            look(page, "chat-does-3")
    finally:
        state.exports.stop()
    names = [one.key for one in state.metadata.get_set(own).definition.fields]
    assert (names[:2], "klassenstufe" in names) == ([first.key, second.key], True)
    assert third.key not in names


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("language", LANGUAGES)
def test_every_page_of_the_chat(
    chromium: Browser,
    app: FastAPI,
    site: tuple[str, int],
    language: Language,
    width: int,
) -> None:
    origin, source_id = site
    sources_of(app).decide_node(source_id, "school.example/aktuelles/", "", True)
    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(origin)
        look(page, "chat-start")
        page.goto(f"{origin}/chats")
        look(page, "chat-first")
        page.click("[data-fill]")
        expect(page.locator("#chat-text")).to_be_focused()
        assert page.input_value("#chat-text").endswith(" ")

        chat_id = old_chat(app)
        add_card(app, chat_id, "source", SOURCE_CARD, foreign_address=True)
        add_message(app, chat_id, "assistant", "Klicke auf den Knopf, dann suche ich die Seiten.")
        page.goto(f"{origin}/chats/{chat_id}")
        look(page, "chat-card-source")
        page.click(".chat-steps summary")
        add_card(app, chat_id, "set", SET_CARD)
        page.goto(f"{origin}/chats/{chat_id}")
        look(page, "chat-card-set")
        page.locator(".proposal-buttons button").last.scroll_into_view_if_needed()
        page.locator(".message-card").last.locator(".proposal-buttons button").first.click()
        expect(
            page.locator(".message-card a", has_text="Editor").or_(
                page.locator(".message-card a", has_text="editor")
            )
        ).to_be_visible()
        look(page, "chat-card-set-done")

        beside = old_chat(app, source_id)
        metadata = {"set_id": 2, "extension": None, "llm": True, "cap": "2.5"}
        add_card(app, beside, "metadata", metadata, source_id=source_id)
        reading = {"what": "new", "pages": 60, "minutes": 1, "cost": "0.02"}
        add_card(app, beside, "reading", reading, source_id=source_id)
        schedule = {"every": "weekly", "at": "03:00", "day": 0}
        add_card(app, beside, "settings", {"schedule": schedule}, source_id=source_id)
        add_message(app, beside, "event", code="ask_error", reason="cap")
        page.goto(f"{origin}/sources/{source_id}/chat")
        look(page, "chat-cards-beside")
        page.goto(f"{origin}/chats")
        look(page, "chat-list")


def test_without_a_script(
    chromium: Browser, app: FastAPI, llm: FakeLlm, site: tuple[str, int]
) -> None:
    origin, source_id = site
    held = Held(llm, use("suggest_selection", ARTICLES), say("Der Vorschlag ist da."), say("Gut."))
    held.free.set()

    def wait_for_the_answer(page: Page) -> None:
        for _ in range(200):
            if not page.locator("#chat-look").count():
                return
            with page.expect_navigation():
                page.click("#chat-look")
            page.wait_for_timeout(100)
        raise AssertionError("no answer")

    with chatting(app), browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/chat")
        page.fill("#chat-text", "Alle Artikel")
        with page.expect_navigation():
            page.click("#chat-send")
        expect(page.locator(".message-user")).to_have_text(re.compile("Alle Artikel"))
        wait_for_the_answer(page)
        expect(page.locator(".message").last).to_contain_text("Der Vorschlag ist da.")
        with page.expect_navigation():
            page.locator(".proposal-end button").first.click()
        wait_for_the_answer(page)
        expect(page.locator(".message").last).to_have_text("Gut.")
        expect(page.locator("#count-selected")).not_to_have_text("0")
    held.script.done()


def test_model_text_opens_nothing(chromium: Browser, app: FastAPI, site: tuple[str, int]) -> None:
    """``browsing`` fails with any report of the CSP."""
    origin, _ = site
    chat_id = old_chat(app)
    evil = '![x](https://evil.example/a.png) <img src="https://evil.example/b.png" onerror="a()">'
    add_message(app, chat_id, "assistant", evil)
    asked: list[str] = []
    with browsing(chromium, "de") as page:
        page.on("request", lambda request: asked.append(request.url))
        enter(page, app, origin)
        page.goto(f"{origin}/chats/{chat_id}")
        expect(page.locator(".message").last).to_have_text(evil)
        assert page.locator(".chat img, .message a").count() == 0
    assert not [one for one in asked if "evil" in one]

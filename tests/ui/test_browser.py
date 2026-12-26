"""The pages in a real Chromium, served by the real process: the way from the first visit to a
second user, the layout, accessibility, and what depends on the browser.

``HARVESTER_CHROMIUM`` names another Chromium than the one Playwright installs.
``HARVESTER_SCREENSHOTS`` names a folder for a picture of every page.
"""

import asyncio
import contextlib
import dataclasses
import hashlib
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytest
import uvicorn
from fastapi import FastAPI
from playwright.sync_api import Browser, Locator, Page, expect, sync_playwright
from sqlalchemy import select, update

from conftest import Clock
from fakes import answers
from fakes.llm import FakeLlm
from fakes.site import FakePage, FakeSite
from fakes.worker import FakeWorker, done, failed
from full_disk import DiskOfDatabase, set_free
from harvester.accounts.service import Language
from harvester.app import create_public_app
from harvester.db import Database, create_db_engine, utcnow
from harvester.llm.models import LlmJob
from harvester.llm.profiles import ProfileData
from harvester.llm.runner import LlmRunner
from harvester.metadata.definition import SetDefinition
from harvester.metadata.models import RecordMetadata
from harvester.previews.models import Preview
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.models import Run, Task
from harvester.queue.store import QueueStore
from harvester.records.models import Record, RecordText
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.hits import Hits
from harvester.sources.models import Page as PageRow
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceMetadata
from harvester.ui.i18n import LANGUAGES, translate
from harvester.updates.models import Change, Update
from harvester.workers.client import SearchHit
from processes import environment, running, wait_for
from queue_tools import OPTIONS, Harness, tasks_of, urls
from speed import WAIT
from ui.queue_data import fill, set_task
from ui.source_data import (
    SITE,
    StubDispatcher,
    add_discovery,
    add_list,
    add_records,
    add_run,
    add_update,
    add_website,
    article,
    compute,
    page_ids,
    sources_of,
)
from ui.test_previews import add_pictures
from ui.test_search import add_search, add_searcher

pytestmark = pytest.mark.browser

PASSWORD = "correct horse"  # noqa: S105
NEW = "another horse"
BERLIN: Final = ZoneInfo("Europe/Berlin")
AXE: Final = Path(__file__).parent / "vendor" / "axe-core-4.14.0.min.js"
AXE_SHA256: Final = "20c09fe157a8a34a30e241aaa1fcdade657734f08ab379ecfbeb7d45cc46e878"
# Playwright leaves an empty style at each field, which the chat would keep for the next page.
_AS_BEFORE: Final = """() => {
  document.querySelectorAll('[style=""]').forEach(one => one.removeAttribute("style"));
}"""
_AT_REST: Final = """() => document.getAnimations()
  .filter(one => one instanceof CSSTransition).forEach(one => one.finish())"""
_RUN_AXE: Final = """async () => {
  const tags = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"];
  const result = await axe.run(document, {runOnly: {type: "tag", values: tags}});
  return result.violations.map(one => `${one.id}: ${one.nodes.map(n => n.target).join(", ")}`);
}"""


@pytest.fixture
def clock() -> Clock:
    """It begins now, as the browser has no other clock, and the setup is open for an hour only."""
    clock = Clock()
    clock.time = utcnow()
    return clock


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    expect.set_options(timeout=WAIT * 1000)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("HARVESTER_CHROMIUM") or None,
            # A name that is not localhost: over HTTP browsers treat it like any address.
            args=["--host-resolver-rules=MAP harvester.test 127.0.0.1"],
        )
        yield browser
        browser.close()


@pytest.fixture
def port(tmp_path: Path) -> Iterator[str]:
    """The public port of a new service."""
    env = environment(DATA_DIR=str(tmp_path / "data"))
    with (tmp_path / "log").open("w") as log, running(env, log):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        yield env["PUBLIC_PORT"]


@contextlib.contextmanager
def browsing(
    chromium: Browser,
    language: Language,
    width: int = 1440,
    *,
    expected: str = "status of 4",
    **options: Any,
) -> Iterator[Page]:
    """A page in a new browser profile; an error in its console fails the test unless it
    has ``expected`` in it: a refused form is an answer with a status like 422."""
    context = chromium.new_context(
        locale={"de": "de-DE", "en": "en-GB"}[language],
        viewport={"width": width, "height": 844 if width < 720 else 900},
        **options,
    )
    context.set_default_timeout(WAIT * 1000)
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on(
        "console",
        lambda message: (
            problems.append(message.text) if message.type in ("error", "warning") else None
        ),
    )
    yield page
    context.close()
    assert [text for text in problems if not re.search(expected, text)] == []


def look(page: Page, name: str) -> None:
    """Check the page as it is: nothing sticks out, and axe finds nothing. Keep a picture."""
    size = page.viewport_size
    assert size
    language = page.locator("html").get_attribute("lang")
    label = f"{language}-{size['width']}-{name}"
    if folder := os.environ.get("HARVESTER_SCREENSHOTS"):
        page.screenshot(path=Path(folder) / f"{label}.png", full_page=True)
        page.evaluate(_AS_BEFORE)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
    page.evaluate(_AT_REST)  # a button on its way to its colour has none that can be measured
    page.evaluate(AXE.read_text("utf-8"))
    assert page.evaluate(_RUN_AXE) == [], label


def set_up(page: Page, origin: str) -> None:
    page.goto(origin)
    page.fill("#name", "jan")
    page.fill("#password", PASSWORD)
    page.fill("#password_repeat", PASSWORD)
    page.locator("main button").click()
    expect(page.locator("h1")).to_have_text("Start")


def log_in(page: Page, name: str, password: str) -> None:
    page.fill("#name", name)
    page.fill("#password", password)
    page.locator("main button").click()


def open_menu(page: Page) -> None:
    """On a phone the menu is folded."""
    menu = page.locator(".menu > summary")
    if menu.is_visible():
        menu.click()


def open_actions(row: Locator) -> None:
    """What can be done with a user is folded."""
    row.locator("summary").click()


def add_user(page: Page, name: str) -> None:
    """From the page with the users, as soon as there are several of them."""
    if page.locator("#new-user:not([open])").count():
        page.locator("#new-user > summary").click()
    page.fill("#name", name)
    page.locator(".new-user button").click()


def test_axe_is_the_published_file_and_finds_a_mistake(chromium: Browser) -> None:
    assert hashlib.sha256(AXE.read_bytes()).hexdigest() == AXE_SHA256
    with browsing(chromium, "en") as page:
        page.set_content("<html lang=en><title>x</title><main><h1>x</h1><input></main></html>")
        with pytest.raises(AssertionError, match="label"):
            look(page, "mistake")


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("language", LANGUAGES)
def test_from_the_first_visit_to_a_second_user(
    chromium: Browser, port: str, language: Language, width: int
) -> None:
    origin = f"http://127.0.0.1:{port}"

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with browsing(chromium, language, width) as page:
        page.goto(origin)
        expect(page).to_have_url(f"{origin}/setup")
        expect(page.locator("h1")).to_have_text(text("setup.title"))
        look(page, "setup")
        set_up(page, origin)
        look(page, "start")

        page.goto(f"{origin}/users")
        add_user(page, "anna")
        expect(page.locator("h1")).to_have_text(text("handover.created_title", name="anna"))
        page.click(f"text={text('handover.copy')}")
        expect(page.locator("[data-copy]")).to_have_text(text("handover.copied"))
        look(page, "start-password")
        start = page.locator("#start-password").inner_text()
        page.click(f"text={text('handover.back')}")
        look(page, "users")
        page.goto(f"{origin}/account")
        look(page, "account")
        open_menu(page)
        page.click(f"text={text('nav.logout')}")

        expect(page).to_have_url(f"{origin}/login")
        look(page, "login")
        page.fill("#name", "anna")
        page.focus("#password")
        page.keyboard.press("ControlOrMeta+v")
        expect(page.locator("#password")).to_have_value(start)
        page.keyboard.press("Enter")

        expect(page.locator("h1")).to_have_text(text("account.must_change_title"))
        look(page, "own-password")
        page.fill("#current_password", start)
        page.fill("#new_password", NEW)
        page.fill("#password_repeat", NEW)
        page.click(f"main button:has-text('{text('account.password_submit')}')")
        expect(page).to_have_url(f"{origin}/")
        expect(page.locator("h1")).to_have_text("Start")
        expect(page.locator("a[href='/users']")).to_have_count(0)
        look(page, "start-user")


@pytest.mark.parametrize("width", [1440, 768, 390, 320])
def test_mistakes_and_error_pages(chromium: Browser, port: str, width: int) -> None:
    origin = f"http://127.0.0.1:{port}"
    long_name = "w" * 64
    with browsing(chromium, "de", width) as page:
        page.goto(origin)
        page.fill("#name", "zwei Namen")
        page.fill("#password", PASSWORD)
        page.fill("#password_repeat", PASSWORD)
        page.locator("main button").click()
        expect(page.locator("#name")).to_be_focused()
        look(page, "setup-mistake")
        page.fill("#name", "jan")
        page.fill("#password", PASSWORD)
        page.fill("#password_repeat", NEW)
        page.locator("main button").click()
        expect(page.locator("#password_repeat-problem")).to_be_visible()
        look(page, "setup-repeat-mistake")
        set_up(page, origin)
        page.goto(f"{origin}/users")
        page.fill("#name", long_name)
        page.select_option("#role", "admin")
        page.locator(".new-user button").click()
        page.goto(f"{origin}/users")
        look(page, "users-long-name")
        add_user(page, "JAN")
        expect(page.locator("#name-problem")).to_be_visible()
        look(page, "users-mistake")
        page.goto(f"{origin}/nirgends")
        look(page, "not-found")
        open_menu(page)
        page.locator(".user-menu button").click()
        log_in(page, "jan", "falsch")
        expect(page.locator("[role=alert]")).to_be_visible()
        look(page, "login-mistake")


def test_a_deactivation_asks_first(chromium: Browser, port: str) -> None:
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "de", 390) as page:
        set_up(page, origin)
        page.goto(f"{origin}/users")
        add_user(page, "anna")
        page.goto(f"{origin}/users")
        row = page.locator("tbody tr", has_text="anna")
        deactivate = row.get_by_role("button", name="Deaktivieren anna")
        open_actions(row)

        deactivate.click()
        dialog = page.locator("#confirm")
        expect(dialog.locator("h2")).to_have_text("anna deaktivieren?")
        look(page, "confirm")
        page.keyboard.press("Enter")  # the safe answer has the focus
        expect(dialog).to_be_hidden()
        deactivate.click()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(row).to_contain_text("Aktiv")

        deactivate.click()
        dialog.get_by_role("button", name="Deaktivieren").click()
        expect(row).to_contain_text("Deaktiviert")
        look(page, "users-deactivated")
        open_actions(row)
        row.get_by_role("button", name="Aktivieren anna").click()  # nothing to confirm
        open_actions(row)
        expect(row.get_by_role("button", name="Deaktivieren anna")).to_be_visible()


@pytest.mark.parametrize("width", [1440, 320])
@pytest.mark.parametrize("script", [True, False])
def test_a_removal_of_a_user_asks_first(
    chromium: Browser, port: str, width: int, script: bool
) -> None:
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "de", width) as page:
        set_up(page, origin)
        page.goto(f"{origin}/users")
        add_user(page, "anna")
        page.goto(f"{origin}/users")
        row = page.locator("tbody tr", has_text="anna")
        expect(row.get_by_role("button", name="Löschen anna")).to_have_count(0)
        open_actions(row)
        row.get_by_role("button", name="Deaktivieren anna").click()
        page.locator("#confirm").get_by_role("button", name="Deaktivieren").click()
        expect(row).to_contain_text("Deaktiviert")
        look(page, "users-can-be-removed")
        if script:
            open_actions(row)
            row.get_by_role("button", name="Löschen anna").click()
            question = page.locator("#confirm")
        else:
            row.locator("form[action$='/remove']").evaluate("form => form.submit()")
            page.wait_for_url("**/remove")
            question = page.locator("main")
        expect(question).to_contain_text("anna löschen?" if script else "Chats von anna")
        look(page, "users-remove" if script else "users-remove-page")
        question.get_by_role("button", name="Endgültig löschen").click()
        expect(page.locator("[role=status]")).to_contain_text("Das Konto ist gelöscht")
        expect(row).to_have_count(0)


@pytest.mark.parametrize("width", [1440, 320])
@pytest.mark.parametrize("language", LANGUAGES)
def test_a_full_disk(
    chromium: Browser,
    school: tuple[FastAPI, str, int],
    language: Language,
    width: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, origin, _ = school
    app.state.accounts.set_language(1, language)
    disk = DiskOfDatabase(app.state.database)
    with browsing(chromium, language, width, expected="status of 5") as page:
        enter(page, app, origin)
        set_free(monkeypatch, 90_000_000, 10**11)
        page.goto(origin)
        expect(page.locator("#disk")).to_contain_text("90,0 MB" if language == "de" else "90.0 MB")
        look(page, "start-disk-full")
        disk.full = True
        page.goto(f"{origin}/users")
        for number in range(200):  # names are short, and the last page has some room left
            with page.expect_navigation() as answer:
                add_user(page, f"{'x' * 50}{number}")
            if answer.value.status == 507:
                break
            page.goto(f"{origin}/users")
        expect(page.locator("h1")).to_have_text(translate(language, "error.507.title"))
        look(page, "disk-full")


def test_plain_http_by_address(chromium: Browser, port: str) -> None:
    """No ``Sec-Fetch-Site``, no secure cookie and no clipboard API there."""
    origin = f"http://harvester.test:{port}"
    with browsing(chromium, "en") as page:
        set_up(page, origin)
        assert page.evaluate("[isSecureContext, typeof navigator.clipboard]") == [
            False,
            "undefined",
        ]
        page.goto(f"{origin}/users")
        add_user(page, "anna")
        page.click("text=Copy")
        expect(page.locator("[data-copy]")).to_have_text("Copied")
        start = page.locator("#start-password").inner_text()
        open_menu(page)
        page.locator(".user-menu button").click()
        page.focus("#password")
        page.keyboard.press("ControlOrMeta+v")
        expect(page.locator("#password")).to_have_value(start)


def test_everything_works_without_a_script(chromium: Browser, port: str) -> None:
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "en", java_script_enabled=False) as page:
        set_up(page, origin)
        page.goto(f"{origin}/users")
        add_user(page, "anna")
        start = page.locator("#start-password").inner_text()
        expect(page.locator("[data-copy]")).to_be_hidden()
        page.click("text=Back to the users")
        row = page.locator("tbody tr", has_text="anna")
        open_actions(row)
        row.get_by_role("button", name="Deactivate").click()
        expect(row).to_contain_text("Deactivated")
        open_actions(row)
        row.get_by_role("button", name="Activate").click()
        page.get_by_role("button", name="Deutsch").click()
        expect(page).to_have_url(f"{origin}/users")
        expect(page.locator("h1")).to_have_text("Nutzer")
        open_menu(page)
        page.locator(".user-menu button").click()
        log_in(page, "anna", start)
        expect(page).to_have_url(re.compile("/account$"))


# Workers and the queue


def test_from_the_first_worker_to_a_finished_run(
    chromium: Browser, port: str, tmp_path: Path
) -> None:
    """With the real dispatcher and a worker that speaks HTTP."""
    origin = f"http://127.0.0.1:{port}"
    pages = urls(5)
    with FakeWorker(key="worker-key") as fake, browsing(chromium, "de") as page:
        fake.outcomes[pages[4]] = [failed("login_required", upstream_status=200)]
        fake.hold()
        set_up(page, origin)
        look(page, "start-no-worker")
        page.click("text=Worker verbinden")
        page.fill("#name", "Mein Worker")
        page.fill("#base_url", fake.url)
        page.fill("#key", "falsch")
        page.locator("#key").press("Enter")
        expect(page.locator("#result")).to_contain_text("nimmt diesen Schlüssel nicht an")
        look(page, "worker-form-failed")
        page.fill("#key", "worker-key")
        page.locator("#key").press("Enter")
        expect(page.locator("#result h2")).to_have_text("Die Verbindung klappt")
        look(page, "worker-form-good")
        # The next step is in sight, without a way back to the end of the form.
        save = page.locator("#result button[value=save]")
        expect(save).to_be_in_viewport()
        save.click()
        expect(page.locator("#worker-1 .pill")).to_have_text("Bereit")

        engine = create_db_engine(tmp_path / "data" / "harvester.db")
        QueueStore(Database(engine), utcnow).create_run("Mein Vorgang", pages, OPTIONS)
        engine.dispose()
        page.locator("#worker-1-check").click()  # wakes the dispatcher, as a new run will do
        page.click("nav >> text=Vorgänge")
        page.click("#job-reading-1-details")
        expect(page.locator(".counts")).to_contain_text("5 in Arbeit", timeout=WAIT * 1000)
        fake.release()
        expect(page.locator("#job-reading-1 .pill")).to_have_text("Fertig", timeout=WAIT * 1000)
        expect(page.locator("#live-status")).to_have_text("Seiten lesen: Mein Vorgang ist fertig.")
        expect(page.locator("#task-5-more")).to_have_count(1, timeout=WAIT * 1000)
        expect(page.locator("#pages tbody tr").last).to_contain_text("nur nach einer Anmeldung")
        look(page, "queue-finished")


@contextlib.contextmanager
def served(app: FastAPI, dispatcher: Dispatcher | None = None) -> Iterator[str]:
    """The app in a thread, with or without the dispatcher; yields its origin."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))

    async def serve() -> None:
        if dispatcher is not None:
            dispatcher.start()
        await server.serve(sockets=[listener])
        if dispatcher is not None:
            await dispatcher.stop()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(WAIT)


@contextlib.contextmanager
def working(runner: LlmRunner) -> Iterator[None]:
    """The runner of the language model at work, in a loop of its own."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(runner.start)
    try:
        yield
    finally:
        asyncio.run_coroutine_threadsafe(runner.stop(), loop).result(WAIT)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(WAIT)


@pytest.fixture
def still(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str]]:
    """A filled harvester without its dispatcher, so nothing changes by itself; and its origin."""
    clock.time = utcnow()  # the browser has no other clock
    fill(app, database, clock)
    with served(app) as origin:
        yield app, origin


def enter(page: Page, app: FastAPI, origin: str, role: str = "admin") -> None:
    """Log in without the forms, as the first admin or as a user."""
    accounts = app.state.accounts
    if accounts.list_users():
        token = accounts.log_in("jan", PASSWORD, "")
    else:
        token = accounts.complete_setup("jan", PASSWORD, None)
    if role == "user":
        user, start = accounts.create_user("anna", "user")
        token = accounts.change_password(user.id, start, NEW)
    page.context.add_cookies([{"name": "harvester_session", "value": token, "url": origin}])


def test_a_worker_dies_while_a_run_is_under_way(
    chromium: Browser, database: Database, secrets: SecretBox, fast_hashing: None
) -> None:
    """On a clock that runs faster, since its pages go back only after a minute."""
    harness = Harness(database, secrets, scale=30)
    app = create_public_app(Settings(), database, secrets, now=harness.time)
    app.state.dispatcher = harness.dispatcher
    with (
        harness.fake() as north,
        harness.fake() as south,
        served(app, harness.dispatcher) as origin,
        browsing(chromium, "de") as page,
    ):
        enter(page, app, origin)
        harness.register(north, "Nord", ip_group="north")
        harness.register(south, "Süd", ip_group="south")
        north.hold()
        south.hold()
        pages = [url for n in range(4) for url in urls(10, f"h{n}.example")]
        run_id = harness.store.create_run("Mein Vorgang", pages, OPTIONS)
        harness.dispatcher.wake()
        north.wait_for(lambda: bool(north.visits))
        south.wait_for(lambda: bool(south.visits))
        page.goto(f"{origin}/jobs?run=1")
        expect(page.locator("#job-reading-1 .pill")).to_have_text("Läuft")
        expect(page.locator(".counts")).to_contain_text("in Arbeit")

        south.die()
        north.release()
        expect(page.locator("#job-reading-1 .pill")).to_have_text("Fertig", timeout=WAIT * 1000)
        expect(page.locator("#job-reading-1 .job-words")).to_have_text("40 von 40 Seiten fertig")
        expect(page.locator(".counts")).to_have_text("40 gelesen")
        assert harness.counts(run_id) == {"done": 40}
        page.goto(f"{origin}/workers")
        cards = page.locator("article.card")
        expect(cards.filter(has_text="Nord").locator(".pill")).to_have_text("Bereit")
        dead = cards.filter(has_text="Süd")
        expect(dead.locator(".pill")).to_have_text("Nicht erreichbar")
        expect(dead).to_contain_text("Der Worker antwortet nicht.")


def test_the_first_run_fills_an_empty_queue(chromium: Browser, app: FastAPI, clock: Clock) -> None:
    clock.time = utcnow()
    with served(app) as origin, browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs?view=pages")
        look(page, "queue-empty")
        page.evaluate("window.sameVisit = true")
        store = app.state.queue
        store.create_run("Der erste", urls(3), OPTIONS)
        expect(page.locator("#live-tasks tbody tr")).to_have_count(3, timeout=WAIT * 1000)
        look(page, "queue-first-run")

        # From now on only the parts are live, and what somebody types stays.
        page.fill("#filter-text", "halb getippt")
        asked: list[str] = []
        page.on("request", lambda one: asked.append(one.url.removeprefix(origin)))
        store.create_run("Der zweite", urls(2), OPTIONS)
        refresh(page)
        expect(page.locator("#live-tasks tbody tr")).to_have_count(5)
        page.wait_for_timeout(5_500)
        assert set(asked) == {"/jobs/pages?view=pages"}
        expect(page.locator("#filter-text")).to_have_value("halb getippt")
        assert page.evaluate("window.sameVisit")


def refresh(page: Page) -> None:
    """Do not wait for the next five seconds."""
    with page.expect_response(re.compile("/jobs/(live|pages)|/workers/live")):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


@pytest.mark.parametrize("width", [1440, 768, 390, 320])
def test_the_pages_with_a_lot_in_them(
    chromium: Browser, still: tuple[FastAPI, str], width: int
) -> None:
    app, origin = still
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(origin)
        look(page, "start-full")
        page.goto(f"{origin}/workers")
        look(page, "workers")
        page.goto(f"{origin}/workers/2/edit")
        look(page, "worker-edit")
        page.goto(f"{origin}/jobs")
        look(page, "queue")
        page.goto(f"{origin}/jobs?run=3&state=failed")
        page.locator("#task-19-summary").click()
        look(page, "queue-errors")
        long = "Unterrichtsmaterialien für die Sekundarstufe eins: Mathematik, Biologie, " * 2
        source_id = add_list(app, ["https://a.example/1"], name=long.strip())
        page.goto(f"{origin}/jobs?view=pages&source={source_id}")
        if width < 720:
            page.locator("#filter-fold-summary").click()
        expect(page.locator("#filter-source")).to_have_value(str(source_id))
        look(page, "queue-source")
        page.goto(f"{origin}/jobs?text=nirgends")
        look(page, "queue-nothing-found")


def test_a_refresh_does_not_disturb(
    chromium: Browser, still: tuple[FastAPI, str], database: Database
) -> None:
    app, origin = still
    waiting = [task.id for task in tasks_of(database, 3) if task.state == "queued"]
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs?run=3&state=queued")
        rows = page.locator("#pages tbody tr")
        expect(rows).to_have_count(8)
        page.fill("#filter-text", "halb getippt")
        page.locator("#job-reading-3-pause").focus()
        page.evaluate("scrollTo(0, 300)")

        set_task(database, waiting[0], state="done")
        refresh(page)
        expect(rows).to_have_count(7)
        expect(page.locator(".counts")).to_contain_text("15 gelesen")
        expect(page.locator("#job-reading-3-pause")).to_be_focused()
        expect(page.locator("#filter-text")).to_have_value("halb getippt")
        assert page.evaluate("scrollY") == 300
        assert page.url.endswith("?run=3&state=queued")

        # The second step stays open, and works for the form that it was opened for.
        page.locator("#job-reading-3-stop").click()
        look(page, "queue-cancel")
        set_task(database, waiting[1], state="done")
        refresh(page)
        expect(page.locator("#confirm")).to_be_visible()
        expect(page.locator(".counts")).to_contain_text("15 gelesen")
        page.locator("#confirm-yes").click()
        expect(page.locator("#job-reading-3 .pill")).to_have_text("Gestoppt")
        assert page.url.endswith("?run=3&state=queued")


def test_live_parts_by_themselves(
    chromium: Browser, still: tuple[FastAPI, str], database: Database
) -> None:
    """They ask every 5 seconds, not while the tab is hidden, and leave with the login."""
    app, origin = still
    asked: list[float] = []

    def wait_for_more(page: Page, count: int) -> None:
        deadline = time.monotonic() + WAIT
        while len(asked) < count:
            assert time.monotonic() < deadline
            page.wait_for_timeout(50)

    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.on(
            "request",
            lambda one: asked.append(time.monotonic()) if "/jobs/pages" in one.url else None,
        )
        began = time.monotonic()
        page.goto(f"{origin}/jobs?state=sent")
        wait_for_more(page, 2)
        assert asked[0] - began > 4
        assert 4 < asked[1] - asked[0] < 9

        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value: true, configurable: true})"
        )
        page.wait_for_timeout(6_000)
        assert len(asked) == 2
        page.evaluate("delete document.hidden")

        app.state.accounts.set_active(1, True)
        app.state.accounts.reset_password(1)  # ends all sessions
        page.wait_for_url(f"{origin}/login?next=%2Fjobs%3Fstate%3Dsent", timeout=WAIT * 1000)
        expect(page.locator("form[action='/login']")).to_have_count(1)


def test_a_harvester_that_does_not_answer(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    app, origin = still
    with browsing(chromium, "de", expected="503|htmx:(timeout|afterRequest)") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/workers")
        page.route("**/workers/live", lambda route: route.fulfill(status=503, body="x"))
        refresh(page)
        expect(page.locator("[data-stale]")).to_be_visible()
        expect(page.locator("#worker-1")).to_be_visible()
        page.unroute("**/workers/live")
        refresh(page)
        expect(page.locator("[data-stale]")).to_be_hidden()

        # It takes the request, but never answers.
        assert page.evaluate("htmx.config.timeout") == 10_000
        page.evaluate("htmx.config.timeout = 300")
        page.route("**/workers/live", lambda _: None)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("[data-stale]")).to_be_visible()


def test_the_queue_without_a_script(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    app, origin = still
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/jobs?run=3")
        page.select_option("#filter-state", "failed")
        page.locator(".filter-actions button").click()
        expect(page.locator("#pages tbody tr")).to_have_count(7)
        page.locator("#job-reading-3-stop").click()
        expect(page.locator("h1")).to_have_text("„Seiten lesen“ für Lernportal Mathematik stoppen?")
        page.click("main button.danger")
        expect(page.locator("#job-reading-3 .pill")).to_have_text("Gestoppt")
        assert "state=failed" in page.url
        page.goto(f"{origin}/workers")
        page.locator("#worker-3-remove").click()
        page.click("main button")
        expect(page.locator("#worker-3")).to_have_count(0)


# Sources


@pytest.fixture
def school_worker() -> Iterator[FakeWorker]:
    """A worker, and a website with two parts for it to find."""
    sitemap = f"{SITE}sitemap.xml"
    found = {f"{SITE}mathe/{n}": f"Aufgabe {n}: Brüche kürzen und erweitern" for n in range(1, 31)}
    found |= {f"{SITE}mathe/archiv/{n}": f"Alte Aufgabe {n}" for n in range(1, 6)}
    found |= {f"{SITE}schule/{n}": f"Neues aus der Schule {n}" for n in range(1, 9)}
    says = {
        **{"description": "Übungen mit Lösungen.", "keywords": ["Brüche", "Kürzen"]},
        **{"authors": ["Ada Weber"], "site_name": "Die Schule am See"},
        "license": {"id": "CC-BY-SA-4.0", "source": "json-ld", "confidence": "high"},
        "lrmi": {"learningResourceType": "Arbeitsblatt", "educationalLevel": "Klasse 6"},
    }
    with FakeWorker() as worker:
        for url, title in found.items():
            worker.outcomes[url] = [done(title=title, metadata=says)]
        worker.sites["school.example"] = FakeSite(
            {SITE: FakePage("Die Schule am See")},
            listed=[sitemap],
            sitemaps={sitemap: [{"loc": url, "title": title} for url, title in found.items()]},
        )
        yield worker


def connect(page: Page, origin: str, worker: FakeWorker) -> None:
    page.goto(f"{origin}/workers/new")
    page.fill("#name", "Mein Worker")
    page.fill("#base_url", worker.url)
    page.fill("#key", worker.key)
    page.locator("button[value=check]").click()
    page.locator("#result button[value=save]").click()
    expect(page.locator("#worker-1 .pill-good")).to_be_visible()


@pytest.mark.parametrize(("width", "language"), [(1440, "de"), (390, "en"), (390, "de")])
def test_from_an_address_to_a_file(
    chromium: Browser, port: str, school_worker: FakeWorker, language: Language, width: int
) -> None:
    """The whole way of v0.1, by clicks alone."""
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, language, width) as page:
        set_up(page, origin)
        connect(page, origin, school_worker)
        page.goto(origin)
        look(page, "start-ready")
        page.click("main a[href='/sources/new']")
        look(page, "source-new")
        expect(page.locator("#start_url")).to_be_hidden()
        page.click("label[for=goal-whole]")
        page.fill("#start_url", "school.example")
        look(page, "source-new-whole")
        page.locator("#start_url").press("Enter")

        expect(page.locator(".node-name").nth(1)).to_have_text("mathe", timeout=WAIT * 1000)
        look(page, "source-found")
        maths = page.locator(".node", has_text="mathe").last
        page.get_by_role("checkbox", name=re.compile(r"(Read|lesen).*mathe|mathe.*lesen")).click()
        expect(page.locator("#source-start")).to_contain_text("35")
        maths.locator("summary").first.click()
        page.get_by_role("checkbox", name=re.compile("archiv")).click()
        expect(page.locator("#source-start")).to_contain_text("30")
        expect(page.get_by_role("checkbox", name=re.compile("archiv"))).to_be_visible()
        look(page, "source-chosen")

        page.click("#source-start")
        page.get_by_label("WLO Bas").first.check()
        expect(page.locator("#live-fields [name=shown_set]")).to_have_value("2")
        look(page, "source-step-metadata")
        page.click("#metadata-save")
        expect(page.locator("#live-estimate")).to_contain_text("30")
        look(page, "source-start")
        page.locator("#more summary").click()
        page.fill("#pages_per_minute", "6000")
        look(page, "source-start-more")
        page.locator("#start-submit").click()
        expect(page.locator("#job-reading-1 .pill")).to_have_text(
            translate(language, "job_state.finished"), timeout=WAIT * 1000
        )
        look(page, "source-runs")
        page.click("#tab-results")
        look(page, "source-results")
        page.click("#to-files")
        page.locator(".order button").click()
        with page.expect_download() as download:
            page.locator(".files a.button").click()
        assert download.value.path().read_bytes().startswith(b"\xef\xbb\xbf")
        look(page, "source-files")
        page.locator("#records table a").first.click()
        look(page, "record")


def test_a_file_becomes_a_source(chromium: Browser, port: str, tmp_path: Path) -> None:
    table = tmp_path / "Meine Links.csv"
    lines = "".join(f"Aufgabe {n};https://a.example/{n};Mathe\n" for n in range(1, 41))
    table.write_text(f"Titel;Adresse;Fach\n{lines}", "utf-8")
    origin = f"http://127.0.0.1:{port}"
    for script in (True, False):
        with browsing(chromium, "de", 390, java_script_enabled=script) as page:
            if script:
                set_up(page, origin)
            else:
                page.goto(origin)
                log_in(page, "jan", PASSWORD)
            page.goto(f"{origin}/sources/new")
            page.click("label[for=goal-list]")
            if script:
                look(page, "source-new-list")
            page.set_input_files("#file", table)
            page.locator("#with-list button").click()
            expect(page.locator("h1")).to_have_text("Stimmt das so?")
            if script:
                look(page, "source-columns")
            page.locator("main form button").first.click()
            expect(page.locator("#source-start")).to_contain_text("40 Seiten")
            if script:
                look(page, "source-from-file")
            page.click("#source-start")
            page.get_by_label("WLO Basis", exact=True).check()
            if script:
                expect(page.locator("#columns .fold-count")).to_have_text("2 von 2 zugeordnet")
                page.locator("#columns summary").click()
                look(page, "source-step-columns")
            else:
                page.click("text=Felder dieses Sets zeigen")
                expect(page.locator("#columns .fold-count")).to_have_text("2 von 2 zugeordnet")
            page.click("#metadata-save")
            expect(page.locator("#start-submit")).to_be_visible()


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str, int]]:
    """A website that somebody has read a part of, without anything at work."""
    clock.time = utcnow()
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    source_id = add_website(app, database, name="Schule am See")
    sources_of(app).decide_node(source_id, "school.example/articles/", "", True)
    sources_of(app).decide_node(source_id, "school.example/articles/old/", "", False)
    add_records(database, clock, source_id, [f"{SITE}articles/{n}" for n in range(1, 56)])
    warnings = ["max_pages_reached", "limits_lowered", "links_truncated"]
    add_discovery(database, clock, source_id, found=67, added=67, blocked=3, warnings=warnings)
    with served(app) as origin:
        yield app, origin, source_id


def test_the_tree_stays_as_it_is(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, clock: Clock
) -> None:
    app, origin, source_id = school
    folders = [f"{SITE}part-{n}/{m}" for n in range(40) for m in range(2)]
    with database.write() as session:
        news = [dataclasses.replace(article(0), url=url, title=None) for url in folders]
        sources_of(app).add_found(session, source_id, news)
    with browsing(chromium, "de") as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/sources/{source_id}")
        look(page, "source-many-parts")
        old = page.get_by_role("checkbox", name=re.compile("old"))
        # What is chosen in part is open from the start: there is something to see.
        expect(old).to_have_attribute("aria-checked", "false")
        rows = page.locator("#tree-rows")
        rows.evaluate("one => one.scrollTop = 400")
        page.evaluate("scrollTo(0, 150)")

        # A tick far below changes the counters, and nothing else moves.
        last = page.get_by_role("checkbox", name=re.compile("part-7$|part-7 "))
        last.click()
        expect(last).to_have_attribute("aria-checked", "true")
        expect(last).to_be_focused()
        expect(page.locator("#source-start")).to_contain_text("7 Seiten")
        expect(old).to_have_count(1)
        assert page.locator("summary", has_text="articles").is_visible()
        page.keyboard.press("Space")
        expect(last).to_have_attribute("aria-checked", "false")

        # Neither does a refresh while the search goes on.
        add_discovery(database, clock, source_id, state="running", finished_at=None, found=90)
        page.reload()
        expect(old).to_have_count(1)
        rows.evaluate("one => one.scrollTop = 300")
        with database.write() as session:
            more = [dataclasses.replace(article(0), url=f"{SITE}articles/new/{n}") for n in (1, 2)]
            sources_of(app).add_found(session, source_id, more)
        expect(page.get_by_role("checkbox", name=re.compile(r"\bnew\b"))).to_have_count(
            1, timeout=WAIT * 1000
        )
        expect(old).to_have_count(1)
        assert rows.evaluate("one => one.scrollTop") == 300
        look(page, "source-searching")

        # A closed branch stays closed.
        page.locator("summary", has_text="articles").click()
        expect(old).to_be_hidden()
        page.wait_for_timeout(5_500)
        expect(old).to_be_hidden()

        # The number shows its pages, and a filter narrows them; the address says so.
        page.get_by_role("link", name=re.compile("Seiten.*articles")).click()
        expect(page.locator("#pages-title")).to_contain_text("articles")
        page.fill("#filter-text", "articles/5")
        page.locator("#filter-text").press("Enter")
        expect(page.locator(".page-title")).to_have_count(11)
        assert "text=articles%2F5" in page.url
        page.locator("#leave-all").click()
        expect(page.locator(".page-table [aria-checked=true]")).to_have_count(0)
        page.reload()
        expect(page.locator(".page-title")).to_have_count(11)


@pytest.mark.parametrize("width", [1440, 768, 390, 320])
def test_the_pages_of_a_source(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, width: int
) -> None:
    app, origin, source_id = school
    base = f"{origin}/sources/{source_id}"
    long_name = f"https://sehr-lange-adresse-ohne-ende.example/{'wort-' * 40}ende"
    add_list(app, [long_name], "Eine sehr lange Bezeichnung für eine kleine Liste " * 2)
    broken = add_website(app, database, name="Kaputt")
    with database.write() as session:
        removing = session.get(Source, broken)
        assert removing
        removing.removing_at = utcnow()
        ids = page_ids(database, source_id)
        failed_page = session.get(PageRow, ids[f"{SITE}articles/1"])
        assert failed_page
        failed_page.read_state, failed_page.error_code = "failed", "timeout"
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(origin)
        look(page, "start-with-sources")
        page.goto(f"{origin}/sources")
        look(page, "sources")
        page.goto(base)
        look(page, "source")
        page.goto(f"{base}/runs")
        page.locator("#search-result-summary").click()
        look(page, "source-search")
        page.goto(f"{base}?show=failed")
        look(page, "source-failed-pages")
        page.goto(f"{base}?node=school.example%2Fabout%2F")
        look(page, "source-one-folder")
        page.goto(f"{base}/results")
        page.click("#to-files")
        page.locator("#file-options summary").click()
        look(page, "results")
        page.locator("#records table a").first.click()
        look(page, "result")
        page.goto(f"{base}/settings")
        look(page, "settings")
        page.locator("#remove").click()
        look(page, "remove")
        page.goto(f"{origin}/sources/{source_id + 1}")
        look(page, "source-long-address")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_the_preview_images(
    chromium: Browser,
    school: tuple[FastAPI, str, int],
    database: Database,
    clock: Clock,
    width: int,
) -> None:
    app, origin, _ = school
    source_id = add_website(app, database, name="Mit Bildern", preview="page_or_screenshot")
    add_pictures(app, database, clock, source_id, count=5, taken=3)
    app.state.previews.fail(app.state.previews.waiting({}, 1)[0], "timeout", again=False)
    with database.read() as session:
        query = select(Preview.record_id).order_by(Preview.record_id)
        with_picture, *_, with_link = session.scalars(query)
    app.state.records.set_manual(with_link, "preview:url", "https://img.example/a.png", 1)
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{base}/results")
        page.locator("#previews").scroll_into_view_if_needed()
        images = page.locator(".picture img")
        expect(images).to_have_count(3)
        assert page.evaluate(
            "Promise.all([...document.images].map(one => (one.loading = 'eager', one.decode())))"
            ".then(all => all.length)"
        )
        look(page, "results-previews")
        page.goto(f"{base}/results/{with_picture}")
        assert page.locator("img.screenshot").evaluate("one => one.decode().then(() => 1)")
        look(page, "record-preview")
        page.goto(f"{base}/settings")
        page.locator("#more summary").first.click()
        look(page, "settings-previews")
        page.locator("#preview-none").check()
        page.locator("#preview_public").uncheck()
        page.locator("form[action$='/settings'] button").first.click()
        page.goto(f"{base}/results")
        page.click("#previews-remove")
        expect(page.locator("dialog[open]")).to_contain_text("3 Bildschirmfotos löschen?")
        look(page, "results-previews-remove")
        page.locator("dialog[open] button.danger").click()
        expect(page.locator("#previews")).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "language"), [(1440, "de"), (768, "en"), (390, "de"), (320, "en")]
)
def test_the_metadata_of_a_source(
    chromium: Browser, school: tuple[FastAPI, str, int], language: Language, width: int
) -> None:
    """The tab with a value for all pages and a place on the page, tried there; then the list with
    columns of its own, and a page with a correction."""
    app, origin, source_id = school
    app.state.accounts.set_language(1, language)
    app.state.dispatcher = StubDispatcher(f1="Ada Weber")
    templates = app.state.metadata.list_sets()
    sources_of(app).start_run(source_id, 1, only_unread=True)
    sources_of(app).change_metadata(source_id, SourceMetadata(templates[1].id), 1)
    compute(app)
    base = f"{origin}/sources/{source_id}"

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(f"{base}/metadata")
        page.locator("#fixed summary").click()
        page.select_option("#new_fixed", "ccm:educationalcontext")
        page.click("#add_fixed")
        first = page.locator("[name='fixed/ccm:educationalcontext']").first
        expect(first).to_be_visible()
        if first.get_attribute("type") == "checkbox":
            first.check()
        else:
            first.fill(page.locator("datalist option").first.get_attribute("value") or "")
        page.locator("#selectors summary").click()
        page.select_option("#new_selector", "cm:author")
        page.click("#add_selector")
        page.fill("[id='css/cm:author']", ".by")
        page.click("#test")
        expect(page.locator(".found")).to_contain_text("Ada Weber")
        look(page, "metadata-tab")
        page.click("#metadata-save")
        expect(page.locator("#stale")).to_contain_text("55")
        expect(page.locator("#read-again")).to_contain_text("55")
        look(page, "metadata-saved")

        page.click("#recompute")
        compute(app)
        page.reload()
        if width < 720:
            page.locator("#filter-fold-summary").click()
        page.locator("#more-columns summary").click()
        for number, key in enumerate(("cclom:general_keyword", "ccm:educationalcontext"), 1):
            page.select_option(f"#column-{number}", key)
        page.locator("#more-filters summary").click()
        page.select_option("#filter-field", "ccm:taxonid")
        expect(page.locator("#words option")).not_to_have_count(0)
        page.select_option("#filter-field", "")
        page.locator(".filter-actions button").click()
        expect(page.locator("#records table td.cell")).to_have_count(50)
        look(page, "results-columns")

        page.locator("#records table a").first.click()
        look(page, "record-metadata")
        page.locator("[id='edit-cclom:general_keyword']").click()
        page.fill("#value", "eins\nzwei")
        look(page, "record-edit")
        page.click("#save-value")
        words = page.locator("[id='field-cclom:general_keyword']")
        expect(words).to_contain_text(text("origin_badge.manual"))
        page.locator("#empty-fields summary").click()
        page.locator("[id='edit-ccm:taxonid']").click()
        entry = page.locator("#value-list option").nth(3).get_attribute("value")
        page.fill("#value", entry or "")
        page.click("#save-value")
        expect(page.locator("[id='field-ccm:taxonid']")).to_contain_text("jan")
        look(page, "record-corrected")


def test_a_source_is_deleted_after_a_question(
    chromium: Browser, school: tuple[FastAPI, str, int]
) -> None:
    app, origin, source_id = school
    with browsing(chromium, "de") as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/sources/{source_id}/settings")
        page.locator("#remove").click()
        expect(page.locator("#confirm h2")).to_have_text("Schule am See löschen?")
        page.locator("#confirm-yes").click()
        expect(page.locator(".notice-good")).to_have_text("Die Quelle ist gelöscht.")
        look(page, "sources-empty")


def test_the_tree_without_a_script(chromium: Browser, school: tuple[FastAPI, str, int]) -> None:
    app, origin, source_id = school
    with browsing(chromium, "en", java_script_enabled=False) as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/sources/{source_id}")
        old = page.get_by_role("checkbox", name=re.compile("old"))
        expect(old).to_have_attribute("aria-checked", "false")
        old.click()
        expect(page.locator("#decide-chosen")).to_contain_text("65 of 67")
        expect(page.locator("#source-start")).to_contain_text("10 pages")
        page.fill("#filter-text", "articles/6")
        page.locator("#filter-submit").click()
        expect(page.locator(".page-title")).to_have_count(2)
        page.locator("#take-all").click()
        expect(page.locator(".page-title")).to_have_count(2)
        page.goto(f"{origin}/sources/{source_id}/results")
        page.click("#to-files")
        page.locator(".order button").click()
        expect(page.locator(".files li")).to_have_count(1)


# Long lists


@pytest.fixture
def large(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str, int]]:
    """1,000 pages, their results, a run with all of them, and 40 more sources."""
    clock.time = utcnow()
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    kinds = ("artikel", "aufgaben", "themen", "termine", "personen", "videos")
    pages = [
        FoundPage(
            f"{SITE}{kinds[n % 6]}/klasse-{n % 13}/thema-{n % 25}/seite-{n}.html",
            "link",
            f"Eine Seite mit einem etwas längeren Titel, wie es ihn oft gibt: {n}",
        )
        for n in range(1000)
    ]
    source_id = add_website(app, database, pages, name="Lernportal")
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    add_records(database, clock, source_id, [page.url for page in pages])
    compute(app)
    for n in range(40):
        add_website(app, database, [article(n)], name=f"Quelle {n}: Material für die Schule")
    run_id = app.state.queue.create_run("Lernportal", [page.url for page in pages], OPTIONS)
    tasks = tasks_of(database, run_id)
    for task, code in zip(tasks[-9:], ["timeout", "bot_protection", "not_found"] * 3, strict=True):
        ended: dict[str, Any] = {"state": "failed", "finished_at": utcnow(), "attempts": 3}
        set_task(database, task.id, error_code=code, **ended)
    with served(app) as origin:
        yield app, origin, source_id


@pytest.mark.parametrize("size", [(1440, 900), (1280, 720), (390, 844), (320, 844)])
def test_long_lists_stay_short(
    chromium: Browser, large: tuple[FastAPI, str, int], size: tuple[int, int]
) -> None:
    app, origin, source_id = large
    base = f"{origin}/sources/{source_id}"
    width, height = size
    most = {  # in screens
        "sources": (f"{origin}/sources", 1.5, 3),
        "pages": (base, 1.5, 4),
        "results": (f"{base}/results", 2.05, 4.5),
        "queue": (f"{origin}/jobs?view=pages", 1.5, 4),
    }
    with browsing(chromium, "de", width) as page:
        page.set_viewport_size({"width": width, "height": height})
        enter(page, app, origin)
        for name, (path, desktop, phone) in most.items():
            page.goto(path)
            look(page, f"long-{name}")
            screens = page.evaluate("document.documentElement.scrollHeight / innerHeight")
            rows = page.locator(".list-rows tbody tr")
            expect(rows).to_have_count(25)
            box = page.locator("#list-rows")
            scrolls = box.evaluate("one => one.scrollHeight > one.clientHeight + 1")
            if width >= 720:
                assert scrolls, name
                # On a low screen the head of the page takes more of it.
                assert screens <= (desktop if height >= 900 else desktop + 0.25), (name, screens)
                # All of the card fits on the screen, and the keyboard moves the rows in it.
                card = page.locator(".card", has=box).last.bounding_box()
                assert card
                assert card["height"] <= height, name
                page.locator(".card", has=box).last.evaluate("one => one.scrollIntoView()")
                box.focus()
                page.keyboard.press("End")
                expect(rows.last).to_be_in_viewport()
                expect(page.locator("#pager-next")).to_be_in_viewport()
            else:
                assert not scrolls, name
                if width == 390:
                    assert screens <= phone, (name, screens)
                lines = rows.evaluate_all("all => Math.max(...all.map(one => one.clientHeight))")
                assert lines <= 100, (name, lines)
                expect(page.locator("#pager-above-next")).to_be_visible()
                expect(page.locator("#filter-text")).to_be_hidden()
                page.locator("#filter-fold-summary").click()
                expect(page.locator("#filter-text")).to_be_visible()
                look(page, f"long-{name}-filters")
        page.goto(f"{origin}/jobs?state=failed")
        expect(page.locator(".list-rows tbody tr")).to_have_count(9)
        if width < 720:
            expect(page.locator("#filter-fold-summary")).to_have_text("Filtern (1 gesetzt)")
        look(page, "long-queue-failed")
        columns = "column=ccm:taxonid&column=cclom:general_keyword&column=cclom:title"
        page.goto(f"{base}/results?{columns}")
        look(page, "long-results-columns")
        lists = app.state.metadata.list_vocabularies()
        subjects = next(one.id for one in lists if one.vocabulary.key == "wlo:taxonid")
        page.goto(f"{origin}/metadata/lists/{subjects}")
        look(page, "long-words")
        page.locator("#copy").click()
        page.wait_for_url("**note=copied")  # with its styles, else it is too wide for a moment
        look(page, "long-own-words")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_the_numbers(
    chromium: Browser, large: tuple[FastAPI, str, int], database: Database, width: int
) -> None:
    app, origin, source_id = large
    now = utcnow()
    lists = {
        one.vocabulary.key: [entry.value for entry in one.vocabulary.entries]
        for one in app.state.metadata.list_vocabularies()
    }
    view = app.state.metadata.get_set(sources_of(app).get(source_id).metadata_set_id)
    with_list = [one for one in view.definition.fields if one.active and one.vocabulary]
    assert len(with_list) > 6
    with database.write() as session:
        for row in session.scalars(select(RecordMetadata)):
            values = dict(row.values)
            for place, one in enumerate(with_list):
                words = lists[one.vocabulary]
                n = row.record_id * row.record_id // (place + 2)
                if n % 5:  # the others have none
                    some = [words[(n % 17) % len(words)], words[(n % 7) % len(words)]]
                    value = list(dict.fromkeys(some)) if one.multiple else some[0]
                    values[one.key] = {"value": value, "origin": "llm"}
            row.values = values
        session.execute(update(Run).values(source_id=source_id))
        ids = list(session.scalars(select(Task.id).order_by(Task.id)))[:900]
        for day in range(30):
            mine = ids[day * (day + 1) // 2 :][: day + 1]
            ended = {"state": "done", "finished_at": now - timedelta(days=day)}
            session.execute(update(Task).where(Task.id.in_(mine)).values(**ended))
        codes = ("timeout", "bot_protection", "not_found", "login_required", "too_large")
        for n, code in enumerate(codes):
            chosen = PageRow.id % 40 == n
            failed = {"read_state": "failed", "error_code": code}
            session.execute(update(PageRow).where(chosen).values(**failed))
        for n in range(3):
            session.add(
                LlmJob(
                    **{"source_id": source_id, "kind": "run", "calls": 40 * (n + 1)},
                    **{"created_at": now - timedelta(days=31 * n), "cost": Decimal(n + 1) / 7},
                )
            )
    paths = {"source": f"/sources/{source_id}/statistics", "all": "/statistics"}
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        for name, path in paths.items():
            page.goto(origin + path)
            expect(page.locator("#chart-days")).to_be_visible()
            expect(page.locator("#chart-months tbody tr")).to_have_count(3)
            look(page, f"statistics-{name}")
            # A line for each of some fields; one click brings all the values.
            expect(page.locator("#chart-spread .chart").locator("visible=true")).to_have_count(0)
            screens = page.evaluate("document.documentElement.scrollHeight / innerHeight")
            if width != 320:
                assert screens <= (2 if width == 1440 else 4.6), (name, screens)
            page.locator("#values-1-summary").click()
            expect(page.locator("#values-1 tbody tr").first).to_be_visible()
            look(page, f"statistics-{name}-values")
            page.locator("#values-1-summary").click()
            for summary in page.locator(".charts summary").all():
                summary.click()
            look(page, f"statistics-{name}-open")


@pytest.fixture
def updated(
    app: FastAPI, large: tuple[FastAPI, str, int], database: Database, clock: Clock
) -> tuple[FastAPI, str, int]:
    """The large harvester after 40 days with a schedule: reports of all kinds, changed records,
    and new pages that wait for a decision."""
    _, _, source_id = large
    now = utcnow()
    morning = now.astimezone(BERLIN).replace(hour=6, minute=0, second=0, microsecond=0)
    if morning > now:
        morning -= timedelta(days=1)
    app.state.workers.add("Hetzner", "https://extract-1.example.org", "k" * 20)
    app.state.updates.set_schedule(source_id, "daily", "06:00", None, 1)
    news = [FoundPage(f"{SITE}neu/{n}", "link", f"Ganz neu {n}") for n in range(3)]
    with database.write() as session:
        sources_of(app).add_found(session, source_id, news)
        session.execute(update(Source).values(llm_enabled=True, llm_cap=Decimal(5)))
    sources_of(app).decide_node(source_id, "school.example/neu/", "", False)
    news = [FoundPage(f"https://shop.example/{n}", "link", f"Ganz neu {n}") for n in range(3)]
    with database.write() as session:
        sources_of(app).add_found(session, source_id, news)
        ids = list(session.scalars(select(Record.id).order_by(Record.id).limit(12)))
    add_discovery(database, clock, source_id, found=1003, added=3)
    for day in range(40, -1, -1):
        moment = (morning - timedelta(days=day)).astimezone(UTC)
        ended = {"created_at": moment, "started_at": moment}
        ended |= {"finished_at": moment + timedelta(minutes=7)}
        run_id = add_run(database, clock, source_id, title="Lernportal", created_at=moment)
        counts = {"new": day % 4, "changed": day % 7, "gone": day % 5 == 1, "unchanged": 990}
        counts |= {"failed": 4 * (day % 11 == 3), "undecided": 3 * (not day)}
        report: dict[str, Any] = {"counts": counts, "run_id": run_id, "discovery_id": 1}
        if day % 13 == 5:
            report = {"state": "failed", "reason": "timeout", "counts": {}, "discovery_id": 1}
        if not day:
            counts |= {"new": 3, "changed": 2, "gone": 1}
        add_update(database, clock, source_id, **(ended | report))
    texts = ("Am Montag beginnt der Kurs um 8 Uhr.", "Am Dienstag beginnt der Kurs um 9 Uhr. " * 7)
    with database.write() as session:
        for number in range(30):
            sides: dict[str, Any] = {"old": f"Titel {number}", "new": f"Titel {number + 1}"}
            key = "title"
            if number % 3 == 0:
                key = "content"
                sides = {
                    "old": {"words": 1204, "text": texts[0]},
                    "new": {"words": 1210, "text": texts[1]},
                }
            session.add(
                Change(record_id=ids[0], key=key, at=now - timedelta(days=31 - number), **sides)
            )
        for number, source in enumerate(session.scalars(select(Source).offset(1).limit(6))):
            known: dict[str, Any] = {
                "trigger": "schedule",
                "read_all": False,
                "created_at": now,
                "counts": {},
            }
            state: dict[str, Any] = {"state": "failed", "reason": "timeout", "finished_at": now}
            if number > 1:
                state = {"state": "done", "counts": {"new": number}, "finished_at": now}
            session.add(Update(source_id=source.id, **(known | state)))
            source.schedule, source.schedule_at = "weekly", "07:00"
            source.next_update_at = now + timedelta(days=number + 1)
    return large


@pytest.mark.parametrize("size", [(1440, 900), (1280, 720), (390, 844), (320, 844)])
@pytest.mark.parametrize("language", LANGUAGES)
def test_updates_stay_short(
    chromium: Browser, updated: tuple[FastAPI, str, int], size: tuple[int, int], language: Language
) -> None:
    app, origin, source_id = updated
    app.state.accounts.set_language(1, language)
    base = f"{origin}/sources/{source_id}"
    width, height = size
    most = {  # in screens
        "start": (origin, 1.5, 2.6),
        "pages": (base, 1.6, 4.3),
        "runs": (f"{base}/runs", 1.75, 4.7),
        "one": (f"{base}/updates/3", 1, 1.7),
        "settings": (f"{base}/settings", 2.8, 4),
        "results": (f"{base}/results?update=41&status=changed", 2, 2.5),
        "source-list": (f"{origin}/sources", 1.5, 3.2),
    }
    with browsing(chromium, language, width) as page:
        page.set_viewport_size({"width": width, "height": height})
        enter(page, app, origin)
        for name, (path, desktop, phone) in most.items():
            page.goto(path)
            look(page, f"updates-{name}")
            screens = page.evaluate("document.documentElement.scrollHeight / innerHeight")
            if width != 320 and height >= 844:
                assert screens <= (desktop if width >= 720 else phone), (name, screens)
        page.goto(base)
        # Without scrolling: the button, the last report and the schedule.
        for one in ("#source-update", "#last-update"):
            expect(page.locator(one)).to_be_in_viewport()
        page.locator("#source-more-summary").click()
        expect(page.locator("#to-schedule")).to_be_in_viewport()
        look(page, "updates-more")
        page.locator("#to-schedule").click()
        expect(page.locator("#schedule-title")).to_be_in_viewport()
        expect(page.locator("#weekday")).to_be_hidden()
        page.check("#every-weekly")
        expect(page.locator("#weekday")).to_be_visible()
        expect(page.locator("#monthday")).to_be_hidden()
        expect(page.locator("#live-schedule")).to_contain_text("25 USD")
        monday = page.locator("#live-schedule strong").inner_text()
        page.select_option("#weekday", "2")
        expect(page.locator("#live-schedule strong")).not_to_have_text(monday)
        look(page, "updates-schedule")
        page.click("#schedule-save")
        expect(page.locator("[role=status]").last).to_be_visible()
        page.check("#every-never")
        expect(page.locator("#at")).to_be_hidden()
        expect(page.locator("#live-schedule")).to_have_text("")
        page.goto(f"{base}/results/1")
        look(page, "updates-record")
        page.locator("#history-fold > summary").click()
        # On a phone the latest 5, and the others on demand.
        expect(page.locator(".change:visible")).to_have_count(5 if width < 720 else 25)
        look(page, "updates-history")
        if width < 720:
            assert page.locator("#history").bounding_box()["height"] < 2.2 * height  # type: ignore[index]
            page.locator("#history-older > summary").click()
            expect(page.locator(".change:visible")).to_have_count(25)
        else:
            expect(page.locator("#history-older > summary")).to_be_hidden()
        page.locator("#history #pager-next").click()
        expect(page.locator(".change")).to_have_count(5)


def test_an_update_without_a_script(chromium: Browser, updated: tuple[FastAPI, str, int]) -> None:
    app, origin, source_id = updated
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "en", java_script_enabled=False) as page:
        enter(page, app, origin, "user")
        page.goto(base)
        page.click("#source-update")
        expect(page.locator("#head-jobs")).to_contain_text("The update begins")
        page.click("#tab-runs")
        page.click("#live-jobs .job-stop button")
        page.click("main button.danger")
        expect(page).to_have_url(f"{base}/runs")
        expect(page.locator("#live-updates .pill").first).to_have_text("Stopped")
        page.locator("#source-more-summary").click()
        page.click("#update-all")
        page.click("#live-jobs .job-stop button")
        page.click("main button.danger")
        page.locator("[id$=-link]").first.click()
        expect(page.locator("article")).to_have_count(1)
        page.goto(f"{base}/settings")
        page.check("#every-monthly")
        page.select_option("#monthday", "31")
        page.fill("#at", "")
        page.click("#schedule-save")
        expect(page.locator("#at-problem")).to_be_visible()
        page.fill("#at", "05:30")
        page.click("#schedule-save")
        expect(page.locator("#live-schedule")).to_contain_text("5:30")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_a_stable_link(chromium: Browser, large: tuple[FastAPI, str, int], width: int) -> None:
    app, origin, source_id = large
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{base}/results")
        page.click("#to-files")
        page.locator("#to-feeds").click()
        page.fill("#name", "Suche im Portal")
        look(page, "feeds-new")
        page.locator("#file-options summary").click()
        look(page, "feeds-options")
        page.locator("#new-feed button").last.click()
        address = page.locator("#feed-address")
        expect(address).to_contain_text(f"{origin}/feeds/")
        look(page, "feeds-created")
        secret = address.inner_text()
        assert secret not in page.url
        # The address is in no history: going back and forward does not show it again.
        page.locator(".card-action a").click()
        expect(page.locator("#feeds li")).to_contain_text("Suche im Portal")
        assert secret not in page.content()
        look(page, "feeds-list")
        screens = page.evaluate("document.documentElement.scrollHeight / innerHeight")
        # The narrowest phone gets a little more: with a wide font it needs 2.07.
        assert screens <= {1440: 1.25, 390: 2, 320: 2.1}[width], screens
        page.locator("#feeds li button").click()
        page.locator("dialog[open]").wait_for()
        look(page, "feeds-revoke")
        page.locator("dialog[open] button").first.click()
        expect(page.locator("#feeds li")).to_have_count(0)
        # Only what has changed: the day is there when it is wanted.
        page.goto(f"{base}/results")
        page.click("#to-files")
        page.locator(".order summary").first.click()
        look(page, "results-options")


def test_a_stable_link_and_the_numbers_without_a_script(
    chromium: Browser, school: tuple[FastAPI, str, int]
) -> None:
    app, origin, source_id = school
    base = f"{origin}/sources/{source_id}"
    with browsing(chromium, "en", java_script_enabled=False) as page:
        enter(page, app, origin, "user")
        page.goto(f"{base}/feeds")
        page.fill("#name", "Search")
        page.locator("#new-feed button").last.click()
        expect(page.locator("#feed-address")).to_contain_text("/feeds/")
        page.goto(f"{base}/feeds")
        page.locator("#feeds li button").click()
        page.locator("main button").first.click()
        expect(page.locator("#feeds li")).to_have_count(0)
        page.goto(f"{base}/statistics")
        expect(page.locator("#chart-pages")).to_be_visible()
        page.goto(f"{base}/results")
        page.click("#to-files")
        page.locator(".order summary").first.click()
        page.select_option("#changes", "day")
        page.fill("#since", "2026-12-01")
        page.locator(".order button").click()
        expect(page.locator(".files li")).to_have_count(1)


def test_a_low_window_scrolls_as_a_whole(
    chromium: Browser, large: tuple[FastAPI, str, int]
) -> None:
    app, origin, source_id = large
    with browsing(chromium, "de") as page:
        page.set_viewport_size({"width": 1000, "height": 560})
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        for box in ("#list-rows", "#tree-rows"):
            assert page.locator(box).evaluate("one => one.scrollHeight <= one.clientHeight + 1")


def test_through_a_long_list(
    chromium: Browser, large: tuple[FastAPI, str, int], database: Database, clock: Clock
) -> None:
    """The pager, the rows per page, and that a live list keeps its place."""
    app, origin, source_id = large
    add_discovery(database, clock, source_id, state="running", finished_at=None, found=1000)
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        page.evaluate("window.sameVisit = true")
        box = page.locator("#list-rows")
        titles = page.locator(".page-title")
        box.evaluate("one => one.scrollTop = 300")
        page.fill("#pager-page", "7")
        page.locator("#pager-page").press("Enter")
        expect(page).to_have_url(re.compile(r"\?page=7$"))
        assert box.evaluate("one => one.scrollTop") == 0  # other rows begin at the top
        page.locator("#rows-50").click()
        expect(titles).to_have_count(50)
        expect(page.locator("#pager-page")).to_have_value("4")
        assert page.url.endswith("?page=4")

        # A branch inside of one that came later shows its pages like any other.
        page.locator("summary", has_text="artikel").click()
        page.get_by_role("link", name=re.compile(r"Seiten.*klasse-10$")).click()
        expect(page.locator("#pages-title")).to_contain_text("artikel/klasse-10")
        page.locator("#pages-all").click()
        expect(page.locator("#pages-title")).to_have_text("Alle Seiten")

        box.evaluate("one => one.scrollTop = 400")
        before = titles.first.inner_text()
        news = [FoundPage(f"{SITE}zuletzt/{n}", "link") for n in range(3)]
        with database.write() as session:
            sources_of(app).add_found(session, source_id, news)
        expect(page.locator("#tree-rows")).to_contain_text("zuletzt", timeout=WAIT * 1000)
        assert box.evaluate("one => one.scrollTop") == 400
        assert titles.first.inner_text() == before
        assert page.evaluate("window.sameVisit")

        page.goto(f"{origin}/jobs?state=queued&page=2")
        box.evaluate("one => one.scrollTop = 250")
        task = tasks_of(database, 1)[0]
        set_task(database, task.id, state="done")
        refresh(page)
        expect(page.locator(".found-count")).to_have_text("990 Seiten")
        assert box.evaluate("one => one.scrollTop") == 250
        expect(page.locator("#pager-page")).to_have_value("2")


def test_a_wide_tree(chromium: Browser, sets: tuple[FastAPI, str], database: Database) -> None:
    app, origin = sets
    pages = [FoundPage(f"{SITE}teil-{n:03}/x", "link") for n in range(170)]
    source_id = add_website(app, database, pages)
    for script in (True, False):
        with browsing(chromium, "de", java_script_enabled=script) as page:
            enter(page, app, origin)
            page.goto(f"{origin}/sources/{source_id}")
            nodes = page.locator(".node-name")
            expect(nodes).to_have_count(51)
            if script:
                look(page, "tree-wide")
            page.click("text=Weitere 120 anzeigen")
            expect(nodes).to_have_count(171)
            last = page.get_by_role("checkbox", name="teil-169 lesen")
            state = last.get_attribute("aria-checked")
            last.click()
            expect(last).to_have_attribute("aria-checked", "false" if state == "true" else "true")
            expect(nodes).to_have_count(171)
            page.fill("#tree-find", "TEIL-16")
            page.locator("#tree-find").press("Enter")
            expect(nodes).to_have_count(10)
            assert page.locator("#tree-rows").evaluate("one => one.scrollTop") == 0
            if script:
                look(page, "tree-found")
            page.locator(".node-count").nth(3).click()
            expect(page.locator("#pages-title")).to_contain_text("teil-163")
            page.locator("#tree-all").click()
            expect(nodes.filter(has_text="teil-163")).to_have_count(1)


def test_long_lists_without_a_script(chromium: Browser, large: tuple[FastAPI, str, int]) -> None:
    app, origin, source_id = large
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        for path in ("/jobs?state=queued", "/sources", f"/sources/{source_id}?show=read"):
            page.goto(origin + path)
            rows = page.locator(".list-rows tbody tr")
            page.locator("#rows-50").click()
            expect(page.locator("#rows-50")).to_have_attribute("aria-current", "true")
            page.locator("#rows-25").click()
            expect(rows).to_have_count(25)
            page.wait_for_load_state()
            page.fill("#pager-page", "2")
            page.locator("#pager-page").press("Enter")
            expect(page).to_have_url(re.compile("page=2"))
            assert page.url.startswith(origin + path)
            page.locator("#pager-previous").click()
            expect(page.locator("#pager-previous")).to_have_count(0)


# Search orders


@pytest.fixture
def hits(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str, int]]:
    """A search order with 1,000 hits on 300 domains, some of them new since the last look."""
    clock.time = utcnow()
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    add_searcher(app)
    snippet = "Hier steht, was die Suchmaschine über die Seite sagt, und das ist oft lang. "
    found = [
        {
            "url": f"https://www.schulportal-{n % 300}.example/unterricht/solarenergie/seite-{n}",
            "title": f"Solarenergie im Unterricht: eine Seite mit einem längeren Titel ({n})",
            "snippet": snippet * 3 if n % 5 else None,
        }
        for n in range(1000)
    ]
    source_id = add_search(app, database, *found)
    warnings = ["most_new_reached"]
    add_discovery(database, clock, source_id, found=1000, added=50, outside=12, warnings=warnings)
    sources_of(app).decide_node(source_id, "schulportal-1.example/", "", True)
    with served(app) as origin:
        yield app, origin, source_id


@pytest.mark.parametrize("size", [(1440, 900), (1280, 720), (390, 844), (320, 844)])
def test_many_hits_stay_short(
    chromium: Browser, hits: tuple[FastAPI, str, int], size: tuple[int, int]
) -> None:
    app, origin, source_id = hits
    width, height = size
    with browsing(chromium, "de", width) as page:
        page.set_viewport_size({"width": width, "height": height})
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}")
        look(page, "search-hits")
        rows = page.locator(".list-rows tbody tr")
        expect(rows).to_have_count(25)
        expect(page.locator(".tree .node")).to_have_count(51)
        screens = page.evaluate("document.documentElement.scrollHeight / innerHeight")
        if width != 320:
            assert screens <= (1.5 if height >= 900 else 1.75 if width >= 720 else 4.4), screens
        lines = rows.evaluate_all("all => Math.max(...all.map(one => one.clientHeight))")
        assert lines <= 130, lines

        page.locator(".tree .node-count").nth(1).click()
        expect(page.locator("#domain-block")).to_be_visible()
        look(page, "search-domain")
        name = page.locator("#pages-title").inner_text()
        page.locator("#domain-block").click()
        expect(page.locator("#domain-blocked")).to_contain_text(name)
        expect(page.locator(".list-rows")).not_to_contain_text(f"{name} ")
        expect(page.locator(".tree")).to_contain_text("gesperrt")
        look(page, "search-domain-blocked")
        page.goto(f"{origin}/sources/{source_id}/settings")
        page.locator("#search-more > summary").click()
        look(page, "search-settings")
        page.goto(f"{origin}/sources")
        look(page, "search-sources")


@pytest.mark.parametrize(
    ("width", "language"), [(1920, "de"), (1920, "en"), (1440, "de"), (390, "de")]
)
def test_the_pages_on_a_topic(
    chromium: Browser,
    hits: tuple[FastAPI, str, int],
    width: int,
    language: Language,
) -> None:
    """From the goal to the hits of one website, and on to other words."""
    app, origin, _ = hits
    app.state.accounts.set_language(1, language)
    with FakeLlm() as llm, browsing(chromium, language, width) as page:
        app.state.llm_profiles.create(ProfileData("Luna", base_url=llm.url), llm.key)
        enter(page, app, origin)
        page.goto(f"{origin}/sources/new")
        look(page, "goal")
        for one in ("whole", "area", "list", "topic"):
            page.click(f"label[for=goal-{one}]")
            expect(page.locator("#start_url")).to_be_visible(visible=one != "list")
            expect(page.locator("#topic")).to_be_visible(visible=one == "topic")
            expect(page.locator("#text")).to_be_visible(visible=one == "list")
            look(page, f"goal-{one}")
        page.fill("#start_url", "www.schulportal-7.example")
        page.locator("#start_url").press("Enter")
        expect(page.locator("#topic-problem")).to_be_visible()
        look(page, "goal-mistake")
        page.fill("#topic", "Solarenergie, Windkraft")
        page.fill("#need", "Unterrichtsideen für die Sekundarstufe")
        page.locator("#topic").press("Enter")
        expect(page.locator("h1")).to_have_text("Solarenergie · schulportal-7.example")

        found = [
            {
                "url": f"https://www.schulportal-7.example/unterricht/physik/solar-{n}",
                "title": f"Solarenergie im Unterricht, Teil {n}",
                "snippet": "Eine Stunde mit Versuchen und Arbeitsblättern zum Mitnehmen.",
            }
            for n in range(1, 15)
        ]
        app.state.discoveries.cancel(app.state.discoveries.latest(2).id)
        order = app.state.sources.get(2).search
        with app.state.database.write() as session:
            hits_of = [SearchHit.model_validate(one) for one in found]
            pages = Hits(order, utcnow()).take([("Solarenergie", hits_of)])
            app.state.sources.add_hits(session, 2, pages, 50)
        page.goto(f"{origin}/sources/2")
        look(page, "topic-hits")
        page.fill("#topic-terms", "Photovoltaik")
        page.click("#topic-search")
        expect(page.locator("h1")).to_have_text("Photovoltaik · schulportal-7.example")
        expect(page.locator("#topic-terms")).to_have_count(0)
        page.locator("#head-jobs .job-stop button").click()
        page.click("#topic-whole-submit")
        expect(page.locator("h1")).to_have_text("www.schulportal-7.example")


@pytest.mark.parametrize("width", [1440, 390])
def test_a_new_search(chromium: Browser, hits: tuple[FastAPI, str, int], width: int) -> None:
    app, origin, _ = hits
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/new")
        look(page, "new-source")
        page.locator("#with-search > summary").click()
        look(page, "new-search")
        page.locator("#search-more > summary").click()
        look(page, "new-search-more")
        page.fill("#terms", "Solarenergie Unterricht\nWindkraft Schule")
        page.fill("#allowed", "Unsinn")
        page.locator("#with-search form > button").click()
        expect(page.locator("#allowed-problem")).to_be_visible()
        look(page, "new-search-mistake")
        page.fill("#allowed", "")
        page.locator("#with-search form > button").click()
        expect(page.locator("h1")).to_have_text("Solarenergie Unterricht")
        expect(page.locator("#head-jobs")).to_contain_text("Seiten suchen")
        look(page, "search-begun")


def test_a_search_without_a_script_and_without_a_worker(
    chromium: Browser, hits: tuple[FastAPI, str, int]
) -> None:
    app, origin, source_id = hits
    with browsing(chromium, "en", java_script_enabled=False) as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/sources/new")
        page.locator("#with-search > summary").click()
        page.fill("#terms", "solar energy")
        page.locator("#with-search form > button").click()
        expect(page.locator("h1")).to_have_text("solar energy")
        page.goto(f"{origin}/sources/{source_id}")
        page.locator("[id$=-domain]").first.click()
        page.locator("#domain-block").click()
        expect(page.locator("#domain-blocked")).to_be_visible()
        page.locator("[id$=-domain]").first.click()
        page.locator("#domain-source").click()
        expect(page.locator("#start_url")).to_have_value(re.compile(r"^https://www\.schulportal-"))
    (worker,) = app.state.workers.list_workers()
    app.state.workers.remove(worker.id)
    with browsing(chromium, "de", 390) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/new")
        page.locator("#with-search > summary").click()
        expect(page.locator("#terms")).to_have_count(0)
        look(page, "new-search-no-worker")


# Metadata


@pytest.fixture
def sets(app: FastAPI, clock: Clock) -> Iterator[tuple[FastAPI, str]]:
    clock.time = utcnow()
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    with served(app) as origin:
        yield app, origin


@pytest.mark.parametrize(("width", "language"), [(1440, "de"), (390, "de"), (390, "en")])
def test_a_set_from_a_template(
    chromium: Browser, sets: tuple[FastAPI, str], language: Language, width: int
) -> None:
    """The usual way: copy, switch off, move, change a field; with an extension and its parts."""
    app, origin = sets
    app.state.accounts.set_language(1, language)

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata")
        look(page, "sets")
        page.goto(f"{origin}/metadata/sets/3?open=event")
        look(page, "set-template")
        page.goto(f"{origin}/metadata/sets/3?at=event/schema:location")
        look(page, "field-template")
        page.goto(f"{origin}/metadata")
        page.locator("#set-3-copy").click()
        expect(page.locator("#name")).to_have_value(
            text("sets.copy_name", name=text("set_template.wlo_full.name"))
        )
        look(page, "set-copied")

        page.evaluate("window.sameVisit = true")
        rows = page.locator(".field-list").nth(1).locator("li[id]")
        subject = page.locator('[id="field---ccm:taxonid"]')
        tick = subject.get_by_role("checkbox")
        tick.click()
        expect(tick).to_have_attribute("aria-checked", "false")
        expect(tick).to_be_focused()
        subject.locator(".arrow-down").click()
        expect(rows.nth(1)).to_have_id("field---ccm:taxonid")
        expect(subject.locator(".arrow-down")).to_be_focused()
        assert page.evaluate("window.sameVisit")

        page.locator("a", has_text=re.compile("^(Veranstaltung|Event)$")).click()
        expect(page.locator('[id="field-event-schema:location"]')).to_be_visible()
        look(page, "set-extension")
        page.locator('[id="field-event-schema:location-link"]').click()
        page.locator("label[for=part-parts]").click()
        look(page, "field-parts")
        page.goto(f"{origin}/metadata/sets/4?at=-/cclom:title")
        expect(page.locator("#vocabulary")).to_be_hidden()
        page.select_option("#type", "vocabulary")
        expect(page.locator("#vocabulary")).to_be_visible()
        look(page, "field-list-missing")
        page.locator("#save").click()
        expect(page.locator("#vocabulary-problem")).to_be_visible()
        look(page, "field-mistake")
        page.goto(f"{origin}/metadata/sets/4?at=-/cclom:title")
        page.locator("label[for=part-more]").click()
        look(page, "field")
        page.locator("#remove-set").click()
        look(page, "set-remove")
        page.goto(f"{origin}/metadata/new")
        look(page, "set-new")
        page.goto(f"{origin}/metadata")
        look(page, "sets-own")


@pytest.mark.parametrize("width", [1440, 390])
def test_a_list_of_values(chromium: Browser, sets: tuple[FastAPI, str], width: int) -> None:
    app, origin = sets
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata/lists")
        look(page, "lists")
        if width < 720:
            page.locator("#filter-fold-summary").click()
        page.fill("#filter-text", "Fach")
        page.locator("#filter-submit").click()
        page.locator("main a", has_text=re.compile("^Fach$")).click()
        look(page, "list-template")
        page.locator("#copy").click()
        look(page, "list-copied")
        page.goto(f"{origin}/metadata/lists/new")
        look(page, "list-new")
        page.fill("#name", "Schularten")
        page.fill("#text", "Grundschule\nGymnasium\nMethode, Konzept")
        page.locator("main button").click()
        expect(page.locator("tbody tr")).to_have_count(3)
        page.locator("tbody a").first.click()
        page.fill("#synonyms", "Primarschule")
        page.locator("#more summary").click()
        look(page, "entry")
        page.locator("#save").click()
        expect(page.locator("tbody tr").first).to_contain_text("Primarschule")
        look(page, "list")
        page.locator("#more-entries").click()
        look(page, "list-more")
        page.goto(page.url.replace("/upload", "/settings"))
        look(page, "list-settings")


def test_a_set_without_a_script(chromium: Browser, sets: tuple[FastAPI, str]) -> None:
    app, origin = sets
    app.state.accounts.set_language(1, "en")
    fields = f"{origin}/metadata/sets/4"

    def yes() -> None:
        page.get_by_role("button", name=re.compile("^(Delete|Remove)")).last.click()

    with browsing(chromium, "en", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata")
        page.locator("#set-3-copy").click()
        subject = page.locator('[id="field---ccm:taxonid"]')
        subject.get_by_role("checkbox").click()
        expect(subject.get_by_role("checkbox")).to_have_attribute("aria-checked", "false")
        subject.locator(".arrow-down").click()
        page.locator('[id="field---cclom:title-link"]').click()
        page.fill("#label_en", "Headline")
        page.locator("#save").click()
        expect(page.locator('[id="field---cclom:title-link"]')).to_contain_text("Headline")
        page.locator('[id="field---cclom:title-link"]').click()
        page.locator("#remove").click()
        yes()
        expect(page.locator('[id="field---cclom:title"]')).to_have_count(0)
        page.locator("a", has_text=re.compile("^Event$")).click()
        page.locator('form[action$="/extension/remove"] button').click()
        yes()
        expect(page.locator("a", has_text=re.compile("^Event$"))).to_have_count(0)
        assert page.url.startswith(fields)
        page.goto(fields)
        page.locator("#remove-set").click()
        yes()
        expect(page.locator("#set-3")).to_be_visible()
        assert len(app.state.metadata.list_sets()) == 3


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize("width", [1440, 390, 320])
def test_the_set_for_new_sources(
    chromium: Browser, sets: tuple[FastAPI, str], width: int, script: bool
) -> None:
    """An admin chooses it and hides a template; then a source with few sets and with many."""
    app, origin = sets
    app.state.accounts.set_language(1, "de")
    service = app.state.metadata
    recipes = service.copy(2, "Rezepte für die Schulküche", 1)
    service.copy(3, "Veranstaltungskalender", 1)
    with browsing(chromium, "de", width, java_script_enabled=script) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/metadata")
        page.locator(f"#set-{recipes}-more summary").click()
        page.locator(f"#set-{recipes}-default").click()
        expect(page.locator(".notice-good")).to_contain_text("Neue Quellen bekommen jetzt")
        expect(page.locator(f"#set-{recipes} .pill")).to_have_text("Standard für neue Quellen")
        page.locator("#set-3-more summary").click()
        page.locator("#set-3-hidden").click()
        expect(page.locator("#set-3 .pill")).to_have_text(["Vorlage", "Ausgeblendet"])
        if script:  # axe needs one
            look(page, "sets-default")
        new = add_list(app, ["https://a.example/1"])
        page.goto(f"{origin}/sources/{new}/metadata")
        expect(page.locator(".set-choices label")).to_have_count(4)
        expect(page.get_by_label("Rezepte für die Schulküche")).to_be_checked()
        if script:
            look(page, "source-sets")
        for number in range(1, 5):
            service.create(SetDefinition(), f"Set {number}", "", 1)
        page.reload()
        expect(page.get_by_label("Veranstaltungskalender")).to_be_hidden()
        page.locator("#more-sets summary").click()
        if script:
            look(page, "source-sets-many")
        page.get_by_label("Veranstaltungskalender").check()
        page.locator("#metadata-save").click()
        expect(page.locator("#start-submit")).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_a_page_that_is_gone_and_a_set_that_stays(
    chromium: Browser, school: tuple[FastAPI, str, int], database: Database, width: int
) -> None:
    """What a user reads who is no admin."""
    app, origin, source_id = school
    with database.write() as session:
        gone = {"gone_at": utcnow() - timedelta(days=3), "gone_by": "answer"}
        session.execute(update(PageRow).where(PageRow.url == article(1).url).values(**gone))
    compute(app)
    mine = app.state.metadata.copy(2, "Rezepte für die Schulküche", 1)
    app.state.metadata.make_default(mine)
    with browsing(chromium, "de", width) as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/sources/{source_id}/results/1")
        expect(page.locator(".notice-warn").first).to_contain_text("Die Daten bleiben.")
        look(page, "result-gone")
        page.goto(f"{origin}/metadata/sets/{mine}")
        expect(page.locator("main")).to_contain_text("Nur Admins können es löschen.")
        expect(page.locator("#remove-set")).to_have_count(0)
        look(page, "set-default-user")


# Language models


@pytest.mark.parametrize(("language", "width"), [("de", 1440), ("en", 768), ("de", 390)])
def test_from_a_key_to_a_connected_model(
    chromium: Browser, still: tuple[FastAPI, str], language: Language, width: int
) -> None:
    app, origin = still
    with FakeLlm() as llm, browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/llm")
        look(page, "llm-empty")
        page.click(f"text={translate(language, 'llm.add')}")
        look(page, "llm-new")
        page.fill("#base_url", llm.url)
        page.fill("#key", "wrong")
        page.locator("#key").press("Enter")
        expect(page.locator("#result .notice-error")).to_be_visible()
        look(page, "llm-failed")
        page.fill("#key", llm.key)
        page.locator("button[value=check]").click()
        expect(page.locator("#result button[value=save]")).to_be_in_viewport()
        look(page, "llm-connected")
        page.locator("#prices > summary").click()
        page.locator("#more > summary").click()
        look(page, "llm-open")
        page.locator("#result button[value=save]").click()
        expect(page.locator("#llm-1 .pill-good")).to_be_visible()

        profiles = app.state.llm_profiles
        profiles.create(ProfileData("Eigener Server", base_url="https://ki.schule.example/v1"))
        no_prices = ProfileData("Ohne Preise", price_input=None, price_cached=None)
        profiles.create(dataclasses.replace(no_prices, price_output=None), "sk-x")
        source_id = add_website(app, app.state.database)
        with app.state.database.write() as session:
            for number, cost in ((1, Decimal("4.273")), (3, None)):
                session.add(
                    LlmJob(
                        **{
                            "source_id": source_id,
                            "kind": "run",
                            "profile_id": number,
                            "cost": cost,
                        },
                        **{
                            "state": "done",
                            "done": 6120,
                            "tokens_input": 43_201_877,
                            "tokens_output": 3_672_410,
                        },
                        created_at=utcnow(),
                    )
                )
        page.goto(f"{origin}/llm")
        look(page, "llm")
        page.locator("#llm-1-remove").click()
        expect(page.locator("#confirm")).to_be_visible()
        look(page, "llm-remove")
        page.locator("#confirm-yes").click()
        expect(page.locator("#llm-1")).to_have_count(0)


@pytest.fixture
def thousand(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[FastAPI, str, int]]:
    """A list of 1,000 pages that have been read with a set that a model can fill."""
    clock.time = utcnow()
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    addresses = [f"{SITE}artikel/{n}" for n in range(1000)]
    source_id = add_list(app, addresses, "Schule am See")
    wlo = next(one for one in app.state.metadata.list_sets() if one.builtin_key == "wlo_base")
    sources_of(app).change_metadata(source_id, SourceMetadata(wlo.id), 1)
    add_records(database, clock, source_id, addresses)
    with database.write() as session:
        session.execute(update(Record).values(page_data={}, language="de"))
        session.execute(update(RecordText).values(content=answers.TEXT))
    compute(app)
    with served(app) as origin:
        yield app, origin, source_id


@pytest.mark.parametrize(("language", "width"), [("de", 1440), ("en", 1440), ("de", 390)])
def test_a_model_fills_the_fields(
    chromium: Browser, thousand: tuple[FastAPI, str, int], language: Language, width: int
) -> None:
    """From the tick with its cost over a pause to the evidence of a value."""
    app, origin, source_id = thousand
    app.state.accounts.set_language(1, language)
    base = f"{origin}/sources/{source_id}"

    def text(key: str, **params: object) -> str:
        return translate(language, key, **params)

    with FakeLlm() as llm, browsing(chromium, language, width) as page:
        llm.reply = answers.everything
        enter(page, app, origin)
        page.goto(f"{base}/metadata")
        expect(page.locator("#ai")).to_contain_text(text("llm_choice.not_connected"))
        look(page, "ai-not-connected")
        app.state.llm_profiles.create(ProfileData("OpenAI", base_url=llm.url), llm.key)

        page.reload()
        expect(page.locator("#llm_cap")).to_be_hidden()
        look(page, "ai-choice")
        page.check("#llm")
        expect(page.locator("#llm_cap")).to_be_visible()
        look(page, "ai-chosen")
        page.fill("#llm_cap", "0")
        page.click("#metadata-save")
        expect(page.locator("#llm_cap-problem")).to_be_visible()
        look(page, "ai-cap-problem")
        page.fill("#llm_cap", "0,02")
        page.click("#metadata-save")
        look(page, "ai-saved")
        page.goto(f"{base}/start?which=all")
        expect(page.locator("#ai-estimate")).to_be_visible()
        look(page, "ai-estimate")

        page.goto(f"{base}/recompute")
        look(page, "ai-recompute")
        page.click("#recompute-start")
        expect(page.locator("#ai-1 progress")).to_be_visible()
        look(page, "ai-running")
        ai_runner = app.state.llm_runner
        with working(ai_runner):
            expect(page.locator("#ai-1-cap")).to_be_visible(timeout=WAIT * 1000)
            look(page, "ai-cap-reached")
            page.goto(f"{base}/results")
            expect(page.locator("#live-ai-line")).to_contain_text(text("llm_line.paused"))
            look(page, "ai-results")
            page.goto(origin)
            expect(page.locator("#needs")).to_contain_text("Schule am See")
            look(page, "ai-start")
            page.locator("#needs a").click()
            page.fill("#ai-1-cap", "0,03")
            page.click("#ai-1-resume")
            expect(page.locator("#job-describing-1-pause")).to_be_visible()
            expect(page.locator("#ai-1-cap")).to_be_visible(timeout=WAIT * 1000)
            page.click("#job-describing-1-stop")
            expect(page.locator("#confirm")).to_be_visible()
            look(page, "ai-stop")
            page.locator("#confirm-yes").click()
            expect(page.locator("#ai-1 .pill")).to_have_text(text("llm_job_state.stopped"))
        page.locator("#ai-1-more summary").click()
        look(page, "ai-figures")

        compute(app)
        page.goto(f"{base}/results?origin=llm&column=ccm:taxonid&column=ccm:commonlicense_key")
        look(page, "ai-results-filtered")
        page.locator("#records table a").first.click()
        expect(page.locator("[id='field-ccm:commonlicense_key'] .origin-llm")).to_be_visible()
        look(page, "ai-record")
        page.locator("[id='to-ccm:commonlicense_key']").click()
        expect(page.locator("mark:target")).to_be_in_viewport()
        page.click("#ask-again")
        expect(page.locator("#ask")).to_contain_text(text("record_ai.answered"))
        look(page, "ai-asked-again")


def test_typing_a_limit_while_the_page_asks(
    chromium: Browser, thousand: tuple[FastAPI, str, int], database: Database
) -> None:
    """A run that is still reading has the part ask again, which must not change what is typed."""
    app, origin, source_id = thousand
    paused = {"state": "paused", "reason": "cap", "cap": Decimal(5), "cost": Decimal("4.99")}
    with browsing(chromium, "de") as page:
        with database.write() as session:
            session.execute(update(Source).values(llm_enabled=True, llm_cap=Decimal(5)))
            run = Run(
                **{"title": "R", "kind": "harvest", "state": "active", "contract": False},
                **{"options": {"format": "markdown"}, "pages_per_minute": 1, "pages_at_once": 1},
                created_at=utcnow(),
                source_id=source_id,
            )
            session.add(run)
            session.flush()
            session.add(
                LlmJob(
                    **{"source_id": source_id, "run_id": run.id, "kind": "run", "calls": 9},
                    **{"records": 500, "done": 400, "created_at": utcnow()},
                    **paused,
                )
            )
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/runs")
        field = page.locator("#ai-1-cap")
        expect(field).to_have_value("10")
        field.press("Control+A")
        page.keyboard.type("2")
        with database.write() as session:
            session.execute(update(LlmJob).values(records=501))
        with page.expect_response(re.compile("/ai$"), timeout=WAIT * 1000):
            pass
        page.wait_for_timeout(300)  # what the answer would change
        page.keyboard.type("0")
        expect(field).to_have_value("20")


def test_a_model_fills_without_a_script(
    chromium: Browser, thousand: tuple[FastAPI, str, int]
) -> None:
    app, origin, source_id = thousand
    base = f"{origin}/sources/{source_id}"
    with FakeLlm() as llm, browsing(chromium, "de", java_script_enabled=False) as page:
        app.state.llm_profiles.create(ProfileData("OpenAI", base_url=llm.url), llm.key)
        enter(page, app, origin)
        page.goto(f"{base}/metadata")
        page.check("#llm")
        page.fill("#llm_cap", "2,50")
        page.click("#metadata-save")
        page.goto(f"{base}/recompute")
        page.check("#how-all")
        page.click("#recompute-start")
        page.click("#job-describing-1-pause")
        page.click("#job-describing-1-resume")
        page.click("#job-describing-1-stop")
        page.click("main button.danger")
        expect(page.locator("#ai-1 .pill")).to_have_text("Gestoppt")
        page.goto(f"{base}/results")
        page.locator("#records table a").first.click()
        page.click("#ask-again")
        expect(page.locator("#ask")).to_contain_text("KI liest diese Seite gerade.")


def test_a_model_without_a_script(chromium: Browser, still: tuple[FastAPI, str]) -> None:
    app, origin = still
    with FakeLlm() as llm, browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/llm/new")
        page.fill("#base_url", llm.url)
        page.fill("#key", llm.key)
        page.locator("button[value=check]").click()
        page.locator("#result button[value=save]").click()
        page.locator("#llm-1-check").click()
        expect(page.locator(".notice-good")).to_contain_text("OpenAI: Verbunden.")
        page.locator("#llm-1-enabled").click()
        expect(page.locator("#llm-1 .pill")).to_have_text("Ausgeschaltet")
        page.locator("#llm-1-remove").click()
        page.click("main button")
        expect(page.locator("#llm-1")).to_have_count(0)

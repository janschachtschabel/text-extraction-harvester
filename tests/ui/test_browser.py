"""The pages in a real Chromium, served by the real process: the way from the first visit to a
second user, the layout, accessibility, and what depends on the browser.

``HARVESTER_CHROMIUM`` names another Chromium than the one Playwright installs.
``HARVESTER_SCREENSHOTS`` names a folder for a picture of every page.
"""

import asyncio
import contextlib
import hashlib
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
import uvicorn
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect, sync_playwright

from conftest import Clock
from fakes.worker import FakeWorker, failed
from harvester.accounts.service import Language
from harvester.app import create_public_app
from harvester.db import Database, create_db_engine, utcnow
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.ui.i18n import LANGUAGES, translate
from processes import environment, running, wait_for
from queue_tools import OPTIONS, Harness, tasks_of, urls
from ui.queue_data import fill, set_task

pytestmark = pytest.mark.browser

PASSWORD = "correct horse"  # noqa: S105
NEW = "another horse"
AXE: Final = Path(__file__).parent / "vendor" / "axe-core-4.14.0.min.js"
AXE_SHA256: Final = "20c09fe157a8a34a30e241aaa1fcdade657734f08ab379ecfbeb7d45cc46e878"
_RUN_AXE: Final = """async () => {
  const tags = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"];
  const result = await axe.run(document, {runOnly: {type: "tag", values: tags}});
  return result.violations.map(one => `${one.id}: ${one.nodes.map(n => n.target).join(", ")}`);
}"""


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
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
        wait_for(env["INTERNAL_PORT"], "/ready", 200, 15)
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
    context.set_default_timeout(10_000)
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
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), label
    page.evaluate(AXE.read_text("utf-8"))
    assert page.evaluate(_RUN_AXE) == [], label


def set_up(page: Page, origin: str) -> None:
    page.goto(origin)
    page.fill("#name", "jan")
    page.fill("#password", PASSWORD)
    page.fill("#password_repeat", PASSWORD)
    page.locator("main button").click()
    expect(page.locator("h1")).to_contain_text("jan")


def log_in(page: Page, name: str, password: str) -> None:
    page.fill("#name", name)
    page.fill("#password", password)
    page.locator("main button").click()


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
        page.fill("#name", "anna")
        page.locator(".new-user button").click()
        expect(page.locator("h1")).to_have_text(text("handover.created_title", name="anna"))
        page.click(f"text={text('handover.copy')}")
        expect(page.locator("[data-copy]")).to_have_text(text("handover.copied"))
        look(page, "start-password")
        start = page.locator("#start-password").inner_text()
        page.click(f"text={text('handover.back')}")
        look(page, "users")
        page.goto(f"{origin}/account")
        look(page, "account")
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
        expect(page.locator("h1")).to_contain_text("anna")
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
        page.fill("#name", "JAN")
        page.locator(".new-user button").click()
        expect(page.locator("#name-problem")).to_be_visible()
        look(page, "users-mistake")
        page.goto(f"{origin}/nirgends")
        look(page, "not-found")
        page.locator(".user-menu button").click()
        log_in(page, "jan", "falsch")
        expect(page.locator("[role=alert]")).to_be_visible()
        look(page, "login-mistake")


def test_a_deactivation_asks_first(chromium: Browser, port: str) -> None:
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "de", 390) as page:
        set_up(page, origin)
        page.goto(f"{origin}/users")
        page.fill("#name", "anna")
        page.locator(".new-user button").click()
        page.goto(f"{origin}/users")
        row = page.locator("tbody tr", has_text="anna")
        deactivate = row.get_by_role("button", name="Deaktivieren anna")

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
        row.get_by_role("button", name="Aktivieren anna").click()  # nothing to confirm
        expect(row.get_by_role("button", name="Deaktivieren anna")).to_be_visible()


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
        page.fill("#name", "anna")
        page.locator(".new-user button").click()
        page.click("text=Copy")
        expect(page.locator("[data-copy]")).to_have_text("Copied")
        start = page.locator("#start-password").inner_text()
        page.locator(".user-menu button").click()
        page.focus("#password")
        page.keyboard.press("ControlOrMeta+v")
        expect(page.locator("#password")).to_have_value(start)


def test_everything_works_without_a_script(chromium: Browser, port: str) -> None:
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "en", java_script_enabled=False) as page:
        set_up(page, origin)
        page.goto(f"{origin}/users")
        page.fill("#name", "anna")
        page.locator(".new-user button").click()
        start = page.locator("#start-password").inner_text()
        expect(page.locator("[data-copy]")).to_be_hidden()
        page.click("text=Back to the users")
        row = page.locator("tbody tr", has_text="anna")
        row.get_by_role("button", name="Deactivate").click()
        expect(row).to_contain_text("Deactivated")
        row.get_by_role("button", name="Activate").click()
        page.get_by_role("button", name="Deutsch").click()
        expect(page).to_have_url(f"{origin}/users")
        expect(page.locator("h1")).to_have_text("Nutzer")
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
        page.keyboard.press("Enter")
        expect(page.locator("#result")).to_contain_text("nimmt diesen Schlüssel nicht an")
        look(page, "worker-form-failed")
        page.fill("#key", "worker-key")
        page.keyboard.press("Enter")
        expect(page.locator("#result h2")).to_have_text("Die Verbindung klappt")
        look(page, "worker-form-good")
        page.get_by_role("button", name="Speichern").click()
        expect(page.locator("#worker-1 .pill")).to_have_text("Bereit")

        engine = create_db_engine(tmp_path / "data" / "harvester.db")
        QueueStore(Database(engine), utcnow).create_run("Mein Vorgang", pages, OPTIONS)
        engine.dispose()
        page.locator("#worker-1-check").click()  # wakes the dispatcher, as a new run will do
        page.click("nav >> text=Warteschlange")
        expect(page.locator("#run-1 .counts")).to_contain_text("5 in Arbeit", timeout=20_000)
        fake.release()
        expect(page.locator("#run-1 .pill")).to_have_text("Fertig", timeout=30_000)
        expect(page.locator("#live-status")).to_have_text("Mein Vorgang ist fertig.")
        expect(page.locator("#task-5-more")).to_have_count(1, timeout=10_000)
        expect(page.locator("tbody tr").first).to_contain_text("nur nach einer Anmeldung")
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
        thread.join(10)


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
        page.goto(f"{origin}/queue")
        expect(page.locator("#run-1 .pill")).to_have_text("Läuft")
        expect(page.locator("#run-1 .counts")).to_contain_text("in Arbeit")

        south.die()
        north.release()
        expect(page.locator("#run-1 .pill")).to_have_text("Fertig", timeout=40_000)
        expect(page.locator("#run-1 .progress-text")).to_have_text("40 von 40 Seiten fertig")
        expect(page.locator("#run-1 .counts")).to_have_text("40 gelesen")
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
        page.goto(f"{origin}/queue")
        look(page, "queue-empty")
        page.evaluate("window.sameVisit = true")
        store = app.state.queue
        store.create_run("Der erste", urls(3), OPTIONS)
        expect(page.locator("#live-tasks tbody tr")).to_have_count(3, timeout=8_000)
        expect(page.locator("#filter-run")).to_contain_text("Der erste")
        look(page, "queue-first-run")

        # From now on only the parts are live, and what somebody types stays.
        page.fill("#filter-text", "halb getippt")
        asked: list[str] = []
        page.on("request", lambda one: asked.append(one.url.removeprefix(origin)))
        store.create_run("Der zweite", urls(2), OPTIONS)
        refresh(page)
        expect(page.locator("#live-tasks tbody tr")).to_have_count(5)
        expect(page.locator("#run-2")).to_be_visible()
        page.wait_for_timeout(5_500)
        assert set(asked) == {"/queue/runs", "/queue/tasks"}
        expect(page.locator("#filter-text")).to_have_value("halb getippt")
        assert page.evaluate("window.sameVisit")


def refresh(page: Page) -> None:
    """Do not wait for the next five seconds."""
    with page.expect_response(re.compile("/queue/tasks|/workers/live")):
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
        page.goto(f"{origin}/queue")
        look(page, "queue")
        page.goto(f"{origin}/queue?run=3&state=failed")
        page.locator("#run-3-errors-summary").click()
        page.locator("#task-19-summary").click()
        look(page, "queue-errors")
        page.goto(f"{origin}/queue?text=nirgends")
        look(page, "queue-nothing-found")


def test_a_refresh_does_not_disturb(
    chromium: Browser, still: tuple[FastAPI, str], database: Database
) -> None:
    app, origin = still
    waiting = [task.id for task in tasks_of(database, 3) if task.state == "queued"]
    with browsing(chromium, "de") as page:
        enter(page, app, origin, "user")
        page.goto(f"{origin}/queue?run=3&state=queued")
        rows = page.locator("tbody tr")
        expect(rows).to_have_count(8)
        page.locator("#run-3-errors-summary").click()
        page.locator("#run-3-pause").focus()
        page.fill("#filter-text", "halb getippt")
        page.locator("#run-3-pause").focus()
        page.evaluate("scrollTo(0, 300)")

        set_task(database, waiting[0], state="done")
        refresh(page)
        expect(rows).to_have_count(7)
        expect(page.locator("#run-3 .counts")).to_contain_text("15 gelesen")
        expect(page.locator("#run-3-pause")).to_be_focused()
        assert page.locator("#run-3-errors").get_attribute("open") is not None
        expect(page.locator("#filter-text")).to_have_value("halb getippt")
        assert page.evaluate("scrollY") == 300
        assert page.url.endswith("?run=3&state=queued")

        # The second step stays open, and works for the form that it was opened for.
        page.locator("#run-3-cancel").click()
        look(page, "queue-cancel")
        set_task(database, waiting[1], state="done")
        refresh(page)
        expect(page.locator("#confirm")).to_be_visible()
        expect(page.locator("#run-3 .counts")).to_contain_text("15 gelesen")
        page.locator("#confirm-yes").click()
        expect(page.locator("#run-3 .pill")).to_have_text("Abgebrochen")
        assert page.url.endswith("?run=3&state=queued")


def test_live_parts_by_themselves(
    chromium: Browser, still: tuple[FastAPI, str], database: Database
) -> None:
    """They ask every 5 seconds, not while the tab is hidden, and leave with the login."""
    app, origin = still
    asked: list[float] = []
    with browsing(chromium, "de") as page:
        enter(page, app, origin)
        page.on(
            "request",
            lambda one: asked.append(time.monotonic()) if "/queue/tasks" in one.url else None,
        )
        page.goto(f"{origin}/queue?state=sent")
        page.wait_for_timeout(11_500)
        assert len(asked) == 2

        page.evaluate(
            "Object.defineProperty(document, 'hidden', {value: true, configurable: true})"
        )
        page.wait_for_timeout(6_000)
        assert len(asked) == 2
        page.evaluate("delete document.hidden")

        app.state.accounts.set_active(1, True)
        app.state.accounts.reset_password(1)  # ends all sessions
        page.wait_for_url(f"{origin}/login?next=%2Fqueue%3Fstate%3Dsent", timeout=8_000)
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
        page.goto(f"{origin}/queue")
        page.select_option("#filter-state", "failed")
        page.click("text=Filtern")
        expect(page.locator("tbody tr")).to_have_count(9)
        page.locator("#run-3-cancel").click()
        expect(page.locator("h1")).to_have_text("Lernportal Mathematik abbrechen?")
        page.click("text=Vorgang abbrechen")
        expect(page.locator("#run-3 .pill")).to_have_text("Abgebrochen")
        assert "state=failed" in page.url
        page.goto(f"{origin}/workers")
        page.locator("#worker-3-remove").click()
        page.click("main button")
        expect(page.locator("#worker-3")).to_have_count(0)

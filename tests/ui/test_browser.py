"""The pages in a real Chromium, served by the real process: the way from the first visit to a
second user, the layout, accessibility, and what depends on the browser.

``HARVESTER_CHROMIUM`` names another Chromium than the one Playwright installs.
``HARVESTER_SCREENSHOTS`` names a folder for a picture of every page.
"""

import contextlib
import hashlib
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright

from harvester.accounts.service import Language
from harvester.ui.i18n import LANGUAGES, translate
from processes import environment, running, wait_for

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
    chromium: Browser, language: Language, width: int = 1440, **options: Any
) -> Iterator[Page]:
    """A page in a new browser profile; an error in its console fails the test."""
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
    # A refused form is an answer with a status like 422, which Chromium reports.
    assert [text for text in problems if "status of 4" not in text] == []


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

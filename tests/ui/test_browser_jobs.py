"""The jobs in a real browser: everything is stopped where it is seen, with and without a script,
and the rows fit wherever they stand, on a wide screen as on a phone."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import update

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.llm.models import LlmJob
from harvester.queue.models import Run
from harvester.selection.models import Judgement
from queue_tools import OPTIONS
from ui.chatting import add_message, chats_of, set_chat
from ui.queue_data import fill
from ui.source_data import (
    add_discovery,
    add_records,
    add_run,
    add_update,
    add_website,
    article,
    sources_of,
)
from ui.test_browser import browsing, chromium, clock, enter, look, served

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser

SIZES = [(1920, 1080), (2200, 1100), (1440, 900), (1024, 768), (390, 844)]
LONG = "Unterrichtsmaterialien für die Sekundarstufe I: Mathematik, Biologie und Erdkunde"


@pytest.fixture
def busy(app: FastAPI, database: Database, clock: Clock) -> Iterator[str]:
    """Jobs of all kinds and states, with workers and a chat; its origin. The search is of
    source 1, which has the chat."""
    now = clock()
    app.state.accounts.complete_setup("jan", "correct horse", None)
    names = ("Schule am See", "Klexikon", LONG, "Bildungsserver Blog", "Umwelt im Unterricht")
    ids = [add_website(app, database, [article(n) for n in range(40)], name=n) for n in names]
    fill(app, database, clock)
    rows: list[Any] = [
        Judgement(
            **{"source_id": ids[1], "state": "judging", "among": "all", "wish": "Alle Artikel"},
            **{"progress": {"step": "looking", "done": 120, "total": 480}, "automatic": False},
            created_at=now - timedelta(minutes=3),
        ),
        LlmJob(
            **{"source_id": ids[3], "state": "paused", "kind": "recompute", "records": 40},
            **{"reason": "no_profile", "created_at": now - timedelta(minutes=30)},
        ),
    ]
    with database.write() as session:
        session.add_all(rows)
    search: dict[str, Any] = {"state": "running", "found": 1284, "worker_id": 1}
    search |= {"finished_at": None, "created_at": now - timedelta(minutes=12)}
    add_discovery(database, clock, ids[0], **search)
    run_id = add_run(database, clock, ids[2], title=LONG, state="active", finished_at=None)
    begun: dict[str, Any] = {"state": "reading", "run_id": run_id, "finished_at": None}
    add_update(database, clock, ids[2], **begun)
    failed: dict[str, Any] = {"state": "failed", "error_code": "timeout"}
    add_discovery(database, clock, ids[4], **failed, created_at=now - timedelta(days=1))
    add_records(database, clock, ids[3], [article(n).url for n in range(30)])
    with database.write() as session:
        # The readings belong to sources, as they always do.
        for one, source_id in ((3, ids[4]), (2, ids[3])):
            session.execute(update(Run).where(Run.id == one).values(source_id=source_id))
    sources_of(app).decide_node(ids[2], "school.example/articles/", "", True)
    chat_id = chats_of(app).create(1, ids[0])
    add_message(app, chat_id, "user", "Suche die Seite der Schule nach Artikeln ab.")
    add_message(app, chat_id, "assistant", "Ich suche jetzt nach Seiten.")
    set_chat(app, chat_id, state="idle", title="Artikel der Schule am See")
    with served(app) as origin:
        yield origin


def fits(page: Page, inside: str) -> None:
    """Nothing in there is cut off or sticks out; only a name may end in dots."""
    bad = page.evaluate(
        """(inside) => [...document.querySelectorAll(inside)].flatMap((box) => {
          const outer = box.getBoundingClientRect();
          return [...box.querySelectorAll("*")].filter((one) => {
            const own = one.getBoundingClientRect();
            if (!own.width || one.closest(".visually-hidden, .job-begun, thead")) return false;
            if (own.right > outer.right + 1 || own.left < outer.left - 1) return true;
            const dots = getComputedStyle(one).textOverflow === "ellipsis";
            return !dots && one.scrollWidth > one.clientWidth + 1 && one.clientWidth > 0
              && getComputedStyle(one).display !== "inline";
          }).map((one) => `${one.tagName} ${one.id} ${one.className} ${one.textContent.trim()}`);
        })""",
        inside,
    )
    assert bad == []


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("size", SIZES)
def test_the_rows_fit_everywhere(
    chromium: Browser, busy: str, app: FastAPI, size: tuple[int, int], language: Language
) -> None:
    width, height = size
    with browsing(chromium, language, width) as page:
        page.set_viewport_size({"width": width, "height": height})
        enter(page, app, busy)
        for name, path, inside in (
            ("start", "/", "#running"),
            ("jobs", "/jobs", ".jobs"),
            ("job", "/jobs?run=3", ".jobs, .errors, .counts"),
            ("pages", "/jobs?view=pages", ".jobs"),
            ("source-pages", "/sources/1", "#head-jobs"),
            ("source-jobs", "/sources/5/runs", ".jobs"),
            ("source-update", "/sources/3", "#head-jobs"),
            ("settings", "/sources/1/settings", "#workers"),
            ("chat", "/chats/1", "main"),
        ):
            page.goto(busy + path)
            look(page, f"jobs-{name}")
            if name != "chat":
                fits(page, inside)
        page.goto(f"{busy}/jobs")
        page.locator("#job-search-1-workers-summary").click()
        look(page, "jobs-workers")
        page.goto(f"{busy}/chats")
        page.locator("main form[action='/chats/1/remove'] button").click()
        expect(page.locator("#confirm-box")).to_be_checked()
        look(page, "jobs-chat-remove")


def test_a_search_is_stopped_on_the_start_page(chromium: Browser, busy: str, app: FastAPI) -> None:
    """What the owner could not do: one click, at once, and on the same page."""
    with browsing(chromium, "de") as page:
        enter(page, app, busy)
        page.goto(busy)
        page.evaluate("window.sameVisit = true")
        page.locator("#job-search-1-stop").click()
        expect(page.locator("#job-search-1")).to_have_count(0)
        page.locator("#job-reading-3-pause").click()
        expect(page.locator("#job-reading-3 .pill")).to_have_text("Angehalten")
        page.locator("#job-reading-3-resume").click()
        expect(page.locator("#job-reading-3 .pill")).not_to_have_text("Angehalten")
        assert page.evaluate("window.sameVisit")

        # What costs something asks first, in a window over the page.
        page.locator("#job-reading-3-stop").click()
        look(page, "jobs-stop")
        page.locator("#confirm-yes").click()
        expect(page.locator("#job-reading-3")).to_have_count(0)
        page.locator("#stop-all").click()
        look(page, "jobs-stop-all")
        page.locator("#confirm-yes").click()
        expect(page.locator("#running")).to_have_count(0)
        assert app.state.jobs.list(is_open=True).total == 0


def test_a_button_that_comes_too_late(chromium: Browser, busy: str, app: FastAPI) -> None:
    with browsing(chromium, "de") as page:
        enter(page, app, busy)
        page.goto(busy)
        app.state.jobs.stop("search", 1)
        page.locator("#job-search-1-stop").click()
        expect(page.locator("#job-over")).to_be_visible()
        look(page, "jobs-over")


def test_the_workers_are_chosen_at_the_job(chromium: Browser, busy: str, app: FastAPI) -> None:
    with browsing(chromium, "de") as page:
        enter(page, app, busy)
        page.goto(f"{busy}/jobs")
        page.locator("#job-search-1-workers-summary").click()
        page.locator("#job-search-1-worker-some").check()
        page.locator("#job-search-1-worker-2").check()
        with page.expect_response(lambda one: "/jobs/live" in one.url):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#job-search-1-worker-2")).to_be_checked()  # a refresh keeps it
        page.locator("#job-search-1-workers-save").click()
        page.wait_for_url(f"{busy}/jobs")
        assert sources_of(app).workers_of(1) == frozenset({2})


@pytest.mark.parametrize("ticked", [True, False])
@pytest.mark.parametrize("script", [True, False])
def test_a_chat_is_deleted_with_what_runs(
    chromium: Browser, busy: str, app: FastAPI, ticked: bool, script: bool
) -> None:
    with browsing(chromium, "de", java_script_enabled=script) as page:
        enter(page, app, busy)
        page.goto(f"{busy}/chats/1" if ticked else f"{busy}/chats")
        if ticked:
            page.locator("#chat-menu-summary").click()
        place = "#chat-column" if ticked else "main"
        page.locator(f"{place} form[action='/chats/1/remove'] button").click()
        box = page.locator("#confirm-box")
        expect(box).to_be_checked()
        expect(page.locator("#confirm-choice" if script else ".confirm-choice")).to_contain_text(
            "Laufende Vorgänge auch stoppen"
        )
        if not ticked:
            box.uncheck()
        page.locator("#confirm-yes" if script else "main button.danger").click()
        page.wait_for_url(f"{busy}/chats")
        assert app.state.jobs.get("search", 1).state == ("cancelled" if ticked else "running")


def test_jobs_that_are_over_are_deleted(chromium: Browser, busy: str, app: FastAPI) -> None:
    for _ in range(3):
        app.state.queue.cancel(app.state.queue.create_run("Alt", ["https://a.example/"], OPTIONS))
    with browsing(chromium, "de") as page:
        enter(page, app, busy)
        page.goto(f"{busy}/jobs")
        page.evaluate("window.sameVisit = true")
        buttons = page.locator(".job-remove button")
        ids = [one.get_attribute("id") for one in buttons.all()]
        assert len(ids) == 5
        # The next one has the focus, so a keyboard goes on from there.
        # Each one asks first, and a "no" leaves the focus at the button.
        page.locator(f"#{ids[0]}").press("Enter")
        expect(page.locator("#confirm-title")).to_contain_text("löschen?")
        expect(page.locator("dialog[open]")).to_contain_text("Nur der Eintrag verschwindet")
        page.keyboard.press("Escape")
        expect(page.locator(f"#{ids[0]}")).to_be_focused()
        page.locator(f"#{ids[0]}").press("Enter")
        page.locator("#confirm-yes").press("Enter")
        expect(buttons).to_have_count(4)
        expect(page.locator(f"#{ids[1]}")).to_be_focused()
        page.locator(f"#{ids[4]}").press("Enter")
        page.locator("#confirm-yes").press("Enter")
        expect(buttons).to_have_count(3)
        expect(page.locator(f"#{ids[3]}")).to_be_focused()
        assert page.evaluate("window.sameVisit")

        page.locator("#remove-ended").click()
        look(page, "jobs-remove-ended")
        expect(page.locator("#confirm-title")).to_have_text("3 beendete Vorgänge löschen?")
        page.locator("#confirm-yes").click()
        expect(buttons).to_have_count(0)
        expect(page.locator("#remove-ended")).to_have_count(0)
        assert app.state.jobs.list(is_open=False).total == 0
        page.locator("#stop-all").click()
        page.locator("#confirm-yes").click()
        expect(page.locator("#stop-all")).to_have_count(0)
        page.locator("#remove-ended").click()
        page.locator("#confirm-yes").click()
        expect(buttons).to_have_count(0)  # on the new page; the link was on the old one, too
        expect(page.locator("#to-pages")).to_be_visible()
        look(page, "jobs-empty")
        assert app.state.jobs.list().total == 0


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("size", [(1440, 900), (1920, 1080)])
def test_what_deletes_is_in_sight_while_much_runs(
    chromium: Browser, busy: str, app: FastAPI, size: tuple[int, int], language: Language
) -> None:
    """The owner did not want to open each job to delete it, nor to look for the way."""
    names = ("Klexikon", "Serlo", "Planet Schule", "Umwelt im Unterricht", LONG, "Lehrer-Online")
    for name in names * 2:
        app.state.queue.cancel(app.state.queue.create_run(name, ["https://a.example/"], OPTIONS))
    for name in names:
        app.state.queue.create_run(name, ["https://a.example/1", "https://a.example/2"], OPTIONS)
    width, height = size
    with browsing(chromium, language, width) as page:
        page.set_viewport_size({"width": width, "height": height})
        enter(page, app, busy)
        page.goto(f"{busy}/jobs")
        look(page, "jobs-sight")
        fits(page, ".jobs")
        assert app.state.jobs.list(is_open=True).total >= 9
        seen = page.evaluate(
            """() => [...document.querySelectorAll(".job-remove button, #remove-ended")]
              .filter((one) => {
                const { left, right, top, bottom } = one.getBoundingClientRect();
                return document.elementFromPoint((left + right) / 2, top + 2) === one
                  && document.elementFromPoint((left + right) / 2, bottom - 2) === one;
              }).map((one) => one.id)"""
        )
        assert "remove-ended" in seen
        assert len(seen) > 3
        # The rows of what runs can be reached in their own box.
        assert page.locator(".job-stop button").count() >= 5


def test_the_jobs_without_a_script(chromium: Browser, busy: str, app: FastAPI) -> None:
    with browsing(chromium, "de", java_script_enabled=False) as page:
        enter(page, app, busy)
        page.goto(busy)
        page.locator("#job-search-1-stop").click()
        expect(page.locator("#job-search-1")).to_have_count(0)
        assert page.url == f"{busy}/"
        page.goto(f"{busy}/jobs")
        page.locator("#job-reading-3-stop").click()
        page.locator("main button.danger").click()
        expect(page.locator("#job-reading-3 .pill")).to_have_text("Gestoppt")
        page.locator("#job-update-1-workers-summary").click()
        page.locator("#job-update-1-worker-some").check()
        page.locator("#job-update-1-worker-1").check()
        page.locator("#job-update-1-workers-save").click()
        assert page.url == f"{busy}/jobs"
        assert sources_of(app).workers_of(3) == frozenset({1})
        page.locator("#stop-all").click()
        page.locator("main button.danger").click()
        expect(page.locator("#stop-all")).to_have_count(0)
        page.locator("#job-reading-3-remove").click()
        expect(page.locator("main")).to_contain_text("Nur der Eintrag")
        page.locator("main button.danger").click()
        expect(page.locator("#job-reading-3")).to_have_count(0)
        page.locator("#remove-ended").click()
        expect(page.locator("main")).to_contain_text("Gelesene Seiten bleiben")
        page.locator("main button.danger").click()
        assert page.url == f"{busy}/jobs"
        assert app.state.jobs.list().total == 0


def test_a_row_in_a_narrow_column(chromium: Browser, busy: str, app: FastAPI) -> None:
    """Beside a chat it has 400 px, whatever the width of the window."""
    with browsing(chromium, "de", 1920) as page:
        enter(page, app, busy)
        page.goto(f"{busy}/jobs")
        for width in (400, 320):
            page.evaluate(
                "(w) => { document.querySelector('.jobs').parentElement.style.width = w + 'px' }",
                width,
            )
            fits(page, ".jobs")
            look(page, f"jobs-column-{width}")

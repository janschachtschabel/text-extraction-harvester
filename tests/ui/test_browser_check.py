"""The check report in a real browser: what the page shows is what the file holds, on a phone too,
and all of it works without a script."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, Page, expect

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from ui.source_data import SITE, add_records, add_website, compute
from ui.test_browser import browsing, chromium, clock, enter, look, served

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser


@pytest.fixture
def site(app: FastAPI, database: Database, clock: Clock) -> Iterator[tuple[str, int]]:
    """A source with three pages that were read; its origin and its id."""
    app.state.accounts.complete_setup("jan", "correct horse", None)
    source_id = add_website(app, database, name="Waldschule am langen See in Oberhausen")
    add_records(database, clock, source_id, [f"{SITE}articles/{n}" for n in (1, 2, 3)])
    compute(app)
    with served(app) as origin:
        yield origin, source_id


def downloaded(page: Page) -> Any:
    with page.expect_download() as waiting:
        page.click("#download")
    path = waiting.value.path()
    assert waiting.value.suggested_filename.startswith("harvester-check-")
    return json.loads(Path(path).read_text("utf-8"))


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("width", [320, 390, 1440])
def test_the_report(
    chromium: Browser, app: FastAPI, site: tuple[str, int], language: Language, width: int
) -> None:
    origin, source_id = site
    with browsing(chromium, language, width) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/statistics")
        page.click("#to-check")
        expect(page.locator("#source")).to_have_value(str(source_id))
        look(page, "check")

        page.fill("#results", "viele")
        page.click("#show")
        expect(page.locator("#results")).to_have_attribute("aria-invalid", "true")
        look(page, "check-refused")

        page.fill("#results", "10")
        page.fill("#estimate", "0,05")
        page.click("#show")
        shown = page.locator("pre")
        expect(shown).to_be_visible()
        look(page, "check-report")
        report = json.loads(shown.inner_text())
        assert report["seen_by_a_person"]["results"] == 10
        assert downloaded(page) == report


def test_without_a_script(chromium: Browser, app: FastAPI, site: tuple[str, int]) -> None:
    origin, source_id = site
    with browsing(chromium, "de", 390, java_script_enabled=False) as page:
        enter(page, app, origin)
        page.goto(f"{origin}/statistics/check?source={source_id}")
        page.click("#show")
        assert downloaded(page) == json.loads(page.locator("pre").inner_text())

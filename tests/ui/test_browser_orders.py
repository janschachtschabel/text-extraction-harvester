"""Orders in a real Chromium: from a file with addresses to a folder with texts in four steps, and
the way from an order to a source."""

import io
import re
import zipfile
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from fakes.worker import FakeWorker, done
from harvester.accounts.service import Language
from ui.test_browser import (
    PASSWORD,
    browsing,
    chromium,
    connect,
    log_in,
    look,
    port,
    set_up,
)

__all__ = ["chromium", "port"]

pytestmark = pytest.mark.browser

TITLES = ("Brüche kürzen", "Zellen unter dem Mikroskop", "Die Französische Revolution")


@pytest.fixture
def table(tmp_path: Path) -> Path:
    path = tmp_path / "Leseliste Klasse 7.csv"
    lines = "".join(f"{one};https://a.example/{n}\n" for n, one in enumerate(TITLES, 1))
    path.write_text(f"Titel;Adresse\n{lines}", "utf-8")
    return path


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize(("ending", "words"), [("md", "## Mehr"), ("txt", "Mehr")])
def test_four_steps_from_a_file_to_the_texts(
    chromium: Browser, port: str, table: Path, script: bool, ending: str, words: str
) -> None:
    """A click, the file, "Lesen", and the download. No model is connected."""
    origin = f"http://127.0.0.1:{port}"
    with FakeWorker() as worker:
        for n, title in enumerate(TITLES, 1):
            text = f"# {title}\n\n## Mehr\n\nEin **wichtiger** Satz."
            if ending == "txt":
                text = f"{title}\n\nMehr\n\nEin wichtiger Satz."  # as a worker answers
            worker.outcomes[f"https://a.example/{n}"] = [done(title=title, content=text)]
        with browsing(chromium, "de") as page:
            set_up(page, origin)
            connect(page, origin, worker)
        with browsing(chromium, "de", java_script_enabled=script) as page:
            page.goto(origin)
            log_in(page, "jan", PASSWORD)

            page.click("#door-order")
            page.set_input_files("#file", table)
            if ending == "txt":
                page.click("label[for=format-text]")
            page.get_by_role("button", name="Lesen", exact=True).click()

            expect(page.locator("h1")).to_have_text("Leseliste Klasse 7")
            # The page goes on by itself, also without a script.
            expect(page.locator("#get-zip")).to_be_visible()
            if not script:
                page.wait_for_timeout(1000)  # the last one of three comes at once
                page.reload()
            expect(page.locator(".figures")).to_contain_text("Gelesen3")
            with page.expect_download() as download:
                page.click("#get-zip")
            name = download.value.suggested_filename
            assert re.fullmatch(r"leseliste-klasse-7.*\.zip", name), name
            archive = zipfile.ZipFile(io.BytesIO(download.value.path().read_bytes()))
            texts = [one for one in archive.namelist() if one.endswith(f".{ending}")]
            assert len(texts) == 3
            text = archive.read(sorted(texts)[0]).decode()
            assert words in text
            assert ("**" in text) == (ending == "md")
            asked = {one["format"] for one in worker.batches}
            assert asked == {"markdown" if ending == "md" else "text"}


@pytest.mark.parametrize(("width", "language"), [(1440, "de"), (390, "de"), (1440, "en")])
def test_an_order_and_the_way_to_a_source(
    chromium: Browser, port: str, table: Path, language: Language, width: int
) -> None:
    origin = f"http://127.0.0.1:{port}"
    with FakeWorker() as worker, browsing(chromium, language, width) as page:
        for n, title in enumerate(TITLES, 1):
            worker.outcomes[f"https://a.example/{n}"] = [done(title=title)]
        set_up(page, origin)
        connect(page, origin, worker)
        page.goto(origin)
        if width < 720:
            page.locator(".menu > summary").click()
        page.click("nav a[href='/orders']")
        look(page, "orders-empty")
        page.click("main a[href='/orders/new']")
        look(page, "order-new")
        page.set_input_files("#file", table)
        page.click("#order-submit")
        expect(page.locator("#to-keep")).to_be_visible()  # it is over
        look(page, "order-results")

        page.goto(f"{origin}/orders")
        look(page, "orders")
        page.goto(f"{origin}/sources")
        expect(page.locator("main")).not_to_contain_text("Leseliste")

        page.goto(f"{origin}/sources/1")
        page.click("#to-keep")
        page.click("label[for=every-yearly]")
        look(page, "order-keep")
        page.click("#keep-submit")
        page.goto(f"{origin}/sources")
        expect(page.locator("main")).to_contain_text("Leseliste Klasse 7")
        page.goto(f"{origin}/orders")
        expect(page.locator("main")).not_to_contain_text("Leseliste")
        page.goto(f"{origin}/sources/1/settings")
        look(page, "source-settings")


def test_doubtful_columns_are_asked(chromium: Browser, port: str, tmp_path: Path) -> None:
    """Which column holds the addresses is asked only when nobody can know."""
    path = tmp_path / "frage.csv"
    path.write_text("a;b\nhttps://a.example/1;https://b.example/1\n", "utf-8")
    origin = f"http://127.0.0.1:{port}"
    with browsing(chromium, "de", 390) as page:
        set_up(page, origin)
        page.goto(f"{origin}/orders/new")
        page.set_input_files("#file", path)
        page.click("#order-submit")
        look(page, "order-columns")
        page.locator("main form button").first.click()
        expect(page.locator("h1")).to_have_text("frage")

"""The rules of a source in a real browser: from the choice in the metadata to the words."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, expect
from sqlalchemy import update

from conftest import Clock
from fakes import websites
from fakes.llm import FakeLlm
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.records.models import Record
from harvester.sources.service import SourceMetadata
from rules.setting import assigning, meaning
from ui.conftest import PASSWORD
from ui.judging import connect
from ui.source_data import add_list, add_run, compute, sources_of
from ui.test_browser import browsing, chromium, clock, enter, look, served
from ui.test_browser_frame import resize
from ui.test_rules import finish, has_read

__all__ = ["chromium", "clock"]
pytestmark = pytest.mark.browser
PAGES = websites.many_materials(40)


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def portal(app: FastAPI, fast_hashing: None) -> Iterator[tuple[str, int]]:
    app.state.accounts.complete_setup("jan", PASSWORD, None)
    source_id = add_list(app, PAGES, "Materialkiste")
    templates = {one.builtin_key: one.id for one in app.state.metadata.list_sets()}
    metadata = SourceMetadata(templates["wlo_base"])
    sources_of(app).change_metadata(source_id, metadata, 1)
    with served(app) as origin:
        yield origin, source_id


@pytest.mark.parametrize(
    ("size", "language"),
    [
        *(((1920, 1080), "de"), ((1920, 1080), "en"), ((1440, 900), "de"), ((390, 844), "de")),
    ],
)
def test_from_the_choice_to_the_words(
    chromium: Browser,
    app: FastAPI,
    database: Database,
    clock: Clock,
    portal: tuple[str, int],
    llm: FakeLlm,
    size: tuple[int, int],
    language: Language,
) -> None:
    origin, source_id = portal
    app.state.accounts.set_language(1, language)
    app.state.llm_profiles.use_for(connect(app, llm), "metadata")
    rules = f"{origin}/sources/{source_id}/rules"
    with browsing(chromium, language, size[0]) as page:
        resize(page, *size)
        enter(page, app, origin)
        page.goto(f"{origin}/sources/{source_id}/metadata")
        expect(page.locator("#llm")).to_be_hidden()
        page.check("#way-rules")
        expect(page.locator("#llm")).to_be_visible()
        expect(page.locator("#llm")).not_to_be_checked()
        expect(page.locator("#llm_cap")).to_be_hidden()
        look(page, "rules-1-choice")
        page.click("#metadata-save")
        expect(page).to_have_url(rules)
        look(page, "rules-2-begin")

        author = 'th:-soup-contains("Autor:in") + td'
        subject = 'th:-soup-contains("Fach"):not(:-soup-contains("Fachbereich")) + td a'
        fields = {
            "de": ("Titel", "Fach", "Autor:in / Urheber:in"),
            "en": ("Title", "Subject", "Author / Creator"),
        }
        assigning(llm, dict(zip(fields[language], ("h1", subject, author), strict=True)))
        page.click("#look")
        expect(page.locator("#places-progress")).to_be_visible()
        look(page, "rules-3-reading")
        finish(app, PAGES)
        expect(page.locator("#places-draft")).to_be_visible()  # the page has seen it by itself
        expect(page.locator("#places .notice-warn")).to_have_count(0)  # the AI has answered
        look(page, "rules-4-places")

        # Another place: what is there shows at once.
        page.locator("#other-places > summary").click()
        kind = page.locator("[id='place/ccm:oeh_lrt']")
        kind.select_option(
            index=next(
                number
                for number, one in enumerate(kind.locator("option").all_text_contents())
                if one.startswith("Materialart: ")
            )
        )
        row = page.locator(".rule-row").filter(has=kind)
        expect(row.locator(".rule-samples")).to_contain_text("Video")
        page.click("#places-save")
        expect(page.locator("#start-submit")).to_be_visible()  # the last step
        look(page, "rules-5-start")

        has_read(app, database, clock, source_id, PAGES)
        rules_then = {
            key: dict(one) for key, one in sources_of(app).get(source_id).selectors.items()
        }
        used = {"selectors": rules_then, "selector_keys": {key: key for key in rules_then}}
        run_id = add_run(database, clock, source_id, options={"format": "markdown"} | used)
        with database.write() as session:
            session.execute(update(Record).values(run_id=run_id))
        page.goto(f"{rules}#words")
        expect(page.locator("#read-again")).to_have_count(0)
        look(page, "rules-6-words")
        names = {"de": ("Mathematik", "Biologie"), "en": ("Mathematics", "Biology")}[language]
        meaning(llm, {"Mathe LK": names[0], "Powi": None})
        page.click("#ask-words")
        expect(page.locator("#words-progress")).to_be_visible()
        finish(app, PAGES)
        expect(page.locator("#words-draft")).to_be_visible()
        look(page, "rules-7-suggested")
        page.click("#words-save")
        compute(app)
        page.goto(rules)
        look(page, "rules-8-decided")
        page.goto(origin)
        expect(page.locator(f"a[href='/sources/{source_id}/rules#words']")).to_be_visible()
        look(page, "rules-9-start")

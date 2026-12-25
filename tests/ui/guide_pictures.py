"""Make the pictures of the user guide from the real pages, with made-up data:

    PYTHONPATH=tests uv run python -m ui.guide_pictures

It is no test and does not run in CI. Run it before a release, look at the pictures and commit
them. ``HARVESTER_CHROMIUM`` names another Chromium than the one Playwright installs.
"""

import base64
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from fastapi import FastAPI
from playwright.sync_api import Browser, Page, sync_playwright
from sqlalchemy import update

from conftest import Clock
from harvester.accounts.service import Language
from harvester.app import create_public_app
from harvester.db import Database, create_db_engine, migrate, utcnow
from harvester.llm.models import LlmUsage
from harvester.llm.profiles import CheckResult as LlmCheck
from harvester.llm.profiles import ProfileData
from harvester.logging import configure_logging
from harvester.queue.models import Task
from harvester.records.models import Record
from harvester.secrets import SecretBox
from harvester.settings import Settings
from harvester.sources.service import FoundPage, SourceDraft
from harvester.workers.service import CheckResult
from queue_tools import OPTIONS
from ui.queue_data import info, queue_of, workers_of
from ui.source_data import add_discovery, add_records, add_update, compute, page_ids, sources_of
from ui.test_browser import served
from ui.test_updates import updates_of

FOLDER: Final = Path(__file__).parents[2] / "docs" / "user-guide" / "images"
WIDTH: Final = 1200
QUALITY: Final = 70
MOST_BYTES: Final = 80 * 1024
NAME: Final = "Kim"
PASSWORD: Final = "only for the pictures"  # noqa: S105


@dataclass(frozen=True)
class Words:
    """What is made up, in one language."""

    site: str
    host: str
    folders: Mapping[str, Sequence[str]]  # with the titles of their pages
    other: str
    third: str
    undecided: str


WORDS: Final[Mapping[Language, Words]] = {
    "en": Words(
        site="Garden School",
        host="https://garden.example/",
        folders={
            "recipes": ["Tomato soup", "Pumpkin bread", "Herb butter", "Apple cake"],
            "tips": ["Compost for beginners", "Watering in summer", "Which soil for herbs?"],
            "news": ["Summer party", "New beds", "Open day"],
            "club": ["Our team", "Join us"],
        },
        other="Physics Club",
        third="Town Library",
        undecided="Experiment",
    ),
    "de": Words(
        site="Gartenschule",
        host="https://garten.example/",
        folders={
            "rezepte": ["Tomatensuppe", "Kürbisbrot", "Kräuterbutter", "Apfelkuchen"],
            "tipps": ["Kompost für Anfänger", "Gießen im Sommer", "Welche Erde für Kräuter?"],
            "neues": ["Sommerfest", "Neue Beete", "Tag der offenen Tür"],
            "verein": ["Unser Team", "Mitmachen"],
        },
        other="Physik-AG",
        third="Stadtbücherei",
        undecided="Versuch",
    ),
}


def add_worker(app: FastAPI, database: Database, clock: Clock, title: str) -> None:
    """One that has read for ten minutes."""
    workers = workers_of(app)
    worker = workers.add("Worker 1", "https://extract.example", "k" * 20)
    found = info(role="user", transcribe=True)
    workers.record_check(worker.id, CheckResult(info=found, address="203.0.113.7"))
    pages = [f"https://library.example/{number}" for number in range(640)]
    run_id = queue_of(app).create_run(title, pages, OPTIONS)
    ended = clock() - timedelta(minutes=9)
    done = {"state": "done", "worker_id": worker.id, "attempts": 1, "mode_used": "fast"}
    done |= {"sent_at": ended - timedelta(seconds=2), "finished_at": ended}
    with database.write() as session:
        tasks = Task.run_id == run_id
        session.execute(update(Task).where(tasks).values(**done))
        session.execute(
            update(Task).where(tasks, Task.id > 628).values(state="sent", finished_at=None)
        )


def add_model(app: FastAPI, database: Database, clock: Clock) -> None:
    """The model of a new connection, tested, with some use."""
    profiles = app.state.llm_profiles
    profile = profiles.create(ProfileData("OpenAI"), "sk-made-up")
    checked = LlmCheck(mode="schema", seconds=1.2, tools="native")
    profiles.record_check(profile.id, checked, profiles.get(profile.id))
    used = {"tokens_input": 412_000, "tokens_cached": 0, "tokens_output": 38_000}
    with database.write() as session:
        cost = Decimal("0.06")
        session.add(LlmUsage(profile_id=profile.id, purpose="chat", at=clock(), cost=cost, **used))


def add_garden(app: FastAPI, words: Words) -> int:
    """A website whose pages wait to be chosen; the first two folders are ticked."""
    sources, folders = sources_of(app), list(words.folders)
    draft = SourceDraft("website", name=words.site, start_url=words.host, preview="none")
    source_id = sources.create(draft, 1)
    pages = [FoundPage(words.host, "link", words.site)]
    for folder, titles in words.folders.items():
        pages += [
            FoundPage(f"{words.host}{folder}/{number}", "sitemap:sitemap.xml", title)
            for number, title in enumerate(titles, 1)
        ]
    with app.state.database.write() as session:
        sources.add_found(session, source_id, pages)
    for folder in folders[:2]:
        sources.decide_node(source_id, f"{words.host.split('/')[2]}/{folder}/", "", True)
    return source_id


def read_garden(app: FastAPI, clock: Clock, source_id: int, words: Words) -> None:
    """Read what is ticked."""
    database = app.state.database
    titles = {
        f"{words.host}{folder}/{number}": title
        for folder in list(words.folders)[:2]
        for number, title in enumerate(words.folders[folder], 1)
    }
    add_records(database, clock, source_id, titles)
    ids = page_ids(database, source_id)
    with database.write() as session:
        for number, (url, title) in enumerate(titles.items()):
            values: dict[str, Any] = {"title": title, "word_count": 240 + number * 73}
            values |= {"warnings": [], "page_data": {"description": title}}
            session.execute(update(Record).where(Record.page_id == ids[url]).values(**values))
    compute(app)


def add_others(app: FastAPI, clock: Clock, words: Words) -> None:
    """Two more sources: one was updated and has new pages, one is updated tomorrow."""
    database, sources = app.state.database, sources_of(app)
    for number, name in enumerate((words.other, words.third)):
        host = f"https://site{number}.example/"
        source_id = sources.create(SourceDraft("website", name=name, start_url=host), 1)
        pages = [
            FoundPage(f"{host}a/{one}", "link", f"{words.undecided} {one}") for one in range(9)
        ]
        with database.write() as session:
            sources.add_found(session, source_id, pages, decision="selected")
        add_records(database, clock, source_id, [one.url for one in pages])
        add_discovery(database, clock, source_id)
        counts = {"new": 3 + number, "changed": 2, "gone": 1 - number}
        add_update(database, clock, source_id, counts=counts)
        updates_of(app).set_schedule(source_id, "daily", f"0{5 + number}:00", None, 1)
    compute(app)
    clock.advance(seconds=1)  # what is found after an update asks for a decision
    with database.write() as session:
        news = [FoundPage(f"{host}b/{one}", "link", f"{words.undecided} {one}") for one in range(4)]
        sources.add_found(session, source_id, news)


class Camera:
    def __init__(self, page: Page, origin: str, folder: Path) -> None:
        self.page = page
        self._origin = origin
        self._folder = folder
        self._session = page.context.new_cdp_session(page)

    def take(self, name: str, path: str, first: str, last: str | None = None) -> None:
        """From the top of ``first`` to the end of ``last``, two selectors, over the whole
        width."""
        self.page.goto(self._origin + path)
        self.page.evaluate("document.fonts.ready")
        upper = self.page.locator(first).first.bounding_box()
        lower = self.page.locator(last or first).first.bounding_box()
        assert upper, name
        assert lower, name
        top = max(upper["y"] - 16, 0)
        clip = {"x": 0, "y": top, "width": WIDTH, "scale": 1}
        clip["height"] = round(lower["y"] + lower["height"] + 16 - top)
        options = {"format": "webp", "quality": QUALITY, "captureBeyondViewport": True}
        taken = self._session.send("Page.captureScreenshot", {**options, "clip": clip})
        data = base64.b64decode(taken["data"])
        assert len(data) <= MOST_BYTES, f"{name} has {len(data)} bytes"
        (self._folder / f"{name}.webp").write_bytes(data)
        print(f"{self._folder.name}/{name}.webp: {len(data) // 1024} KB")


def take_all(browser: Browser, language: Language, data_dir: Path) -> None:
    words, clock = WORDS[language], Clock()
    clock.time = utcnow()  # the browser has no other clock
    engine = create_db_engine(data_dir / "harvester.db")
    migrate(engine)
    database = Database(engine)
    settings = Settings(data_dir=data_dir)
    app = create_public_app(settings, database, SecretBox.open(data_dir), now=clock)
    folder = FOLDER / language
    folder.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(locale=language, viewport={"width": WIDTH, "height": 900})
    with served(app) as origin:
        camera = Camera(context.new_page(), origin, folder)
        camera.take("first-account", "/setup", "header", "main")

        token = app.state.accounts.complete_setup(NAME, PASSWORD, None)
        app.state.accounts.set_language(1, language)
        context.add_cookies([{"name": "harvester_session", "value": token, "url": origin}])
        source_id = add_garden(app, words)
        add_worker(app, database, clock, words.third)
        camera.take("tree", f"/sources/{source_id}", "main h1", "#pages")
        camera.take("worker", "/workers", "#worker-1")
        read_garden(app, clock, source_id, words)
        camera.take("results", f"/sources/{source_id}/results", "#files", "#records")
        add_model(app, database, clock)
        camera.take("ai", "/llm", "#llm-1")
        add_others(app, clock, words)
        camera.take("start", "/", "main h1", ".tiles")
    context.close()
    engine.dispose()


def main() -> None:
    configure_logging("ERROR", "text")
    with sync_playwright() as playwright:
        path = os.environ.get("HARVESTER_CHROMIUM") or None
        browser = playwright.chromium.launch(executable_path=path)
        for language in WORDS:
            with tempfile.TemporaryDirectory() as folder:
                take_all(browser, language, Path(folder))
        browser.close()


if __name__ == "__main__":
    main()

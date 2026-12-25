"""The pictures on the pages of a source, their own address, and their setting."""

import re
from collections.abc import Callable
from typing import Any, Final

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from starlette.testclient import TestClient

from fakes.worker import PICTURE
from harvester.accounts.service import AccountService
from harvester.db import Database
from harvester.metadata.engine import role_of
from harvester.previews.models import Preview
from harvester.previews.paths import path_of
from harvester.previews.runner import PreviewRunner
from harvester.previews.service import PreviewService, want_preview
from harvester.records.models import Record
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceMetadata
from harvester.ui.templating import size_text
from harvester.workers.client import ExtractOptions
from harvester.workers.service import CheckResult
from ui.conftest import MakeApp, browse, text_of
from ui.queue_data import info, workers_of
from ui.source_data import HTMX, PAGES, SITE, add_records, add_website, sources_of


def previews_of(app: FastAPI) -> PreviewService:
    service = app.state.previews
    assert isinstance(service, PreviewService)
    return service


def add_pictures(
    app: FastAPI,
    database: Database,
    clock: Callable[[], Any],
    source_id: int,
    *,
    count: int = 3,
    taken: int = 2,
) -> list[str]:
    """Records of a source, of which the first ones have a picture; returns their addresses."""
    add_records(database, clock, source_id, [one.url for one in PAGES[:count]])
    with database.write() as session:
        session.execute(update(Page).values(decision="selected"))
        for record_id in session.scalars(select(Record.id).where(Record.source_id == source_id)):
            want_preview(session, record_id, clock())
    for shot in previews_of(app).waiting({}, taken)[:taken]:
        previews_of(app).keep(shot, PICTURE)
    runner = app.state.metadata_runner
    while runner._compute_some():
        pass
    with database.read() as session:
        tokens = session.scalars(select(Preview.token).order_by(Preview.record_id))
        return [path_of(token) for token in tokens]


@pytest.fixture
def source_id(app: FastAPI, anna: TestClient, database: Database) -> int:
    return add_website(app, database, preview="page_or_screenshot")


# The address


def test_everybody_sees_a_public_picture(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any], source_id: int
) -> None:
    there, _, waits = add_pictures(app, database, clock, source_id)
    for client in (anna, browse(app)):
        answer = client.get(there)
        assert (answer.status_code, answer.content) == (200, PICTURE)
        assert answer.headers["content-type"] == "image/webp"
        assert answer.headers["x-robots-tag"] == "noindex"
        assert answer.headers["cache-control"] == "public, max-age=86400"
        assert answer.headers["x-content-type-options"] == "nosniff"
        # So that a page elsewhere may show the picture of an export.
        assert answer.headers["cross-origin-resource-policy"] == "cross-origin"
    for path in (waits, path_of("0" * 32), "/previews/x.webp", "/previews/..%2Fsecret.key"):
        answer = browse(app).get(path)
        assert answer.status_code == 404
        assert answer.headers["cache-control"] == "no-store"


def test_a_picture_for_users_alone(
    app: FastAPI,
    accounts: AccountService,
    anna: TestClient,
    database: Database,
    clock: Callable[[], Any],
) -> None:
    source_id = add_website(app, database, preview_public=False)
    there, *_ = add_pictures(app, database, clock, source_id)

    answer = anna.get(there)
    assert (answer.status_code, answer.content) == (200, PICTURE)
    assert answer.headers["cache-control"] == "private, max-age=3600"
    assert answer.headers["cross-origin-resource-policy"] == "same-origin"
    unknown = browse(app).get(path_of("0" * 32))
    stranger = browse(app).get(there)
    assert stranger.status_code == unknown.status_code == 404
    # It does not say that there is one.
    assert stranger.text.replace(there, "") == unknown.text.replace(path_of("0" * 32), "")

    # Who has not chosen an own password yet sees nothing of the service.
    _, start = accounts.create_user("Ben", "user")
    ben = browse(app)
    ben.post("/login", data={"name": "Ben", "password": start})
    assert ben.get("/sources").headers["location"] == "/account"
    assert ben.get(there).status_code == 404


# The full address in an export


@pytest.mark.parametrize(
    ("domain", "headers", "address"),
    [
        ("harvester.example", {}, "https://harvester.example"),
        (None, {"host": "192.0.2.7:8090"}, "http://192.0.2.7:8090"),
        (None, {"host": "h.example", "x-forwarded-proto": "https"}, "https://h.example"),
        (None, {"host": "a/b"}, ""),
    ],
)
def test_the_address_in_a_file(
    make_app: MakeApp, domain: str | None, headers: dict[str, str], address: str, database: Database
) -> None:
    app = make_app(**({"domain": domain} if domain else {}))
    accounts = app.state.accounts
    anna = browse(app, token=accounts.complete_setup("Anna", "correct horse", None))
    source_id = add_website(app, database)
    host = headers.get("host", "testserver")
    answer = anna.post(
        f"/sources/{source_id}/files",
        data={"format": "json"},
        headers={"origin": f"http://{host}"} | headers,
    )
    if not address:
        assert answer.status_code in (303, 403)
        return
    assert answer.status_code == 303
    (export,) = app.state.exports.list_exports(source_id)
    assert export.options.base_url == address


# The settings


SETTINGS: Final = {
    **{"name": "School", "start_url": SITE, "scope": "path", "max_pages": "100", "depth": "2"},
    **{"format": "markdown", "mode": "auto", "pages_per_minute": "30", "pages_at_once": "2"},
}


def test_the_setting_of_a_source(
    app: FastAPI, anna: TestClient, database: Database, source_id: int
) -> None:
    path = f"/sources/{source_id}/settings"
    page = anna.get(path).text
    assert re.search(r'id="preview-page_or_screenshot"[^>]* checked', page)
    assert re.search(r'id="preview_public"[^>]* checked', page)
    assert len(re.findall(r'name="preview"', page)) == 4

    answer = anna.post(path, data=SETTINGS | {"preview": "none"})  # an empty box is not sent
    assert answer.status_code == 303
    source = sources_of(app).get(source_id)
    assert (source.preview, source.preview_public) == ("none", False)

    # A form without the fields, such as one from before the update, changes neither.
    assert anna.post(path, data=SETTINGS).status_code == 303
    assert sources_of(app).get(source_id).preview == "none"

    assert anna.post(path, data=SETTINGS | {"preview": "x"}).status_code == 422
    start = f"/sources/{source_id}/start"
    with database.write() as session:
        session.execute(update(Page).values(decision="selected"))
    assert 'id="preview-none"' in anna.get(start).text


# The list and the page of a record


def test_the_list_shows_the_pictures(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any], source_id: int
) -> None:
    first, second, _ = add_pictures(app, database, clock, source_id)
    image = "https://img.example/a.png?x=1&y=2"
    app.state.records.set_manual(2, "preview:url", image, 1)

    page = anna.get(f"/sources/{source_id}/results").text

    assert re.findall(r'<img[^>]* src="([^"]*)"', page) == [first]
    assert second not in page
    (link,) = re.findall(r'<a class="picture" id=[^>]*>', page)
    assert 'href="https://img.example/a.png?x=1&amp;y=2"' in link
    assert 'rel="noopener noreferrer"' in link
    assert 'referrerpolicy="no-referrer"' in link
    assert 'src="https://' not in page

    # In a column there is a word instead of the path.
    page = anna.get(f"/sources/{source_id}/results?column=preview:url").text
    assert ">/previews/" not in page
    assert "Screenshot of the page" in page


def test_a_set_without_an_image_shows_the_screenshots(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any]
) -> None:
    source_id = add_website(app, database, preview="screenshot")
    sets = app.state.metadata
    definition = sets.get_set(sources_of(app).get(source_id).metadata_set_id).definition
    fields = tuple(one for one in definition.fields if role_of(one) is None)
    set_id = sets.create(definition.model_copy(update={"fields": fields}), "Bare", "", 1)
    sources_of(app).change_metadata(source_id, SourceMetadata(set_id), 1)
    there, *_ = add_pictures(app, database, clock, source_id)
    page = anna.get(f"/sources/{source_id}/results").text
    assert there in re.findall(r'<img[^>]* src="([^"]*)"', page)


def test_a_list_without_pictures_leaves_no_room(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any]
) -> None:
    source_id = add_website(app, database)
    add_pictures(app, database, clock, source_id, taken=0)
    assert 'class="picture' not in anna.get(f"/sources/{source_id}/results").text


def test_the_record_shows_its_picture(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any], source_id: int
) -> None:
    there, *_ = add_pictures(app, database, clock, source_id)
    page = anna.get(f"/sources/{source_id}/results/1").text
    assert f'<img class="screenshot" src="{there}"' in page
    assert f">{there}<" not in page
    assert "Screenshot of the page" in page


# The card


def add_worker(app: FastAPI, *, browser: bool) -> None:
    worker = workers_of(app).add(f"One {browser}", f"https://{browser}.example".lower(), "k" * 20)
    result = CheckResult(info=info(browser=browser), address="203.0.113.7")
    workers_of(app).record_check(worker.id, result)


def card(client: TestClient, source_id: int) -> str:
    return text_of(client.get(f"/sources/{source_id}/previews", headers=HTMX).text)


def test_the_card_with_the_previews(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any], source_id: int
) -> None:
    add_pictures(app, database, clock, source_id)
    page = anna.get(f"/sources/{source_id}/results").text
    assert 'id="live-previews"' in page
    part = anna.get(f"/sources/{source_id}/previews", headers=HTMX).text
    assert "data-poll" in part
    text = text_of(part)
    assert "2 screenshots" in text
    assert size_text("en", 2 * len(PICTURE)) in text
    assert "1 page is waiting for one" in text
    assert text.count("There is no worker") == 1
    add_worker(app, browser=False)
    assert card(anna, source_id).count("No worker can open pages in a browser") == 1
    add_worker(app, browser=True)
    assert "worker" not in card(anna, source_id).lower()

    shot = previews_of(app).waiting({}, 1)[0]
    previews_of(app).fail(shot, "worker_unreachable", again=False)
    part = anna.get(f"/sources/{source_id}/previews", headers=HTMX).text
    assert "data-poll" not in part
    assert "It did not work for 1 page" in text_of(part)
    assert "A worker did not answer as expected." in text_of(part)

    answer = anna.post(f"/sources/{source_id}/previews/renew")
    assert answer.headers["location"] == f"/sources/{source_id}/results#previews"
    assert previews_of(app).counts(source_id).waiting == 1
    assert anna.get(f"/sources/{source_id}/previews").status_code == 303  # without htmx


def test_the_disk_is_full(
    app: FastAPI,
    anna: TestClient,
    database: Database,
    clock: Callable[[], Any],
    source_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_pictures(app, database, clock, source_id)
    monkeypatch.setattr(PreviewService, "is_disk_full", lambda _: True)
    assert "no space left" in card(anna, source_id)


def test_the_pictures_of_a_source_that_wants_none_any_more(
    app: FastAPI,
    anna: TestClient,
    database: Database,
    clock: Callable[[], Any],
    source_id: int,
) -> None:
    there, *_ = add_pictures(app, database, clock, source_id)
    with database.write() as session:
        session.execute(update(Source).values(preview="none"))
    text = card(anna, source_id)
    assert "Delete preview images" in text
    assert "Create missing preview images" not in text
    assert "waiting" not in text

    # The question, which without a script is a page of its own.
    path = f"/sources/{source_id}/previews/remove"
    part = anna.get(f"/sources/{source_id}/previews", headers=HTMX).text
    assert 'data-confirm-title="Delete 2 screenshots?"' in part
    asked = anna.post(path)
    assert asked.status_code == 200
    assert "Delete 2 screenshots?" in asked.text
    assert "files that you have already passed on" in text_of(asked.text)
    assert previews_of(app).counts(source_id).pictures == 2

    assert anna.post(path, data={"sure": "yes"}).status_code == 303
    assert previews_of(app).counts(source_id).pictures == 0
    assert anna.get(there).status_code == 404
    assert 'id="live-previews"' not in anna.get(f"/sources/{source_id}/results").text


def test_a_picture_that_the_browser_has(
    app: FastAPI, anna: TestClient, database: Database, clock: Callable[[], Any], source_id: int
) -> None:
    there, *_ = add_pictures(app, database, clock, source_id)
    etag = anna.get(there).headers["etag"]
    for sent in (etag, f'"x", W/{etag}'):
        answer = browse(app).get(there, headers={"if-none-match": sent})
        assert (answer.status_code, answer.content) == (304, b"")
        assert answer.headers["etag"] == etag
        assert answer.headers["cache-control"] == "public, max-age=86400"
        assert answer.headers["cross-origin-resource-policy"] == "cross-origin"
    assert anna.get(there, headers={"if-none-match": '"x"'}).status_code == 200

    with database.write() as session:
        session.execute(update(Source).values(preview_public=False))
    assert browse(app).get(there, headers={"if-none-match": etag}).status_code == 404


def test_why_the_screenshots_wait(
    app: FastAPI,
    anna: TestClient,
    database: Database,
    clock: Callable[[], Any],
    source_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_pictures(app, database, clock, source_id)
    add_worker(app, browser=True)
    app.state.queue.create_run(
        "R", [SITE], ExtractOptions(), contract=True, pages_per_minute=1, pages_at_once=1
    )
    assert "Pages that are still to be read go first." in card(anna, source_id)
    monkeypatch.setattr(PreviewRunner, "in_trouble", lambda *_: True)
    assert "The worker does not take screenshots now." in card(anna, source_id)


def test_only_an_admin_deletes_those_of_a_source_with_a_contract(
    app: FastAPI,
    ben: TestClient,
    database: Database,
    clock: Callable[[], Any],
    source_id: int,
) -> None:
    add_pictures(app, database, clock, source_id)
    with database.write() as session:
        session.execute(update(Source).values(preview="none", contract=True, contract_note="x"))
    assert "Delete preview images" not in card(ben, source_id)
    assert ben.post(f"/sources/{source_id}/previews/remove").status_code == 403
    assert previews_of(app).counts(source_id).pictures == 2


def test_an_unknown_source_has_no_card(anna: TestClient) -> None:
    for path in ("renew", "remove"):
        assert anna.post(f"/sources/99/previews/{path}").status_code == 404

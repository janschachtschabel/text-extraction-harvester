"""Long lists: the pager with its rows per page, the list of sources, and a wide tree."""

import re
from datetime import timedelta
from functools import partial
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceDraft
from queue_tools import OPTIONS, urls
from speed import cost_of
from ui.conftest import text_of
from ui.queue_data import queue_of
from ui.source_data import (
    HTMX,
    SITE,
    add_discovery,
    add_list,
    add_records,
    add_website,
    article,
    names,
    sources_of,
    titles,
)


def rows(page: str) -> int:
    return page.count('scope="row"')


@pytest.fixture
def paths(app: FastAPI, ben: TestClient, database: Database, clock: Clock) -> list[str]:
    """The addresses of all lists, each with 60 rows or more."""
    source_id = add_website(app, database, [article(n) for n in range(60)])
    add_records(database, clock, source_id, [article(n).url for n in range(60)])
    queue_of(app).create_run("Run", urls(60), OPTIONS)
    for n in range(59):
        add_list(app, [], f"Source {n}")
    lists = app.state.metadata.list_vocabularies()
    subjects = next(one.id for one in lists if one.vocabulary.key == "wlo:taxonid")
    base = f"/sources/{source_id}"
    return [base, f"{base}/results", "/jobs?view=pages", "/sources", f"/metadata/lists/{subjects}"]


def join(path: str) -> str:
    return "&" if "?" in path else "?"


def test_every_list_has_the_same_pager(ben: TestClient, paths: list[str]) -> None:
    for path in paths:
        page = ben.get(path).text
        assert rows(page) == 25, path
        assert re.search(r'name="page"[^>]*value="1"', page), path
        assert "of 3" in text_of(page), path
        assert 'id="pager-next"' in page, path
        assert 'id="pager-previous"' not in page, path
        assert re.search(r'id="rows-25"[^>]*aria-current="true"', page), path
        assert re.search(r'id="rows-100"[^>]*href="[^"]*rows=100', page), path
        last = 19 if "lists" in path else 10
        assert rows(ben.get(f"{path}{join(path)}page=3").text) == last, path
        assert rows(ben.get(f"{path}{join(path)}page=99").text) == (
            19 if "lists" in path else 10
        ), path


def test_the_rows_per_page_are_remembered_everywhere(ben: TestClient, paths: list[str]) -> None:
    for path in paths:
        ben.cookies.delete("list_rows")
        # The first row of page 3 stays in sight, and the address says no more than the page.
        answer = ben.get(f"{path}{join(path)}page=3&rows=50")
        assert (answer.status_code, answer.headers["location"]) == (
            303,
            f"{path}{join(path)}page=2",
        ), path
        assert "Max-Age=31536000" in answer.headers["set-cookie"]
        for other in paths:
            assert rows(ben.get(other).text) == 50
    for nonsense in ("0", "7", "x", "100000"):
        assert rows(ben.get(f"{paths[2]}{join(paths[2])}rows={nonsense}").text) == 50
    ben.cookies.set("list_rows", "9999", domain="testserver.local")
    ben.cookies.delete("list_rows", domain="testserver.local")
    assert rows(ben.get(paths[2]).text) == 25


def test_the_pager_keeps_the_filter(ben: TestClient, paths: list[str]) -> None:
    page = ben.get(f"{paths[0]}?text=Article&show=open").text
    form = re.search(r'<form class="jump".*?</form>', page, re.DOTALL)
    assert form
    assert 'name="show" value="open"' in form[0]
    assert 'name="text" value="Article"' in form[0]
    page = ben.get(f"{paths[2]}{join(paths[2])}state=queued&page=2").text
    assert 'href="/jobs?view=pages&amp;state=queued&amp;page=3#pages"' in page
    assert 'href="/jobs?view=pages&amp;state=queued&amp;page=2&amp;rows=50#pages"' in page


def test_the_live_list_of_pages_takes_the_rows(ben: TestClient, paths: list[str]) -> None:
    data = {"next": f"{paths[0]}?page=3&rows=50"}
    answer = ben.post(f"{paths[0]}/view", data=data, headers=HTMX)
    assert len(titles(answer.text)) == 10
    assert f'name="next" value="{paths[0]}?page=2"' in answer.text
    assert "list_rows=50" in answer.headers["set-cookie"]


def test_a_short_list_has_no_pager(app: FastAPI, ben: TestClient) -> None:
    source_id = add_list(app, urls(25))
    for path in (f"/sources/{source_id}", "/sources"):
        assert 'class="pager' not in ben.get(path).text


def test_filters_that_are_folded_say_how_many_are_set(ben: TestClient, paths: list[str]) -> None:
    for path, query, count in (
        (paths[0], "show=open&text=a", 2),
        (paths[1], "status=new", 1),
        (paths[2], "state=queued&text=a&run=1", 2),
        (paths[3], "text=Source&state=needs", 2),
    ):
        assert f"Filter ({count} set)" in text_of(ben.get(f"{path}{join(path)}{query}").text)
        assert " set)" not in text_of(ben.get(path).text)


# The sources


def listed(page: str) -> list[str]:
    return [text_of(one) for one in re.findall(r'<a id="source-\d+-link".*?</a>', page)]


def test_the_sources_that_need_somebody_come_first(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    began = clock.time
    pages = [article(1)]
    for number, name in enumerate(("Read", "Old", "Searching", "New")):
        clock.time = began + timedelta(hours=number)
        source_id = add_website(app, database, pages, name=name)
        if name == "Read":
            sources_of(app).decide_node(source_id, "school.example/", "", True)
            add_records(database, clock, source_id, [article(1).url])
    clock.time = began + timedelta(hours=5)
    add_discovery(database, clock, 3, state="running", finished_at=None)
    assert listed(ben.get("/sources").text) == ["New", "Old", "Searching", "Read"]
    clock.time = began + timedelta(hours=6)
    add_discovery(database, clock, 2)  # the last activity
    assert listed(ben.get("/sources").text) == ["Old", "New", "Searching", "Read"]

    for state, found in (("needs", 2), ("works", 1), ("done", 1), ("nonsense", 4)):
        assert len(listed(ben.get(f"/sources?state={state}").text)) == found, state
    with database.write() as session:
        session.execute(update(Source).where(Source.id == 1).values(removing_at=clock.time))
    page = ben.get("/sources?state=needs").text
    assert "Not fully deleted" in text_of(page)


def test_sources_are_found_by_name_and_address(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    add_website(app, database, name="Übungen")
    sources_of(app).create(SourceDraft("website", "Other", "https://b.example/x"), 1)
    add_list(app, ["https://c.example/"], "Links")
    assert listed(ben.get("/sources?text=üBUNG").text) == ["Übungen"]
    assert listed(ben.get("/sources?text=B.example").text) == ["Other"]
    page = ben.get("/sources?text=nothing").text
    assert "No source fits this filter." in text_of(page)
    assert "There is no source yet" not in text_of(page)
    page = ben.get("/sources?text=example&state=needs").text
    assert 'hx-get="/sources/live?text=example&amp;state=needs"' in page
    part = ben.get("/sources/live?text=b.example", headers=HTMX).text
    assert listed(part) == ["Other"]


@pytest.mark.xdist_group("measured")
def test_a_thousand_sources_are_fast(app: FastAPI, ben: TestClient, database: Database) -> None:
    service = sources_of(app)
    for n in range(1000):
        source_id = add_website(app, database, [], name=f"Source {n}")
        if n % 2:
            continue
        with database.write() as session:
            service.add_found(session, source_id, [article(m) for m in range(100)])
    for path in ("/sources", "/sources?text=99&state=needs", "/sources?page=40"):
        assert ben.get(path).status_code == 200
        cost = cost_of(partial(ben.get, path), 1)
        print(f"{path}: {cost:.2f} s")
        assert cost < 1, path


# A wide tree


def folders(count: int) -> list[FoundPage]:
    return [FoundPage(f"{SITE}part-{n:04}/x", "link") for n in range(count)]


def test_a_wide_level_opens_step_by_step(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database, folders(170))
    base = f"/sources/{source_id}"
    page = ben.get(base).text
    assert len(names(page)) == 1 + 50
    assert "Show 120 more" in text_of(page)

    # htmx: the level stays wide in every later answer.
    data: dict[str, Any] = {"next": base, "widen": "250 school.example/"}
    part = ben.post(f"{base}/view", data=data, headers=HTMX).text
    assert len(names(part)) == 1 + 170
    assert 'name="wide" value="250 school.example/"' in part
    data = {"next": base, "wide": "250 school.example/", "take": "school.example/part-0160/"}
    part = ben.post(f"{base}/decide", data=data, headers=HTMX).text
    assert len(names(part)) == 1 + 170

    # Without a script the address says it.
    link = re.search(r'id="more-[^"]*"[^>]*href="([^"]+)"', page)
    assert link
    wide = ben.get(link[1].replace("&amp;", "&").partition("#")[0]).text
    assert len(names(wide)) == 1 + 170


def test_a_very_wide_level(app: FastAPI, ben: TestClient, database: Database) -> None:
    source_id = add_website(app, database, folders(1100))
    base = f"/sources/{source_id}"
    assert "Show 200 more of 1,050" in text_of(ben.get(base).text)
    # The chosen part is always there.
    page = ben.get(f"{base}?node=school.example%2Fpart-1099%2F").text
    assert "part-1099" in names(page)
    for number in ("1000", "999999"):
        data = {"next": base, "wide": f"{number} school.example/"}
        part = ben.post(f"{base}/view", data=data, headers=HTMX).text
        assert len(names(part)) == 1 + 1000
        assert "and 100 more. Look for them by name." in text_of(part)
    for nonsense in ("x", "-1 school.example/", "5", ""):
        data = {"next": base, "wide": nonsense, "widen": nonsense}
        part = ben.post(f"{base}/view", data=data, headers=HTMX).text
        assert len(names(part)) == 1 + 50


def test_folders_are_found_by_name(app: FastAPI, ben: TestClient, database: Database) -> None:
    pages = [
        *folders(120),
        FoundPage(f"{SITE}a/B%C3%BCcher/1", "link"),
        FoundPage(f"{SITE}a/B%C3%BCcher/alt/2", "link"),
        FoundPage(f"{SITE}a/3", "link"),
    ]
    source_id = add_website(app, database, pages)
    base = f"/sources/{source_id}"
    page = ben.get(f"{base}?find=" + quote("BÜCH")).text
    assert names(page) == ["school.example/a/Bücher"]
    assert "2 pages" in text_of(page)
    assert "Show all parts" in text_of(page)
    data = {"next": f"{base}?find=" + quote("bücher"), "take": "school.example/a/B%C3%BCcher/"}
    part = ben.post(f"{base}/decide", data=data, headers=HTMX).text
    assert names(part) == ["school.example/a/Bücher"]
    assert "Continue with 2 pages" in text_of(part)
    page = ben.get(f"{base}?find=part-").text
    assert len(names(page)) == 50
    assert "and 70 more." in text_of(page)
    assert "No part has this name." in text_of(ben.get(f"{base}?find=zzz").text)
    # A filter of the list beside it leaves the tree as it is, and the other way round.
    page = ben.get(f"{base}?find=part-&text=x").text
    assert page.count('name="find" value="part-"') >= 2
    assert page.count('name="text" value="x"') >= 2

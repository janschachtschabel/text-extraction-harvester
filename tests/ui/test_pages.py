"""What holds for every page."""

import re
from collections import Counter, deque
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from starlette.routing import compile_path
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.ui.i18n import LANGUAGES
from harvester.ui.templating import guide_address
from ui.conftest import browse, text_of
from ui.queue_data import fill
from ui.source_data import (
    SITE,
    add_discovery,
    add_list,
    add_records,
    add_update,
    add_website,
    compute,
    sources_of,
)

_ADDRESSES = 3  # of one kind, such as three sources, whose pages may differ
_GUIDE = Path(__file__).parents[2] / "docs" / "user-guide"


def crawl(app: FastAPI, client: TestClient) -> Iterator[tuple[str, str, str]]:
    """The kind, the address and the text of every page that the links lead to from the start."""
    kinds = [
        (compile_path(one.path)[0], one.path)
        for one in iter_route_contexts(app.routes)
        if one.path and "GET" in (one.methods or ())
    ]
    seen: Counter[str] = Counter()
    known, waiting = {"/"}, deque(["/"])
    while waiting:
        path = waiting.popleft()
        kind = next((name for shape, name in kinds if shape.match(path.partition("?")[0])), "")
        seen[kind] += 1
        if not kind or seen[kind] > _ADDRESSES:
            continue
        answer = client.get(path)
        assert answer.status_code in (200, 303), path
        if answer.status_code == 303 or "text/html" not in answer.headers["content-type"]:
            continue
        yield kind, path, answer.text
        for link in re.findall(r'href="(/[^"#]*)', answer.text):
            address = link.replace("&amp;", "&")
            if address not in known:
                known.add(address)
                waiting.append(address)


def test_no_page_has_an_id_twice(
    app: FastAPI, anna: TestClient, database: Database, clock: Clock
) -> None:
    """A label, a link and a screen reader find the first one only."""
    fill(app, database, clock)
    articles = [f"{SITE}articles/{n}" for n in range(1, 8)]
    school = add_website(app, database)
    sources_of(app).decide_node(school, "school.example/articles/", "", True)
    add_records(database, clock, school, articles)
    add_discovery(database, clock, school, found=67, added=67)
    add_update(database, clock, school)
    add_website(app, database, name="Undecided")
    listed = add_list(app, articles)
    add_records(database, clock, listed, articles[:2])
    compute(app)

    kinds = set()
    for kind, path, page in crawl(app, anna):
        kinds.add(kind)
        ids = Counter(re.findall(r'\sid="([^"]*)"', page))
        assert [one for one, count in ids.items() if count > 1] == [], path
    # The links lead to all that matters.
    source = "/sources/{source_id}"
    assert kinds >= {
        *("/", "/account", "/jobs", "/sources", "/sources/new", "/statistics", "/users"),
        *("/workers", "/workers/new", "/workers/{worker_id}/edit", "/llm", "/llm/new"),
        *("/metadata", "/metadata/lists", "/metadata/sets/{set_id}", "/metadata/lists/{list_id}"),
        *(source, f"{source}/metadata", f"{source}/results", f"{source}/results/{{record_id}}"),
        *(f"{source}/runs", f"{source}/settings", f"{source}/statistics"),
    }


def test_the_menu_and_the_guide(app: FastAPI, anna: TestClient) -> None:
    page = anna.get("/").text
    menu = page.index('<details class="menu">')
    assert menu < page.index("<nav")  # opens without a script, by the tag alone
    for language in LANGUAGES:
        client = browse(app, language=language, token=anna.cookies["harvester_session"])
        client.post("/account/language", data={"language": language})
        page = client.get("/users").text
        assert f'<a href="{guide_address(language)}"' in page.partition("<footer")[2]
        for name in ("index", "workers"):
            address = guide_address(language, name)
            path = address.partition("/docs/user-guide/")[2]
            assert path == f"{language}/{name}.md"
            assert (_GUIDE / path).is_file()


def test_the_order_of_the_menu(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    """What only admins see stands at the end, set apart."""
    app.state.llm_profiles.create(ProfileData("Luna"), "sk-made-up")
    profiles = app.state.llm_profiles
    checked = CheckResult(mode="schema", seconds=1, tools="native")
    profiles.record_check(1, checked, profiles.get(1))
    menu = anna.get("/").text.partition("<nav")[2].partition("</nav>")[0]
    names = ["Start", "Chat", "Orders", "Sources"]
    names += ["Jobs", "Metadata", "Workers", "AI", "Users"]
    assert re.findall(r"<a [^>]*>(.*?)</a>", menu) == names
    assert re.findall(r'<a class="apart" [^>]*>(.*?)</a>', menu) == ["Workers"]
    assert '<a href="/jobs">Jobs</a>' in menu
    menu = ben.get("/").text.partition("<nav")[2].partition("</nav>")[0]
    assert re.findall(r"<a [^>]*>(.*?)</a>", menu) == names[:6]
    assert "apart" not in menu


@pytest.mark.parametrize("path", ["/", "/workers/new"])
def test_where_a_worker_comes_from(anna: TestClient, path: str) -> None:
    page = anna.get(path).text
    assert "You get its address and a key from whoever runs the worker" in text_of(page)
    assert f'<a href="{guide_address("en", "workers")}"' in page

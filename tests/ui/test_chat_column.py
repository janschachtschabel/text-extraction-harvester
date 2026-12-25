"""The chat that stays beside the pages: which one is open, who sees it, and what the pages show of
what it is about."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from fakes.llm import FakeLlm
from harvester.db import Database
from ui.chatting import WISH, add_card, add_message, chats_of, set_chat
from ui.conftest import set_cookie, text_of
from ui.judging import connect
from ui.source_data import HTMX, add_website, sources_of
from ui.test_chat import new_chat
from ui.test_search import add_search

COOKIE = "harvester_chat"
SELECTION: dict[str, Any] = {
    "wish": WISH,
    "lines": [
        {
            **{"number": 1, "node": "school.example/articles/", "verdict": "take"},
            **{"choice": "take", "pages": 5, "reason": "Berichte"},
        }
    ],
}


@pytest.fixture
def llm(app: FastAPI, anna: TestClient) -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        connect(app, fake)
        yield fake


def column_of(page: str) -> str:
    """The column with the chat; empty: there is none."""
    found = re.search(r'<aside id="chat-column".*?</aside>', page, re.DOTALL)
    return found[0] if found else ""


def main_of(page: str) -> str:
    return page[page.index("<main") : page.index("</main>")]


# Which one is open


def test_an_open_chat_is_on_every_page(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app)
    for path in ("/", "/sources", "/jobs"):
        assert column_of(anna.get(path).text) == ""

    opened = anna.get(f"/chats/{chat_id}")
    assert "Zwei Blogs." in column_of(opened.text)
    cookie = opened.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}={chat_id};")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    source = f"/sources/{source_id}"
    for path in ("/", "/sources", source, f"{source}/settings", "/jobs", "/metadata", "/users"):
        page = anna.get(path).text
        column = column_of(page)
        assert f'hx-get="/chats/{chat_id}/column"' in column, path
        # Without a script, and in a narrow window, it is a link that knows the way back.
        assert f'href="/chats/{chat_id}?from={path.replace("/", "%2F")}"' in column, path
        assert "Zwei Blogs." not in page  # which would hold up the page
        assert 'aria-label="Chat"' in column
        assert page.index('id="chat-column"') < page.index("<main")
        assert page.count('id="chat-text"') == 0

    part = anna.get(f"/chats/{chat_id}/column", headers=HTMX).text
    assert "Zwei Blogs." in part
    assert 'id="chat-text"' in part
    assert "<main" not in part


def test_the_column_is_closed_and_opened_by_forms(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    page = f"/sources/{source_id}/settings"
    form = {"source_id": str(source_id), "next": page}
    assert 'action="/chats/open"' in main_of(anna.get(page).text)

    # The first time there is none about this source yet, so it is the place for a new one.
    assert anna.post("/chats/open", data=form).headers["location"] == page
    assert f'hx-get="/chats/new/column?source={source_id}"' in column_of(anna.get(page).text)
    part = anna.get(f"/chats/new/column?source={source_id}", headers=HTMX).text
    assert "What would you like from this website?" in text_of(part)
    assert f'name="source_id" value="{source_id}"' in part

    old, newest = (new_chat(app, source_id=source_id) for _ in range(2))
    chats_of(app).send(newest, 1, "Noch etwas", "later")
    set_chat(app, newest, state="idle")
    anna.post("/chats/open", data=form)
    assert f'hx-get="/chats/{newest}/column"' in column_of(anna.get(page).text)
    # In a narrow window the button leads to the page of the chat.
    narrow = anna.post("/chats/open", data=form | {"to": "chat"})
    assert narrow.headers["location"] == f"/chats/{newest}?from={page.replace('/', '%2F')}"

    closed = anna.post("/chats/close", data={"next": page})
    assert closed.headers["location"] == page
    assert column_of(anna.get(page).text) == ""
    anna.get(f"/chats/{old}")
    assert anna.post("/chats/close").headers["location"] == f"/sources/{source_id}"
    new = anna.post("/chats/new")
    assert new.headers["location"] == "/chats"
    assert 'hx-get="/chats/new/column"' in column_of(anna.get("/jobs").text)
    about = anna.post("/chats/new", data={"source_id": str(source_id)})
    assert about.headers["location"] == f"/chats?source={source_id}"
    assert anna.post("/chats/open", data={"source_id": "77"}).status_code == 404
    evil = anna.post("/chats/open", data=form | {"next": "//evil.example"})
    assert evil.headers["location"] == f"/chats/{newest}"


def test_a_script_opens_and_closes_it_without_loading_the_page(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    form = {"source_id": str(source_id), "next": f"/sources/{source_id}/settings"}
    opened = anna.post("/chats/open", data=form, headers=HTMX)
    assert opened.status_code == 200
    assert opened.text.lstrip().startswith('<aside id="chat-column"')
    narrow = anna.post("/chats/open", data=form | {"to": "chat"}, headers=HTMX)
    assert narrow.headers["hx-redirect"].startswith("/chats?source=")
    closed = anna.post("/chats/close", data=form, headers=HTMX)
    assert (closed.status_code, closed.text) == (200, "")
    assert column_of(anna.get("/jobs").text) == ""
    # The page of the chat itself has to become another one.
    chat_id = new_chat(app)
    assert anna.post("/chats/close", data={"chat": str(chat_id)}, headers=HTMX).headers[
        "hx-redirect"
    ]


@pytest.mark.parametrize("value", ["foreign", "removed", "999", "x", "new-999", "new-x", "0"])
def test_what_cannot_be_open_closes_quietly(
    app: FastAPI, llm: FakeLlm, anna: TestClient, ben: TestClient, value: str
) -> None:
    if value == "foreign":
        value = str(new_chat(app, user_id=2))
    elif value == "removed":
        value = str(new_chat(app))
        chats_of(app).remove(int(value), 1)
    set_cookie(anna, COOKIE, value)
    answer = anna.get("/sources")
    assert answer.status_code == 200
    assert column_of(answer.text) == ""
    assert f'{COOKIE}="";' in answer.headers["set-cookie"]


def test_a_chat_belongs_to_its_user(app: FastAPI, llm: FakeLlm, ben: TestClient) -> None:
    chat_id = new_chat(app)
    for headers in ({}, HTMX):
        assert ben.get(f"/chats/{chat_id}/column", headers=headers).status_code == 404
    assert COOKIE not in ben.get(f"/chats/{chat_id}").headers.get("set-cookie", "")


def test_the_logout_closes_it(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    anna.get(f"/chats/{new_chat(app)}")
    left = anna.post("/logout").headers.get_list("set-cookie")
    assert any(one.startswith(f'{COOKIE}="";') for one in left)
    assert column_of(anna.get("/login").text) == ""


def test_without_a_model_there_is_no_column(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    anna.get(f"/chats/{chat_id}")
    app.state.llm_profiles.set_enabled(1, False)
    answer = anna.get("/sources")
    assert column_of(answer.text) == ""
    assert "set-cookie" not in answer.headers  # it is back when the model is
    assert "Zwei Blogs." in anna.get(f"/chats/{chat_id}").text
    app.state.llm_profiles.set_enabled(1, True)
    assert column_of(anna.get("/sources").text)


def test_removing_the_open_chat(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    kept, gone = new_chat(app), new_chat(app)
    anna.get(f"/chats/{kept}")
    anna.post(f"/chats/{gone}/remove", data={"sure": "yes"})
    assert column_of(anna.get("/jobs").text)
    sent = {"sure": "yes", "next": "/jobs"}
    assert anna.post(f"/chats/{kept}/remove", data=sent).headers["location"] == "/jobs"
    assert column_of(anna.get("/jobs").text) == ""


# What stands beside it


def test_the_page_of_a_chat_has_the_pages_of_its_source(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database, name="Schule am See")
    page = anna.get(f"/chats/{new_chat(app, source_id=source_id)}").text
    main = main_of(page)
    assert "Schule am See" in main
    assert 'id="tree"' in main
    assert 'class="tabs"' in main
    assert f'id="chat-source" href="/sources/{source_id}"' in column_of(page)
    assert page.count('id="chat-text"') == 1
    # Without a source it is the list of the chats.
    page = anna.get(f"/chats/{new_chat(app)}").text
    assert 'id="own-chats"' in main_of(page)
    assert 'name="text" value=' not in main_of(page)  # the examples are for a new one
    anna.post("/chats/close")
    page = anna.get("/chats").text
    assert 'id="chat-text"' in column_of(page)
    assert 'data-fill="' in main_of(page)


def test_the_first_message_is_whole_and_the_title_is_short(
    app: FastAPI, llm: FakeLlm, anna: TestClient
) -> None:
    first = "Alles über Vulkane.\n" + "Für die siebte Klasse. " * 20
    anna.post("/chats", data={"text": first, "once": "a"})
    column = column_of(anna.get("/chats/1").text)
    assert first.strip() in column
    title = re.search(r'id="chat-title"[^>]*>([^<]*)<', column)
    assert title
    assert len(title[1]) <= 80


def test_old_addresses_lead_to_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    path = f"/sources/{source_id}/chat"
    assert anna.get(path).headers["location"] == f"/chats?source={source_id}"
    chat_id = new_chat(app, source_id=source_id)
    assert anna.get(path).headers["location"] == f"/chats/{chat_id}"
    assert anna.get(f"{path}?chat={chat_id}").headers["location"] == f"/chats/{chat_id}"
    assert anna.get(f"{path}?chat=new").headers["location"] == f"/chats?source={source_id}"
    assert f'href="{path}"' not in re.sub(
        r'<p class="to-chat">.*?</p>', "", anna.get(f"/sources/{source_id}").text
    )


def test_a_new_chat_begins_where_the_reader_is(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    there = f"/sources/{source_id}/settings"
    form = {"text": "Alle Artikel", "source_id": str(source_id), "once": "a", "next": there}
    assert anna.post("/chats", data=form).headers["location"] == there
    assert 'hx-get="/chats/1/column"' in column_of(anna.get(there).text)
    wrong = anna.post("/chats", data=form | {"text": " "})
    assert wrong.status_code == 422
    assert 'id="chat-text"' in column_of(wrong.text)
    assert 'id="tree"' in main_of(wrong.text)


def test_the_answer_to_a_form_says_its_own_address(
    app: FastAPI, database: Database, anna: TestClient
) -> None:
    """That of the form cannot be opened, so nothing may lead back to it."""
    source_id = add_search(app, database)
    path = f"/sources/{source_id}"
    assert "data-address" not in anna.get(path).text
    wrong = anna.post(f"{path}/terms", data={"terms": " "})
    assert wrong.status_code == 422
    assert f'data-address="{path}"' in wrong.text
    wrong = anna.post(f"{path}/settings", data={"name": " "})
    assert wrong.status_code == 422
    assert f'data-address="{path}/settings"' in wrong.text
    refused = anna.post("/proposals/99/confirm")
    assert refused.status_code == 404
    assert 'data-address="/"' in refused.text


def test_the_tree_of_a_proposal_stands_beside_its_chat(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    card = add_card(app, chat_id, "selection", SELECTION, source_id=source_id)
    rows, path = f'id="proposal-{card}-lines-rows"', f"/sources/{source_id}"
    assert rows not in anna.get(path).text  # the chat is not open
    page = anna.get(f"/chats/{chat_id}").text
    assert rows in main_of(page)
    column = column_of(page)
    assert rows not in column
    assert f'id="chat-proposal-{card}-tree"' in column
    assert f'id="chat-proposal-{card}-confirm"' in column
    assert rows in main_of(anna.get(path).text)

    # A tick in the tree changes the numbers in the chat, and what the chat decides the tree.
    ticked = anna.post(
        f"/proposals/{card}/choose", data={"choice": "1 leave", "shown": "page"}, headers=HTMX
    )
    assert ticked.headers["hx-trigger"] == "proposal-changed"
    short = anna.get(f"/proposals/{card}?shown=compact", headers=HTMX).text
    assert rows not in short
    assert "None of the" in text_of(short)
    gone = anna.post(f"/proposals/{card}/decline", data={"shown": "compact"}, headers=HTMX)
    assert gone.headers["hx-trigger"] == "proposal-changed"
    assert rows not in anna.get(path).text


def test_a_tick_of_the_source_is_told_to_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    data = {"take": "school.example/ ", "next": ""}
    answer = anna.post(f"/sources/{source_id}/decide", data=data, headers=HTMX)
    assert answer.headers["hx-trigger"] == "proposal-changed"


def test_more_messages_when_the_reader_was_further_up(
    app: FastAPI, llm: FakeLlm, anna: TestClient
) -> None:
    chat_id = new_chat(app)
    ids = [add_message(app, chat_id, "assistant", f"Antwort {n}.") for n in range(80)]
    part = f"/chats/{chat_id}/column"
    assert anna.get(part, headers=HTMX).text.count('class="message"') == 30
    longer = anna.get(f"{part}?since={ids[20]}", headers=HTMX).text
    assert longer.count('class="message"') == 60
    assert f'id="message-{ids[20]}"' in longer


def test_what_runs_is_the_same_row_as_elsewhere(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    run_id = sources_of(app).start_run(source_id, 1, only_unread=False)
    column = column_of(anna.get(f"/chats/{chat_id}").text)
    row = f"chat-reading-{run_id}"
    assert f'id="{row}-pause"' in column
    assert f'id="{row}-stop"' in column
    assert "All workers" not in text_of(column)
    form = {"next": f"/chats/{chat_id}"}
    paused = anna.post(f"/jobs/reading/{run_id}/pause", data=form, headers=HTMX)
    assert paused.headers["hx-trigger"] == "jobs-changed"
    part = anna.get(f"/chats/{chat_id}/new", headers=HTMX).text
    assert f'id="{row}-resume"' in part


def test_beside_the_page_of_its_source_one_line_says_what_runs(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    run_id = sources_of(app).start_run(source_id, 1, only_unread=False)
    path = f"/chats/{chat_id}/new"

    def column(beside: str) -> str:
        there = {"hx-current-url": f"http://testserver{beside}"}
        return anna.get(path, headers=HTMX | there).text

    for beside in (f"/sources/{source_id}", f"/sources/{source_id}/results?page=2"):
        part = column(beside)
        assert 'class="job-line"' in part
        assert "<table" not in part
        assert f'id="chat-reading-{run_id}-pause"' in part
        assert f'id="chat-reading-{run_id}-stop"' in part
    for beside in (
        "/jobs",
        f"/sources/{source_id}0",
        f"/sources/{source_id}/results/3",
        "/chats/1",
    ):
        assert 'class="job-line"' not in column(beside), beside

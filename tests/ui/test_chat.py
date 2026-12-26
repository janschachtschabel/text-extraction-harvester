"""The chat in the pages, by forms alone: whom it belongs to, what it shows, and its cards."""

import html
import re
import time
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, get_args

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from fakes.chat import Script, say, use
from fakes.llm import FakeLlm, failure
from harvester.accounts.service import Language
from harvester.chat.service import EventCode
from harvester.chat.specs import BY_NAME
from harvester.db import Database
from harvester.llm.caller import Cap
from harvester.llm.models import LlmJob
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.proposals.kinds import Kind
from harvester.proposals.models import Proposal
from harvester.queue.models import Task
from harvester.queue.store import finish_idle_runs
from harvester.selection import service as selection_service
from harvester.selection.models import Judgement
from harvester.sources.models import Discovery, Page
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata
from harvester.ui import chat_words
from harvester.ui.i18n import CATALOGUES, LANGUAGES
from queue_tools import ready_worker
from selection.cases import CASES
from selection.oracle import Oracle
from ui.chatting import (
    SET_CARD,
    SOURCE_CARD,
    WISH,
    add_card,
    add_message,
    calls,
    chats_of,
    chatting,
    rest,
    set_chat,
)
from ui.conftest import PASSWORD, browse, text_of
from ui.judging import connect, finish
from ui.queue_data import queue_of
from ui.source_data import HTMX, add_discovery, add_list, add_website, sources_of
from ui.test_search import add_searcher


@pytest.fixture
def llm(app: FastAPI, anna: TestClient) -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        connect(app, fake)
        yield fake


@pytest.fixture
def german(app: FastAPI, anna: TestClient) -> TestClient:
    anna.post("/account/language", data={"language": "de"})
    return anna


def messages_of(page: str) -> list[str]:
    """The ids of the messages on a page, in their order."""
    return re.findall(r'id="(message-\d+)"', page)


def new_chat(app: FastAPI, *, user_id: int = 1, source_id: int | None = None) -> int:
    """With one question and its answer."""
    chat_id = chats_of(app).create(user_id, source_id)
    chats_of(app).send(chat_id, user_id, "Was gibt es?", "first")
    add_message(app, chat_id, "assistant", "Zwei Blogs.")
    set_chat(app, chat_id, state="idle")
    return chat_id


# Whom it belongs to


def _chat_routes(app: FastAPI) -> list[tuple[str, str]]:
    found = []
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        path = context.path or ""
        if isinstance(route, APIRoute) and path.startswith("/chats/{chat_id}"):
            found += [(method, path) for method in route.methods or ()]
    return found


def test_other_users_chat_is_404(app: FastAPI, llm: FakeLlm, ben: TestClient) -> None:
    """Also for an admin, and on every route there is."""
    anna = browse(app, token=app.state.accounts.log_in("Anna", PASSWORD, ""))
    chat_id = new_chat(app, user_id=2)
    routes = _chat_routes(app)
    assert len(routes) >= 8
    for method, path in routes:
        for headers in ({}, HTMX):
            answer = anna.request(
                method,
                path.replace("{chat_id}", str(chat_id)),
                data={"text": "x", "sure": "yes"},
                headers=headers,
            )
            assert answer.status_code == 404, (method, path)
            assert "Zwei Blogs" not in answer.text
    assert ben.get(f"/chats/{chat_id}").status_code == 200
    assert "Was gibt es?" not in anna.get("/chats").text


def test_the_chat_of_another_user_is_not_shown_beside_the_pages(
    app: FastAPI, database: Database, llm: FakeLlm, ben: TestClient, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, user_id=2, source_id=source_id)

    path = f"/sources/{source_id}/chat"
    assert anna.get(path).headers["location"] == f"/chats?source={source_id}"
    assert "Was gibt es?" not in anna.get(f"/chats?source={source_id}").text
    assert anna.get(f"{path}?chat={chat_id}", follow_redirects=True).status_code == 404
    assert "Was gibt es?" in ben.get(path, follow_redirects=True).text


# To say something and to get an answer


def test_the_first_sentence_begins_a_chat(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    llm.reply = script = Script(say("Gern. Wie heißt die Website?"))
    assert 'id="chat-text"' not in anna.get("/").text  # nobody could read a page yet
    add_searcher(app)
    assert 'id="chat-text"' in anna.get("/").text

    answer = anna.post("/chats", data={"text": "Erschließe einen Blog", "once": "a"})

    assert answer.status_code == 303
    path = answer.headers["location"]
    assert re.fullmatch(r"/chats/1#chat-end", path)
    page = anna.get(path).text
    assert "Erschließe einen Blog" in page
    assert "Look whether the answer is there" in page  # for a browser without a script
    assert "every 1s" in page
    with chatting(app):
        rest(app, 1)
    page = anna.get(path).text
    assert "Gern. Wie heißt die Website?" in page
    assert "every 1s" not in page  # nothing asks any more
    assert "Look whether the answer is there" not in page
    script.done()


def test_an_answer_comes_with_the_next_look(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    page = anna.get(f"/chats/{chat_id}").text
    first, second = messages_of(page)
    last = second.removeprefix("message-")
    sent = anna.post(
        f"/chats/{chat_id}/messages",
        data={"text": "Und der dritte?", "once": "b", "after": last},
        headers=HTMX,
    )
    assert sent.status_code == 200
    assert sent.headers["hx-trigger"] == "chat-sent"
    (mine,) = messages_of(sent.text)
    assert 'hx-swap-oob="beforeend:#chat-messages"' in sent.text
    assert "Und der dritte?" in sent.text
    assert re.search(r'id="chat-once"[^>]*hx-swap-oob="true"', sent.text)

    new = f"/chats/{chat_id}/new?after={mine.removeprefix('message-')}"
    assert messages_of(anna.get(new, headers=HTMX).text) == []
    add_message(app, chat_id, "assistant", "Den gibt es nicht.")
    set_chat(app, chat_id, state="idle")
    answer = anna.get(new, headers=HTMX).text
    assert len(messages_of(answer)) == 1
    assert "Den gibt es nicht." in answer
    assert "data-finished=" in answer
    assert first not in answer
    # Opened as a page it leads to the chat.
    assert anna.get(new).headers["location"].startswith(f"/chats/{chat_id}")


def test_what_cannot_be_sent(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    path = f"/chats/{chat_id}/messages"
    for text, words in (("  ", "Write something first"), ("ü" * 4001, "4,000")):
        plain = anna.post(path, data={"text": text, "once": "c"})
        assert plain.status_code == 422
        assert words in text_of(plain.text)
        live = anna.post(path, data={"text": text, "once": "c"}, headers=HTMX)
        assert live.status_code == 200
        assert "hx-trigger" not in live.headers  # so the field keeps the text
        assert words in text_of(live.text)
    assert anna.post("/chats", data={"text": " "}).status_code == 422

    set_chat(app, chat_id, state="working")
    plain = anna.post(path, data={"text": "Noch etwas", "once": "d"})
    assert plain.status_code == 409
    assert ">Noch etwas</textarea>" in plain.text
    live = anna.post(path, data={"text": "Noch etwas", "once": "d"}, headers=HTMX)
    assert "still an answer on its way" in text_of(live.text)
    assert len(chats_of(app).messages(chat_id, 1)) == 2


def test_without_prices_tokens_are_counted(app: FastAPI, german: TestClient) -> None:
    with FakeLlm() as llm:
        connect(app, llm, price_input=None, price_cached=None, price_output=None)
        chat_id = new_chat(app)
        page = text_of(german.get(f"/chats/{chat_id}").text)
        assert "Bisher 0 von höchstens 1.000.000 Tokens" in page


def test_two_clicks_say_it_once(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    for _ in range(2):
        answer = anna.post(f"/chats/{chat_id}/messages", data={"text": "Hallo", "once": "e"})
        assert answer.status_code == 303
    assert len(chats_of(app).messages(chat_id, 1)) == 3


def test_what_it_does_now_in_words(app: FastAPI, llm: FakeLlm, german: TestClient) -> None:
    chat_id = new_chat(app)
    asks = calls(("search_web", {"terms": "Vulkane <b>"}))
    add_message(app, chat_id, "assistant", calls=asks)
    set_chat(app, chat_id, state="working")
    page = german.get(f"/chats/{chat_id}").text
    assert "Sucht im Netz: Vulkane &lt;b&gt;" in page
    assert "Antwort abbrechen" in page

    german.post(f"/chats/{chat_id}/stop")
    page = german.get(f"/chats/{chat_id}").text
    assert "Du hast die Antwort abgebrochen." in page
    assert "Weitermachen" in page  # it goes on, and does not begin again
    assert "Noch einmal versuchen" not in page
    german.post(f"/chats/{chat_id}/again")
    assert chats_of(app).get(chat_id, 1).state == "working"


def test_the_steps_of_an_answer_are_one_folded_line(
    app: FastAPI, llm: FakeLlm, german: TestClient
) -> None:
    chat_id = new_chat(app)
    names = [("list_groups", {}), ("search_web", {"terms": "Vulkane"}), ("rm -rf", {})]
    for name, arguments in names:
        add_message(app, chat_id, "assistant", calls=calls((name, arguments)))
        add_message(app, chat_id, "tool", "for the model", tool=name)
    last = add_message(app, chat_id, "assistant", "Das habe ich gefunden.")

    page = german.get(f"/chats/{chat_id}").text
    assert "for the model" not in page
    assert "Was die KI getan hat" in page
    assert "Im Web gesucht: Vulkane" in page
    assert "rm -rf" not in page
    # The same for the one who has seen the steps go by.
    answer = german.get(f"/chats/{chat_id}/new?after={last - 1}", headers=HTMX).text
    assert "Was die KI getan hat" in answer


def test_old_messages_come_when_asked_for(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    for number in range(80):
        add_message(app, chat_id, "assistant", f"Antwort {number}.")
    seen: list[str] = []
    page = anna.get(f"/chats/{chat_id}").text
    while True:
        shown = messages_of(page)
        assert len(shown) <= 30
        seen = shown + seen
        older = re.search(r'hx-get="(/chats/\d+/older\?before=\d+)"', page)
        if older is None:
            break
        plain = older[1].replace("/older", "")
        assert messages_of(anna.get(plain).text)  # without a script, as a page
        page = anna.get(older[1], headers=HTMX).text
    assert len(seen) == len(set(seen)) == 82


def test_the_cost_and_the_cap(app: FastAPI, llm: FakeLlm, german: TestClient) -> None:
    chat_id = new_chat(app)
    page = text_of(german.get(f"/chats/{chat_id}").text)
    assert "Nur du siehst diesen Chat" in page
    assert "127.0.0.1" in page  # where the texts go
    assert "Bisher 0,00 USD von höchstens 0,50 USD." in page

    add_message(app, chat_id, "event", code="ask_error", reason="cap")
    page = german.get(f"/chats/{chat_id}").text
    assert "Die Grenze für die Kosten ist erreicht" in page
    assert 'value="0.50"' in page
    german.post(f"/chats/{chat_id}/cap", data={"seen": "0.50"})
    german.post(f"/chats/{chat_id}/cap", data={"seen": "0.50"})  # pressed twice
    view = chats_of(app).get(chat_id, 1)
    assert (view.cap, view.state) == (Decimal("1.00"), "working")
    for odd in ("x", "NaN", "sNaN", "Infinity"):
        assert german.post(f"/chats/{chat_id}/cap", data={"seen": odd}).status_code == 303


def test_the_own_chats_are_listed_and_removed(
    app: FastAPI, llm: FakeLlm, anna: TestClient, clock: Clock
) -> None:
    for _ in range(27):
        new_chat(app)
        clock.advance(seconds=1)
    first, second = anna.get("/chats").text, anna.get("/chats?page=2").text
    rows = [re.findall(r'<a [^>]*href="/chats/(\d+)"', page) for page in (first, second)]
    assert [len(one) for one in rows] == [25, 2]
    assert rows[0][0] == "27"

    asked = anna.post("/chats/27/remove")
    assert asked.status_code == 200
    assert "cannot be undone" in text_of(asked.text)
    assert anna.post("/chats/27/remove", data={"sure": "yes"}).headers["location"] == "/chats"
    assert anna.get("/chats/27").status_code == 404


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_a_removed_chat_can_take_what_runs_along(
    app: FastAPI, llm: FakeLlm, anna: TestClient, answer: str
) -> None:
    source_id = add_list(app, ["https://a.example/1", "https://a.example/2"], "Recipes")
    chat_id = new_chat(app, source_id=source_id)
    sentence = "Also stop running jobs: 1 at “Recipes”"
    for page in (anna.get("/chats").text, anna.get(f"/chats/{chat_id}").text):
        assert "data-confirm-box" not in page
        assert 'name="stop_jobs"' not in page
    run_id = sources_of(app).start_run(source_id, 1, only_unread=True)
    other_list = add_list(app, ["https://b.example/1"], "Other")
    other = sources_of(app).start_run(other_list, 1, only_unread=True)
    for page in (anna.get("/chats").text, anna.get(f"/chats/{chat_id}").text):
        assert f'data-confirm-box="{sentence}"' in page

    path = f"/chats/{chat_id}/remove"
    asked = anna.post(path).text
    box = re.search(r"<input[^>]*type=\"checkbox\"[^>]*>", asked)
    assert box
    assert 'name="stop_jobs"' in box[0]
    assert " checked" in box[0]
    assert sentence in text_of(asked)
    # Something began after the question was put: it is put again.
    assert sentence in text_of(anna.post(path, data={"sure": "yes"}).text)
    assert anna.get(f"/chats/{chat_id}").status_code == 200

    # Without a script a ticked box sends its word after that of the field in front of it.
    sent = {"sure": "yes", "stop_jobs": ["no", "yes"] if answer == "yes" else "no"}
    assert anna.post(path, data=sent).headers["location"] == "/chats"
    assert anna.get(f"/chats/{chat_id}").status_code == 404
    states = {one.id: one.state for one in queue_of(app).runs()}
    assert states == {run_id: "cancelled" if answer == "yes" else "active", other: "active"}


# What the model writes is only text


def test_model_text_is_text(app: FastAPI, llm: FakeLlm, anna: TestClient) -> None:
    chat_id = new_chat(app)
    evil = (
        "![x](https://evil.example/?q=1) [hier](https://evil.example) https://evil.example "
        '<img src=x onerror="a()"><script>b()</script><a href="https://evil.example">c</a>'
    )
    add_message(app, chat_id, "assistant", evil, calls=calls(("search_web", {"terms": evil})))
    add_message(app, chat_id, "assistant", evil)
    add_card(app, chat_id, "source", SOURCE_CARD | {"name": evil[:150], "wish": evil})
    page = anna.get(f"/chats/{chat_id}").text
    assert "![x](https://evil.example/?q=1)" in page
    assert not re.search(r'(?:href|src|action)="[^"]*evil\.example', page)
    assert "<img" not in page
    assert "<script>" not in page


# Without a language model


def test_without_a_model_there_is_no_chat(
    app: FastAPI, database: Database, anna: TestClient, ben: TestClient
) -> None:
    card = anna.get("/").text
    assert '<section class="card" id="chat-setup">' in card
    assert 'id="chat-setup"' not in ben.get("/").text
    source_id = add_website(app, database)
    for client in (anna, ben):
        for path in ("/", "/sources", f"/sources/{source_id}"):
            page = client.get(path).text
            assert '<a href="/chats"' not in page  # no entry in the navigation
            assert f'href="/sources/{source_id}/chat"' not in page
            assert 'id="chat-text"' not in page
    # Where there is more to see, it is a link beside the sources.
    assert '<a id="chat-setup" href="/chats">' in anna.get("/").text
    assert 'id="chat-setup"' not in ben.get("/").text
    admins, others = (one.get("/chats").text for one in (anna, ben))
    assert 'href="/llm"' in admins.split("<main")[1]
    assert "Ask an admin" in text_of(others)
    assert 'id="chat-text"' not in admins + others
    assert ben.post("/chats", data={"text": "Hallo"}).status_code == 409
    assert chats_of(app).list(2).total == 0


def test_with_a_profile_nobody_is_asked_to_set_up_a_chat(llm: FakeLlm, anna: TestClient) -> None:
    page = anna.get("/").text
    assert 'id="chat-setup"' not in page
    assert 'href="/chats"' in page


def test_old_chats_can_be_read_when_the_model_is_switched_off(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    app.state.llm_profiles.set_enabled(1, False)
    for path in (f"/chats/{chat_id}", f"/sources/{source_id}/chat"):
        page = german.get(path, follow_redirects=True).text
        assert "Zwei Blogs." in page
        assert 'id="chat-text"' not in page
        assert "Die Verbindung zur KI ist ausgeschaltet." in page
    assert 'href="/chats"' in german.get("/").text
    data = {"text": "Hallo", "once": "f"}
    assert german.post(f"/chats/{chat_id}/messages", data=data).status_code == 409


# Beside the pages of a source


def test_a_source_opens_its_newest_chat(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient, clock: Clock
) -> None:
    """At the addresses that the chat of a source had before."""
    source_id, other = add_website(app, database), add_website(app, database, name="Other")
    path, place = f"/sources/{source_id}/chat", f"/chats?source={source_id}"
    assert anna.get(path).headers["location"] == place
    page = anna.get(place).text
    assert 'id="chat-text"' in page
    assert 'id="tree"' in page

    begun = anna.post("/chats", data={"text": "Alle Artikel", "source_id": str(source_id)})
    assert begun.headers["location"] == "/chats/1#chat-end"
    set_chat(app, 1, state="idle")
    new = new_chat(app, source_id=source_id)
    assert anna.get(path).headers["location"] == f"/chats/{new}"
    assert anna.get(f"{path}?chat=1").headers["location"] == "/chats/1"
    assert anna.get(f"{path}?chat=new").headers["location"] == place
    foreign = new_chat(app, source_id=other)
    assert anna.get(f"{path}?chat={foreign}").headers["location"] == f"/chats/{foreign}"


def test_the_first_questions_fit_the_source(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    path = f"/chats?source={source_id}"

    def questions() -> list[str]:
        return re.findall(r'name="text" value="([^"]+)"', german.get(path).text)

    assert "Welche Bereiche hat diese Website?" in questions()
    assert "Finde unpassende Seiten in der Auswahl" not in questions()
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    assert "Finde unpassende Seiten in der Auswahl" in questions()
    with database.write() as session:
        session.execute(update(Page).values(read_state="failed"))
    assert questions()[0] == "Warum sind Seiten fehlgeschlagen?"
    assert len(questions()) <= 3

    def about_sets() -> list[str]:
        return [html.unescape(one) for one in questions() if "Metadaten-Set" in one]

    with database.write() as session:
        session.execute(update(Page).values(read_state=None))
    sets = app.state.metadata
    assert about_sets() == []  # it has the default
    sources_of(app).change_metadata(source_id, SourceMetadata(None), 1)
    assert about_sets() == ["Nimm das Metadaten-Set „WLO Basis“"]
    own = {"fields": [{"key": "a", "label": {"de": "A"}, "type": "text", "origins": ["llm"]}]}
    mine = sets.create(parse_definition(own), "Rezepte & mehr", "", 1)
    sets.make_default(mine)
    assert about_sets() == ["Nimm das Metadaten-Set „Rezepte & mehr“"]
    sources_of(app).change_metadata(source_id, SourceMetadata(mine), 1)
    assert about_sets() == []
    empty = sets.create(SetDefinition(), "Leer", "", 1)
    sets.make_default(empty)
    assert about_sets() == []  # it has the one that would be named
    sources_of(app).change_metadata(source_id, SourceMetadata(empty), 1)
    assert about_sets() == []  # it has the default

    page = german.get("/chats").text
    assert 'data-fill="Erschließe alle Artikel von "' in page
    filled = german.get("/chats?text=Hallo+Welt").text
    assert ">Hallo Welt</textarea>" in filled


# The cards


def cards(source_id: int) -> dict[Kind, tuple[dict[str, Any], list[str], str]]:
    """What each kind says, what must stand on it, and where it can be done by hand."""
    page = f"/sources/{source_id}"
    return {
        "source": (
            SOURCE_CARD,
            ["neu.example", WISH, "5.000 Seiten", "60 Seiten pro Minute"],
            "/sources/new?goal=whole&amp;start_url=https%3A%2F%2Fneu.example%2Fblog%2F",
        ),
        "metadata": (
            {"set_id": 3, "extension": None, "llm": True, "cap": "2.5"},
            ["WLO Basis mit Erweiterungen", "2,50 USD", "KI"],
            f"{page}/metadata",
        ),
        "set": (SET_CARD, ["Rezepte", "2 Felder", "Dauer", "Zutaten"], "/metadata"),
        "settings": (
            {
                "format": "text",
                "pages_per_minute": 20,
                "schedule": {"every": "weekly", "at": "03:00", "day": 0},
            },
            ["Nur der reine Text", "20", "Wöchentlich", "Montag", "3:00"],
            f"{page}/settings",
        ),
        "reading": (
            {"what": "new", "pages": 5, "minutes": 2, "cost": "0.40"},
            ["5 Seiten", "2 Minuten", "0,40 USD"],
            f"{page}/start",
        ),
        "stop": (
            {"jobs": [{"kind": "reading", "id": 1, "name": "Vulkane"}]},
            ["Stoppen", "Seiten lesen", "Vulkane", "Was schon gelesen ist, bleibt."],
            "/jobs",
        ),
        "set_change": (
            {
                "set_id": 1,
                "name": "Eigenes",
                "changes": [
                    {
                        "key": "neu",
                        "field": {"key": "neu", "label": {"de": "Dauer"}, "type": "text"},
                    }
                ],
            },
            ["Eigenes", "Neu", "Dauer", "Vorlage"],
            "/metadata/sets/1",
        ),
        "file": ({"format": "csv"}, ["Tabelle für Excel (CSV)"], f"{page}/results"),
        "selection": (
            {
                "wish": WISH,
                "lines": [
                    {
                        **{"number": 1, "node": "school.example/", "verdict": "take"},
                        **{"choice": "take", "pages": 5},
                    }
                ],
            },
            ["Auswahl übernehmen", "school.example"],
            page,
        ),
    }


@pytest.mark.parametrize("kind", get_args(Kind.__value__))
def test_every_kind_of_card_can_be_confirmed(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, kind: Kind
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    if kind == "stop":  # else there is nothing to press
        sources_of(app).start_run(source_id, 1, only_unread=False)
    payload, words, by_hand = cards(source_id)[kind]
    card = add_card(app, chat_id, kind, payload, source_id=source_id)

    page = german.get(f"/chats/{chat_id}/column", headers=HTMX).text  # without the page beside it
    if kind == "selection":  # the tree is there, or in the card where there is no such page
        way = re.search(r'id="chat-proposal-\d+-tree-here"[^>]* hx-get="([^"]+)"', page)
        assert way
        page = german.get(way[1], params={"next": f"/chats/{chat_id}"}, headers=HTMX).text
    shown = text_of(page)
    for one in words:
        assert one in shown, one
    assert f'href="{by_hand}"' in page
    form = re.search(rf'<form[^>]*action="/proposals/{card}/confirm"[^>]*>', page)
    assert form
    main = re.findall(rf'<button(?![^>]*secondary)[^>]*id="chat-proposal-{card}-[^>]*>', page)
    main = [one for one in main if 'class="extent"' not in one]  # a choice, not a step
    assert len(main) == 1  # one main button

    # Without a script it leads back to the chat, with one the card alone comes.
    answer = german.post(f"/proposals/{card}/confirm", data={"next": f"/chats/{chat_id}"})
    assert answer.headers["location"] == f"/chats/{chat_id}#chat-proposal-{card}"
    done = app.state.proposals.get(card, 1)
    assert done.state == "accepted"
    part = german.post(f"/proposals/{card}/confirm", headers=HTMX)
    assert part.headers["hx-trigger"] == "selection-changed"
    result = part.text
    if kind != "file":  # which has to be made first
        assert f'href="{done.link}"' in result
        assert german.get(done.link).status_code == 200  # a page for each result
    assert "<form" not in result


def test_a_refused_card_stays_in_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    chat_id = new_chat(app)
    first = add_card(app, chat_id, "set", SET_CARD)
    german.post(f"/proposals/{first}/confirm")
    again = add_card(app, chat_id, "set", SET_CARD | {"name": "Andere"})
    app.state.metadata.create(SetDefinition(), "Andere", "", 1)
    answer = german.post(f"/proposals/{again}/confirm", data={"next": f"/chats/{chat_id}"})
    assert answer.status_code == 303
    assert answer.headers["location"] == f"/chats/{chat_id}#chat-proposal-{again}"
    assert "mit diesem Namen gibt es schon" in german.get(f"/chats/{chat_id}").text


def test_an_address_that_is_not_from_the_user_is_named(
    app: FastAPI, llm: FakeLlm, german: TestClient
) -> None:
    chat_id = new_chat(app)
    add_card(app, chat_id, "source", SOURCE_CARD)
    warning = "Diese Adresse stammt nicht von dir"
    assert warning not in german.get(f"/chats/{chat_id}").text
    add_card(app, chat_id, "source", SOURCE_CARD, foreign_address=True)
    assert german.get(f"/chats/{chat_id}").text.count(warning) == 1


def test_a_newer_card_puts_the_older_one_away(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    old = add_card(app, chat_id, "settings", {"format": "text"}, source_id=source_id)
    last = messages_of(german.get(f"/chats/{chat_id}").text)[-1].removeprefix("message-")
    new = add_card(app, chat_id, "settings", {"pages_per_minute": 20}, source_id=source_id)
    part = german.get(f"/chats/{chat_id}/new?after={last}", headers=HTMX).text
    assert re.search(rf'id="chat-proposal-{old}" hx-swap-oob="innerHTML"', part)
    assert re.search(rf'id="chat-proposal-{new}"[^>]*data-live', part)


@pytest.mark.parametrize("kind", ["metadata", "settings"])
def test_a_card_about_reading_follows_another_card(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, kind: Kind
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    pages = sources_of(app).card(source_id).selected
    chat_id = new_chat(app, source_id=source_id)
    payload = {"set_id": 2, "extension": None, "llm": True, "cap": "2.5"}
    if kind == "settings":
        payload = {"pages_per_minute": 1}
    change = add_card(app, chat_id, kind, payload, source_id=source_id)
    old = {"what": "new", "pages": 999, "minutes": 1, "file": "zip"}
    reading = add_card(app, chat_id, "reading", old, source_id=source_id)
    other_chat = new_chat(app, source_id=source_id)
    other = add_card(app, other_chat, "reading", old, source_id=source_id)
    last = messages_of(german.get(f"/chats/{chat_id}").text)[-1].removeprefix("message-")
    german.post(f"/proposals/{change}/confirm")

    renewed = app.state.proposals.get(reading, 1).payload
    assert (renewed.pages, renewed.file) == (pages, "zip")
    if kind == "metadata":
        assert renewed.cost  # with the AI that the card has switched on
    else:
        assert renewed.minutes == pages
    assert app.state.proposals.get(other, 1).payload.pages == 999  # that is another chat
    part = german.get(f"/chats/{chat_id}/new?after={last}", headers=HTMX).text
    card = part[part.index(f'id="chat-proposal-{reading}" hx-swap-oob="innerHTML"') :]
    assert f"/proposals/{reading}/confirm" in card
    assert f"{pages} Seiten" in text_of(card)
    german.post(f"/proposals/{reading}/confirm")
    assert app.state.proposals.get(reading, 1).state == "accepted"


def test_a_card_that_another_tab_has_confirmed(
    app: FastAPI, llm: FakeLlm, german: TestClient
) -> None:
    chat_id = new_chat(app)
    card = add_card(app, chat_id, "set", SET_CARD)
    last = messages_of(german.get(f"/chats/{chat_id}").text)[-1].removeprefix("message-")
    german.post(f"/proposals/{card}/confirm")
    part = german.get(f"/chats/{chat_id}/new?after={last}", headers=HTMX).text
    assert re.search(rf'id="chat-proposal-{card}" hx-swap-oob="innerHTML"', part)
    assert "every 1s" in part  # the chat goes on by itself


def test_from_the_wish_to_the_new_source(app: FastAPI, llm: FakeLlm, german: TestClient) -> None:
    llm.reply = script = Script(
        use(
            "suggest_source",
            {
                **{"kind": "website", "address": "neu.example", "extent": "whole"},
                **{"terms": None, "wish": "alle Artikel"},
                **{"purpose": "keep", "texts_only": False},
            },
        ),
        say("Hier ist die Karte."),
    )
    with chatting(app):
        german.post("/chats", data={"text": "Erschließe alle Artikel von neu.example"})
        rest(app, 1)
    script.done()
    page = german.get("/chats/1").text
    (card,) = re.findall(r'action="/proposals/(\d+)/confirm"', page)
    german.post(f"/proposals/{card}/confirm", data={"next": "/chats/1"})
    page = german.get("/chats/1").text
    assert '<h1 class="one-line" title="neu.example">' in page  # its page is beside the chat
    assert 'id="chat-search-1"' in page


def test_the_card_switches_how_much_of_the_website(
    app: FastAPI, llm: FakeLlm, german: TestClient
) -> None:
    chat_id = new_chat(app)
    card = add_card(app, chat_id, "source", {"kind": "website", "start_url": "https://a.example/"})
    path = f"/proposals/{card}/extent"
    page = german.get(f"/chats/{chat_id}").text
    assert (
        f'id="chat-proposal-{card}-whole" name="extent" value="whole" aria-pressed="true"' in page
    )
    assert f'id="chat-proposal-{card}-topic"' not in page  # nobody can search
    assert "Kein verbundener Worker kann im Internet suchen" not in text_of(page)  # there is none
    assert "nur eine Liste aller Adressen dieser Website" in text_of(page)
    ready_worker(app.state.workers, name="Two")
    page = german.get(f"/chats/{chat_id}").text
    assert "Kein verbundener Worker kann im Internet suchen" in text_of(page)
    add_searcher(app)
    page = german.get(f"/chats/{chat_id}").text
    assert "Kein verbundener Worker kann im Internet suchen" not in text_of(page)
    assert f'<details class="extent-asks" id="chat-proposal-{card}-topic">' in (
        german.get(f"/chats/{chat_id}").text
    )
    part = german.post(path, data={"extent": "topic"}, headers=HTMX).text
    assert "Schreibe, wonach du suchst" in text_of(part)
    part = german.post(path, data={"extent": "topic", "words": "Optik, Linsen"}, headers=HTMX).text
    assert "Gesucht wird nach Optik, Linsen" in text_of(part)
    assert (
        f'id="chat-proposal-{card}-topic" name="extent" value="topic" aria-pressed="true"' in part
    )
    assert "/sources/new?goal=topic&amp;start_url=https%3A%2F%2Fa.example%2F&amp;topic=" in part
    answer = german.post(path, data={"extent": "area", "address": "a.example/blog"})
    assert answer.headers["location"] == f"/chats/{chat_id}#chat-proposal-{card}"
    page = text_of(german.get(f"/chats/{chat_id}").text)
    assert "a.example/blog/" in page
    assert "nur eine Liste der Adressen in diesem Bereich" in page
    assert german.post(path, data={"extent": "all"}).status_code == 404
    # What went wrong before says nothing about an address that is of another website.
    with app.state.database.write() as session:
        session.get_one(Proposal, card).result = {"problem": "internal_error"}
    answer = german.post(path, data={"extent": "area", "address": "b.example/x"}, headers=HTMX)
    assert answer.status_code == 200
    assert "schiefgegangen" not in text_of(answer.text)
    assert "Das ist keine Adresse einer Website" in text_of(answer.text)
    german.post(f"/proposals/{card}/confirm")
    assert sources_of(app).get(1).start_url == "https://a.example/blog/"
    part = german.post(path, data={"extent": "whole"}, headers=HTMX).text
    assert "Die Quelle ist angelegt" in text_of(part)


@pytest.mark.parametrize(
    ("values", "told"),
    [
        ({"state": "cancelled"}, ""),
        ({"state": "failed", "reason": "timeout"}, "ask_error.timeout.what"),
        ({"state": "done"}, "suggest.no_pages"),
        ({"state": "done", "among": "selected"}, "suggest.no_misfit"),
    ],
)
def test_what_a_judgement_without_a_card_says(
    app: FastAPI, llm: FakeLlm, german: TestClient, clock: Clock, values: dict[str, Any], told: str
) -> None:
    """After "Stoppen" it once said that there are no open pages, with thousands of them there."""
    source_id = add_list(app, ["https://a.example/1", "https://a.example/2"])
    chat_id = new_chat(app, source_id=source_id)
    clock.advance(seconds=5)
    known: dict[str, Any] = {"source_id": source_id, "chat_id": chat_id, "among": "all"}
    known |= {"wish": "x", "progress": {}, "automatic": False}
    known |= {"created_at": clock(), "finished_at": clock()}
    with app.state.database.write() as session:
        session.add(Judgement(**(known | values)))
    texts = CATALOGUES["de"]
    page = text_of(german.get(f"/chats/{chat_id}").text)
    keys = ("suggest.no_pages", "suggest.no_misfit", "suggest.not_all", "ask_error.timeout.what")
    assert [key for key in keys if texts[key] in page] == ([told] if told else [])


def test_a_judgement_goes_on_from_a_card_of_the_chat(
    app: FastAPI,
    llm: FakeLlm,
    german: TestClient,
    ben: TestClient,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CASES["school"]
    monkeypatch.setattr(selection_service, "CAP", Cap(Decimal(1), 10**6, 1))
    source_id = sources_of(app).create(SourceDraft("website", start_url=case.start_url), 1)
    with app.state.database.write() as session:
        sources_of(app).add_found(session, source_id, case.found())
    chat_id = new_chat(app, source_id=source_id)
    path, texts = f"/chats/{chat_id}", CATALOGUES["de"]
    form = {"chat_id": str(chat_id), "wish": case.wishes[0].text, "next": path}
    assert ben.post(f"/sources/{source_id}/suggest", data=form).status_code == 404

    judge = Oracle(case, case.wishes[0])
    script = Script(
        use("suggest_selection", {"wish": case.wishes[0].text, "among": "all"}),
        say("Ein Teil fehlt noch."),
    )
    llm.reply = lambda body: (
        script(body) if "You are the assistant" in str(body["messages"][0]) else judge(body)
    )
    german.post(f"/chats/{chat_id}/messages", data={"text": "Los", "once": "x"})
    with chatting(app):
        rest(app, chat_id)
    script.done()
    page = german.get(path).text
    assert texts["suggest.not_all"] in page
    begun = re.search(r'name="goes_on" value="(\d+)"', page)
    assert begun

    form = {"chat_id": str(chat_id), "goes_on": begun[1], "next": path}
    answer = german.post(f"/sources/{source_id}/suggest", data=form)
    assert answer.headers["location"] == f"{path}#chat-end"
    page = german.get(path).text
    assert "every 1s" in page  # though the chat itself has nothing to do
    assert 'id="chat-stop"' in page
    llm.failures = [failure(401) for _ in range(3)]
    clock.advance(minutes=1)
    finish(app, source_id)
    page = text_of(german.get(path).text)
    assert texts["ask_error.auth.what"] in page
    assert texts["chat.works"] not in page


# Whatever happens has a text


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_event_and_every_tool_has_a_text(language: Language) -> None:
    texts = CATALOGUES[language]
    for code in get_args(EventCode.__value__):
        if code not in {*chat_words.SILENT, "ask_error", *chat_words.WITH_MORE}:
            assert f"chat_event.{code}" in texts
    for tool in [*BY_NAME, "other"]:
        assert {f"chat_doing.{tool}", f"chat_did.{tool}"} <= texts.keys()
    for state in ("finished.one", "finished.other", "failed", "cancelled"):
        assert f"chat_search.{state}" in texts


def test_the_end_of_a_search_is_told(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, clock: Clock
) -> None:
    source_id = add_website(app, database)
    add_discovery(database, clock, source_id)
    chat_id = new_chat(app, source_id=source_id)
    add_message(app, chat_id, "event", code="search_over", state="finished", found=5, error=None)
    add_message(app, chat_id, "event", code="search_over", state="failed", found=0, error="timeout")
    shown = text_of(german.get(f"/chats/{chat_id}").text)
    assert "Die Suche ist fertig: 5 Seiten gefunden." in shown
    assert "Die Suche nach Seiten hat nicht geklappt." in shown


def test_a_card_tells_what_has_become_of_it(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    card = add_card(app, chat_id, "source", SOURCE_CARD)
    german.post(f"/proposals/{card}/confirm")
    path = f"/chats/{chat_id}"
    assert "Ihre Seiten werden gesucht." in text_of(german.get(path).text)
    last = messages_of(german.get(path).text)[-1].removeprefix("message-")
    made = app.state.proposals.get(card, 1).source_id
    assert made is not None
    with database.write() as session:
        now = app.state.now()
        found = update(Discovery).values(state="finished", finished_at=now, found=2)
        session.execute(found.where(Discovery.source_id == made))
        pages = [FoundPage(f"https://neu.example/blog/{n}", "sitemap:post.xml") for n in (1, 2)]
        sources_of(app).add_found(session, made, pages)
    words = "Die Quelle ist angelegt. 2 Seiten gefunden."
    page = text_of(german.get(path).text)
    assert words in page
    assert "Ihre Seiten werden gesucht" not in page
    # An open chat hears it with the news, without a new page.
    add_message(app, chat_id, "event", code="search_over", state="finished", found=2, error=None)
    part = german.get(f"{path}/new?after={last}", headers=HTMX).text
    assert f'id="chat-proposal-{card}"' in part
    assert words in text_of(part)

    sources_of(app).decide_node(made, "neu.example/blog/", "", True)
    reading = add_card(
        *(app, chat_id, "reading", {"what": "new", "pages": 2, "minutes": 1}), source_id=made
    )
    german.post(f"/proposals/{reading}/confirm")
    assert "Es geht los." in text_of(german.get(path).text)
    run_id = queue_of(app).runs(source_id=made)[0].id
    jobs = [{"kind": "reading", "id": run_id}]
    pause = add_card(app, chat_id, "stop", {"jobs": jobs, "pauses": True}, source_id=made)
    part = german.get(f"/proposals/{pause}", headers=HTMX).text
    assert 'hx-trigger="every 5s, jobs-changed from:body"' in part
    german.post(f"/jobs/reading/{run_id}/pause")
    part = german.get(f"/proposals/{pause}", headers=HTMX).text
    assert "Es ist schon angehalten." in text_of(part)
    assert "data-poll" not in part
    assert "<button" not in part  # there is nothing left to decide
    app.state.jobs.stop("reading", run_id)
    chats_of(app).tell_readings()
    page = text_of(german.get(path).text)
    assert "Das ist schon zu Ende." in page
    assert "Es geht los." not in page
    assert "Das Lesen ist zu Ende." in page
    assert "Beim Lesen zusehen" not in page


def test_a_search_that_has_stopped_at_its_limit(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, ben: TestClient
) -> None:
    source_id = add_website(app, database)
    over: dict[str, Any] = {"code": "search_over", "state": "finished", "error": None}
    texts = CATALOGUES["de"]
    chat_id = new_chat(app, source_id=source_id)
    limits = ["max_pages_reached", "page_limit_reached"]
    add_message(app, chat_id, "event", **over, found=10_000, limits=limits[:1])
    shown = text_of(german.get(f"/chats/{chat_id}").text)
    assert "10.000 Seiten gefunden." in shown
    assert f"{texts['search.more_pages']} {texts['search.more_pages_admin']}" in shown
    add_message(app, chat_id, "event", **over, found=200_000, limits=limits[1:])
    assert texts["search_note.page_limit_reached"] in text_of(german.get(f"/chats/{chat_id}").text)

    other = new_chat(app, user_id=2, source_id=source_id)
    add_message(app, other, "event", **over, found=10_000, limits=limits[:1])
    shown = text_of(ben.get(f"/chats/{other}").text)
    assert CATALOGUES["en"]["search.more_pages_user"] in shown


# The end of the way


def test_the_end_of_the_reading_leads_to_the_file(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/articles/old/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    reading = {"what": "new", "pages": 5, "minutes": 1}
    card = add_card(app, chat_id, "reading", reading, source_id=source_id)
    last = messages_of(german.get(f"/chats/{chat_id}").text)[-1].removeprefix("message-")
    assert german.get(f"/chats/{chat_id}").text.count("data-poll") == 0
    german.post(f"/proposals/{card}/confirm")
    set_chat(app, chat_id, state="idle")
    page = german.get(f"/chats/{chat_id}").text
    results = f'href="/sources/{source_id}/results"'
    assert results in page  # on the card
    assert 'hx-trigger="every 5s, refresh"' in page  # it waits for the end, but does not work
    assert 'id="chat-stop"' not in page

    with database.write() as session:
        session.execute(update(Task).values(state="done", finished_at=app.state.now()))
        session.execute(update(Task).where(Task.id == 1).values(state="failed"))
        finish_idle_runs(session, [1], app.state.now())
    chats_of(app).tell_readings()
    chats_of(app).tell_readings()  # only once
    part = german.get(f"/chats/{chat_id}/new?after={last}", headers=HTMX).text
    words = "Das Lesen ist fertig: 4 Seiten gelesen. 1 Seite konnte nicht gelesen werden."
    assert text_of(part).count(words) == 1
    end = part[part.index("Das Lesen ist fertig") :]
    assert results in end
    assert "data-poll" not in part
    assert chats_of(app).get(chat_id, 1).state == "idle"
    assert not llm.bodies  # it has cost nothing


def _with_file(app: FastAPI, client: TestClient, card: int) -> str:
    """The card once its file is made."""
    exports = app.state.exports
    exports.start()
    try:
        until = time.monotonic() + 20
        while "/file" not in (part := client.get(f"/proposals/{card}", headers=HTMX).text):
            assert time.monotonic() < until
            time.sleep(0.05)
    finally:
        exports.stop()
    return part


@pytest.mark.parametrize(
    ("file", "name"),
    [("csv", "Tabelle für Excel (CSV)"), ("json", "Daten für Programme (JSON)"), (None, "")],
)
def test_the_file_that_was_asked_for_is_made_by_itself(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, file: str | None, name: str
) -> None:
    """The model has only passed on the kind; the harvester makes the file after the reading."""
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/articles/old/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    reading = {"what": "new", "pages": 5, "minutes": 1, "file": file}
    card = add_card(app, chat_id, "reading", reading, source_id=source_id)
    page = german.get(f"/chats/{chat_id}").text
    assert ("Danach als Datei" in text_of(page)) == (file is not None)
    assert name in text_of(page)
    german.post(f"/proposals/{card}/confirm")
    assert "Datei erstellen" not in german.get(f"/chats/{chat_id}").text
    with database.write() as session:
        session.execute(update(Task).values(state="done", finished_at=app.state.now()))
        finish_idle_runs(session, [1], app.state.now())
        # The AI still fills the fields, and an unfinished table helps nobody.
        job = {"source_id": source_id, "run_id": 1, "kind": "run", "records": 5}
        session.add(LlmJob(**job, state="active", created_at=app.state.now()))
    if file is not None:
        chats_of(app).tell_readings()
        assert "Das Lesen ist fertig" not in german.get(f"/chats/{chat_id}").text
        assert app.state.exports.list_exports(source_id) == []
    with database.write() as session:
        session.execute(update(LlmJob).values(state="paused", reason="cap"))  # nobody waits for it
    chats_of(app).tell_readings()

    page = german.get(f"/chats/{chat_id}").text
    assert "Datei erstellen" not in page  # no more click
    if file is None:
        assert app.state.exports.list_exports(source_id) == []
        return
    # On a card of its own, so that nobody has to leave the chat.
    end = page[page.index("Das Lesen ist fertig") :]
    assert f'id="chat-proposal-{card + 1}"' in end
    assert "<progress" in end
    (made,) = app.state.exports.list_exports(source_id)
    assert (made.format, made.options.language) == (file, "de")
    assert made.options.content == (file == "json")  # the table is for people
    part = _with_file(app, german, card + 1)
    assert f'href="/exports/{made.id}/file" download' in part
    chats_of(app).tell_readings()
    assert len(app.state.exports.list_exports(source_id)) == 1
    assert not llm.bodies  # it has cost nothing


def test_no_file_of_a_reading_that_has_brought_nothing(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    over: dict[str, Any] = {
        "code": "reading_over",
        "source_id": source_id,
        "file": "csv",
        "failed": 3,
    }
    add_message(app, chat_id, "event", **over, what="run", state="done", read=0)
    failed = {"what": "update", "state": "failed", "read": 0, "error": None}
    add_message(app, chat_id, "event", **(over | failed))
    assert "Datei erstellen" not in german.get(f"/chats/{chat_id}").text


def test_a_website_without_encryption_is_searched_again_from_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient, clock: Clock
) -> None:
    source_id = add_website(app, database, [])
    chat_id = new_chat(app, source_id=source_id)
    path = f"/chats/{chat_id}"
    column = f"{path}/column"  # the page beside it offers the same
    failed: dict[str, Any] = {"code": "search_over", "state": "failed", "found": 0}
    add_discovery(database, clock, source_id, state="failed", error_code="connection_error")

    add_message(app, chat_id, "event", **failed, error="bot_protection")
    assert "Mit http:// suchen" not in german.get(column, headers=HTMX).text
    add_message(app, chat_id, "event", **failed, error="connection_error")
    page = german.get(column, headers=HTMX).text
    assert page.count("Mit http:// suchen") == 1
    assert "Vielleicht antwortet die Website nur unter http://" in text_of(page)
    form = re.search(r'<form method="post" action="([^"]*/discover/http)">(.*?)</form>', page)
    assert form
    sent = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form[2]))
    answer = german.post(form[1], data=sent)
    assert answer.headers["location"] == path

    # The chat waits for the pages as after the first search, and goes on by itself.
    source = sources_of(app).get(source_id)
    assert (source.start_url or "").startswith("http://")
    chat = chats_of(app).get(chat_id, 1)
    assert (chat.state, chat.waits) == ("waiting", "discovery")
    assert "Mit http:// suchen" not in german.get(column, headers=HTMX).text


def test_the_card_names_the_set_that_stays(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    source = sources_of(app).get(source_id)
    values = {"set_id": source.metadata_set_id, "extension": source.extension, "llm": True}
    add_card(app, chat_id, "metadata", values, source_id=source_id)
    page = german.get(f"/chats/{chat_id}").text
    facts = [text_of(one) for one in re.findall(r"<dt>.*?</dd>", page)]
    assert facts[0].startswith(CATALOGUES["de"]["change.set"])
    assert "bisher" not in facts[0]
    assert "bisher" in facts[1]


# Small things


def test_the_card_beside_a_sentence_has_an_id_of_its_own(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    card = add_card(app, chat_id, "settings", {"format": "text"}, source_id=source_id)
    add_message(app, chat_id, "event", code="proposal_added", kind="settings", proposal_id=card)
    ids = re.findall(r'\sid="([^"]+)"', anna.get(f"/chats/{chat_id}").text)
    assert not [one for one in ids if one.startswith("message-") and ids.count(one) > 1]


def test_two_clicks_begin_one_chat(
    app: FastAPI, llm: FakeLlm, anna: TestClient, ben: TestClient
) -> None:
    form = {"text": "Alle Artikel", "once": "abc"}
    begun = [anna.post("/chats", data=form).headers["location"] for _ in range(2)]
    assert begun[0] == begun[1]
    assert chats_of(app).list(1).total == 1
    assert ben.post("/chats", data=form).headers["location"] != begun[0]
    assert anna.post("/chats", data=form | {"once": "d"}).headers["location"] != begun[0]


def test_without_a_script_a_chat_outlives_its_source(
    app: FastAPI, database: Database, llm: FakeLlm, anna: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    there = f"/chats/{chat_id}#chat-end"
    sources_of(app).remove(source_id, 1)
    assert anna.post(f"/chats/{chat_id}/stop").headers["location"] == there
    assert anna.get(f"/chats/{chat_id}/new").headers["location"] == there
    sent = anna.post(f"/chats/{chat_id}/messages", data={"text": "Hallo", "once": "z"})
    assert sent.headers["location"] == there
    assert "Hallo" in anna.get(f"/chats/{chat_id}").text


def test_the_judging_that_goes_on_says_how_far_it_came(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    path, texts = f"/chats/{chat_id}", CATALOGUES["de"]
    card = add_card(app, chat_id, "settings", {"format": "text"}, source_id=source_id)
    more: dict[str, Any] = {"code": "proposal_added", "kind": "settings", "proposal_id": card}
    add_message(app, chat_id, "event", **more, left_out="cap")
    shown = german.get(path).text
    assert texts["chat_judged.some"] in text_of(shown)
    assert "Der Rest ist jetzt auch geprüft" not in shown
    assert 'id="chat-cap"' not in shown
    add_message(app, chat_id, "event", code="judging_stopped", left_out="chat_cap", cap="0.50")
    shown = german.get(path).text
    assert texts["chat_judged.none"] in text_of(shown)
    assert texts["chat_judged.chat_cap"] in text_of(shown)
    assert 'id="chat-cap"' in shown
    german.post(f"{path}/cap", data={"seen": "0.50"})
    assert 'id="chat-cap"' not in german.get(path).text
    assert chats_of(app).get(chat_id, 1).state == "idle"


def test_the_card_of_a_website_that_is_there_already(app: FastAPI, ben: TestClient) -> None:
    draft = SourceDraft("website", start_url="https://neu.example/blog/", name="New blog")
    source_id = sources_of(app).create(draft, 1)
    chat_id = new_chat(app, user_id=2)
    add_card(app, chat_id, "source", SOURCE_CARD, user_id=2)
    page = ben.get(f"/chats/{chat_id}").text
    assert "This website is here already" in text_of(page)
    assert f'href="/sources/{source_id}">New blog</a>' in page


# What runs, and what a card has made


def test_a_file_is_loaded_down_in_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    card = add_card(app, chat_id, "file", {"format": "json"}, source_id=source_id)
    part = german.post(f"/proposals/{card}/confirm", headers=HTMX).text
    assert "gleich geht es los" in text_of(part)
    assert f'hx-get="/proposals/{card}"' in part  # until it is ready
    part = _with_file(app, german, card)
    exports = app.state.exports
    (made,) = exports.list_exports(source_id)
    assert f'href="/exports/{made.id}/file" download' in part
    assert made.file_name in part
    assert "data-poll" not in part
    exports.remove(made.id)
    assert "gibt es nicht mehr" in text_of(german.get(f"/chats/{chat_id}").text)
    assert german.get(f"/proposals/{card}").headers["location"].startswith(f"/chats/{chat_id}")


def test_what_runs_is_shown_and_stopped_in_the_chat(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    source_id = add_website(app, database)
    sources_of(app).decide_node(source_id, "school.example/", "", True)
    chat_id = new_chat(app, source_id=source_id)
    path = f"/chats/{chat_id}/column"
    assert 'class="jobs"' not in german.get(path, headers=HTMX).text
    run_id = sources_of(app).start_run(source_id, 1, only_unread=False)
    pages = sources_of(app).card(source_id).selected

    page = german.get(path, headers=HTMX).text
    assert f"Wartet 0 von {pages} Seiten fertig" in text_of(page)  # there is no worker
    assert f'id="chat-reading-{run_id}-stop"' in page
    assert "every 5s" in page
    app.state.jobs.pause("reading", run_id)
    page = german.get(path, headers=HTMX).text
    assert "Angehalten" in text_of(page)
    # Its buttons are those of the list of all jobs, and lead back to the chat.
    assert f'id="chat-reading-{run_id}-resume"' in page
    assert f'action="/jobs/reading/{run_id}/resume"' in page
    data = {"next": f"/chats/{chat_id}"}
    answer = german.post(f"/jobs/reading/{run_id}/resume", data=data)
    assert answer.headers["location"] == f"/chats/{chat_id}"
    assert app.state.jobs.get("reading", run_id).can_pause

    # Only what belongs to the source of this chat.
    other = add_website(app, database, name="Other")
    foreign = new_chat(app, source_id=other)
    assert "chat-reading" not in german.get(f"/chats/{foreign}/column", headers=HTMX).text

    stop = f"/jobs/reading/{run_id}/stop"
    assert german.post(stop, data={"sure": "yes"}, headers=HTMX).status_code == 204
    assert app.state.jobs.get("reading", run_id).state == "cancelled"
    assert "chat-reading" not in german.get(path, headers=HTMX).text


def test_while_the_chat_waits_for_the_search(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    """One line with its progress. Its button stops the search; another one only the waiting."""
    source_id = add_website(app, database)
    chat_id = new_chat(app, source_id=source_id)
    add_discovery(database, app.state.now, source_id, state="running", found=7, finished_at=None)
    search = app.state.discoveries.latest(source_id).id
    set_chat(app, chat_id, state="waiting", waits_for={"discovery": search})
    page = german.get(f"/chats/{chat_id}/column", headers=HTMX).text
    assert text_of(page).count("7 Seiten gefunden") == 1
    assert f'id="chat-search-{search}-stop"' in page
    assert "Weiter chatten, Suche läuft weiter" in text_of(page)
    german.post(f"/chats/{chat_id}/stop")
    assert app.state.jobs.get("search", search).can_stop
    assert chats_of(app).get(chat_id, 1).state == "idle"
    german.post(f"/jobs/search/{search}/stop", data={"sure": "yes"})
    assert app.state.jobs.get("search", search).state == "cancelled"


def test_the_card_of_a_changed_set(
    app: FastAPI, database: Database, llm: FakeLlm, german: TestClient
) -> None:
    set_id = app.state.metadata.create(parse_definition(SET_CARD["definition"]), "Rezepte", "", 1)
    changes = [
        {"key": "neu", "field": {"key": "neu", "label": {"de": "Portionen"}, "type": "integer"}},
        {
            "key": "dauer",
            "field": {
                **{"key": "dauer", "label": {"de": "Kochzeit", "en": "Duration"}},
                **{"type": "integer", "required": True},
            },
        },
        {"key": "zutaten"},
    ]
    chat_id = new_chat(app)
    card = add_card(app, chat_id, "set_change", {"set_id": set_id, "changes": changes})
    shown = text_of(german.get(f"/chats/{chat_id}").text)
    assert "Neu Portionen" in shown
    assert "Entfernt Zutaten" in shown
    assert "Geändert Dauer" in shown
    assert "heißt jetzt „Kochzeit“" in shown
    assert "Pflichtfeld" in shown
    assert "Vorlage" not in shown
    part = text_of(german.post(f"/proposals/{card}/confirm", headers=HTMX).text)
    assert "Erledigt" in part  # its state is clear

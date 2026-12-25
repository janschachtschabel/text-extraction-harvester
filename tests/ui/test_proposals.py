"""The card of a proposal: correct it, confirm it, and what happens when it is over."""

import re
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from fakes.llm import FakeLlm
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.proposals.kinds import Line, Selection
from harvester.sources.errors import SourceBusyError
from harvester.sources.models import Source
from harvester.sources.service import FoundPage, SourceService
from harvester.ui.i18n import CATALOGUES
from selection.test_service import verdicts
from ui.chatting import add_card
from ui.conftest import text_of
from ui.judging import card_id, connect, line_of, selection_of, suggest
from ui.source_data import (
    HTMX,
    SITE,
    add_website,
    decisions,
    names,
    page_ids,
    sources_of,
    ticks,
    titles,
)
from ui.test_chat import new_chat

HOST = "school.example"
PAGES = [
    *(FoundPage(f"{SITE}blog/{n}", "link", f"Blog {n}") for n in range(5)),
    *(FoundPage(f"{SITE}shop/{n}", "link", f"Shop {n}") for n in range(3)),
    *(FoundPage(f"{SITE}wer/{n}", "link", f"Wer {n}") for n in range(4)),
    FoundPage(f"{SITE}misc/gut", "link", "<script>alert(1)</script>"),
    *(FoundPage(f"{SITE}misc/{n}", "link", f"Misc {n}") for n in range(2)),
]


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        fake.reply = verdicts(blog="take", shop="leave", misc="mixed", wer="unsure")
        yield fake


@pytest.fixture
def source_id(app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm) -> int:
    connect(app, llm)
    return add_website(app, database, PAGES)


@pytest.fixture
def proposal_id(app: FastAPI, ben: TestClient, source_id: int) -> int:
    return card_id(suggest(app, ben, source_id, wish="Alle Artikel"))


def ticked(database: Database, source_id: int) -> dict[str, set[str]]:
    """The pages by their decision."""
    found: dict[str, set[str]] = {}
    for url, decision in decisions(database, source_id).items():
        found.setdefault(decision, set()).add(url.removeprefix(SITE))
    return found


def card_end(card: str) -> str:
    """What stands with the buttons, below all lines."""
    return text_of(card[card.index('class="proposal-end"') :])


def test_the_card(app: FastAPI, ben: TestClient, source_id: int, proposal_id: int) -> None:
    page = ben.get(f"/sources/{source_id}").text
    text = text_of(page)
    assert "6 of 15 pages in 2 areas" in text
    assert "Wanted: Alle Artikel" in text
    # As a tree, with what is not clear first.
    card = page[page.index('id="suggestion"') : page.index('id="tree"')]
    assert names(card) == [HOST, "wer", "blog", "misc", "shop"]
    assert "1 area is not clear" in text_of(card)
    assert re.search(r">wer</span> <span class=\"pill pill-warn\">Not sure<", card)
    assert "Still open: 1 area, 4 pages." in card_end(card)  # beside the button
    assert ticks(card) == {
        f"Read {HOST}": "mixed",
        "Read wer (unsure, not decided yet)": "mixed",
        "Read blog": "true",
        "Read shop": "false",
        "Read misc": "mixed",
    }
    assert "Blog 0 · Blog 1 · Blog 2" in text


def test_folders_without_a_line_are_named(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm
) -> None:
    connect(app, llm)
    names = [f"{one}{two}" for one in "abcdefgh" for two in "abcdefghij"]
    pages = [FoundPage(f"{SITE}{one}/{n}", "link", "T") for one in names for n in "xyz"]
    llm.reply = verdicts(**dict.fromkeys((HOST.partition(".")[0], *names), "take"))
    source_id = add_website(app, database, pages)
    proposal_id = card_id(suggest(app, ben, source_id, wish="Alle Artikel"))
    rest = line_of(app, proposal_id, f"{HOST}/")
    text = text_of(ben.get(f"/sources/{source_id}").text)
    assert (rest.folders, rest.choice) == (21, "ask")
    listed = ", ".join(rest.folder_names)
    assert f"21 folders in it without a line of their own: {listed} …" in text


def test_a_line_and_a_page_are_corrected(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    base, path = f"/proposals/{proposal_id}", f"/sources/{source_id}"
    lines = {one: line_of(app, proposal_id, f"{HOST}/{one}/").number for one in ("shop", "misc")}
    answer = ben.post(f"{base}/choose", data={"choice": f"{lines['shop']} take"})
    assert answer.headers["location"] == f"{path}#suggestion"
    page = ben.get(path).text
    assert "9 of 15 pages in 3 areas" in text_of(page)
    link = f"{base}/lines/{lines['misc']}"
    assert f'href="{link}"' in page

    pages = ben.get(link).text
    assert "<script>alert" not in pages
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pages
    assert pages.count('<span class="reason">Nein</span>') == 2
    ids = page_ids(database, source_id)
    good, other = ids[f"{SITE}misc/gut"], ids[f"{SITE}misc/0"]
    line = {"line": str(lines["misc"])}
    answer = ben.post(f"{base}/choose", data=line | {"page": f"{good} leave"})
    assert answer.headers["location"] == f"{link}#pages"
    part = ben.post(f"{base}/choose", data=line | {"page": f"{other} take"}, headers=HTMX).text
    assert "<html" not in part
    assert ticks(part)["Read Misc 0"] == "true"
    assert ticks(part)["Read <script>alert(1)</script>"] == "false"

    ben.post(f"{base}/confirm", data={})
    now = ticked(database, source_id)
    assert now["selected"] == {
        *(f"blog/{n}" for n in range(5)),
        *(f"shop/{n}" for n in range(3)),
        "misc/0",
    }
    assert now["rejected"] == {"misc/gut", "misc/1"}


def test_the_tick_of_a_mixed_line_goes_round(
    app: FastAPI, ben: TestClient, source_id: int, proposal_id: int
) -> None:
    number = line_of(app, proposal_id, f"{HOST}/misc/").number
    seen = []
    page = ben.get(f"/sources/{source_id}").text
    for _ in range(4):
        tick = re.search(
            rf'id="line-{proposal_id}-{number}-tick"[^>]*aria-checked="(\w+)"[^>]*value="(.*?)"',
            page,
        )
        assert tick
        seen.append(tick[1])
        page = ben.post(
            f"/proposals/{proposal_id}/choose", data={"choice": tick[2]}, headers=HTMX
        ).text
        assert "<html" not in page
    assert seen == ["mixed", "true", "false", "mixed"]


def test_unsure_untouched_stays_open(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    ben.post(f"/proposals/{proposal_id}/confirm", data={})
    now = ticked(database, source_id)
    assert now["open"] == {f"wer/{n}" for n in range(4)}
    assert now["selected"] == {*(f"blog/{n}" for n in range(5)), "misc/gut"}
    # The second click finds it done.
    answer = ben.post(f"/proposals/{proposal_id}/confirm", data={})
    assert answer.status_code == 303
    page = ben.get(answer.headers["location"]).text
    assert "Taken over: 6 pages selected" in text_of(page)


def test_nothing_is_said_to_be_open_once_it_is_decided(
    app: FastAPI, ben: TestClient, source_id: int, proposal_id: int
) -> None:
    line = line_of(app, proposal_id, f"{HOST}/wer/").number
    ben.post(f"/proposals/{proposal_id}/choose", data={"choice": f"{line} leave"})
    page = ben.get(f"/sources/{source_id}").text
    assert "Still open" not in card_end(page)
    assert "Not sure" not in text_of(page)
    card = page[page.index('id="suggestion"') : page.index('id="tree"')]
    assert names(card)[1] == "wer"  # it stays where it was


def test_decline(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    answer = ben.post(f"/proposals/{proposal_id}/decline", data={})
    page = ben.get(answer.headers["location"]).text
    assert 'id="proposal-' not in page
    assert 'id="suggest-wish"' in page
    assert set(ticked(database, source_id)) == {"open"}
    answer = ben.post(f"/proposals/{proposal_id}/confirm", data={})
    assert answer.status_code == 409
    assert CATALOGUES["en"]["proposal_state.declined"] in answer.text


def test_expired_card(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    base = f"/proposals/{proposal_id}"
    sources_of(app).decide_node(source_id, f"{HOST}/shop/", "", take=True)
    answer = ben.post(f"{base}/confirm", data={})
    assert answer.status_code == 409
    reason = CATALOGUES["en"]["proposal_problem.changed"]
    assert reason in answer.text
    number = line_of(app, proposal_id, f"{HOST}/blog/").number
    assert ben.post(f"{base}/choose", data={"choice": f"{number} leave"}).status_code == 409
    assert ben.get(f"{base}/lines/{number}").status_code == 303
    page = ben.get(f"/sources/{source_id}").text
    assert reason in page
    assert f'id="proposal-{proposal_id}-confirm"' not in page
    # The same as a part of a page, where it says so by itself.
    part = ben.post(f"{base}/confirm", data={}, headers=HTMX)
    assert (part.status_code, reason in part.text) == (200, True)

    answer = ben.post(f"{base}/refresh", data={})
    page = ben.get(answer.headers["location"]).text
    assert "6 of 15 pages" in text_of(page)
    assert ben.post(f"{base}/confirm", data={}).status_code == 303
    assert ticked(database, source_id)["rejected"] >= {"shop/0"}


def test_foreign_card_is_404(
    app: FastAPI,
    anna: TestClient,
    ben: TestClient,
    database: Database,
    clock: Clock,
    source_id: int,
) -> None:
    with database.write() as session:
        chat = Chat(user_id=1, title="C", state="idle", created_at=clock(), active_at=clock())
        session.add(chat)
        session.flush()
        line = Line(number=1, node=f"{HOST}/blog/", verdict="take", choice="take")
        added = app.state.proposals.add(
            *(session, "selection", Selection(lines=(line,))),
            **{"source_id": source_id, "by": 1, "chat_id": chat.id},
        )
    for action in ("confirm", "decline", "refresh", "choose"):
        data = {"choice": "1 take"}
        assert ben.post(f"/proposals/{added}/{action}", data=data).status_code == 404, action
        assert ben.post(f"/proposals/999/{action}", data=data).status_code == 404, action
    assert ben.get(f"/proposals/{added}/lines/1").status_code == 404
    # Nor is it on the page of the source, where the chat of the admin has nothing to do.
    assert f"proposal-{added}" not in anna.get(f"/sources/{source_id}").text
    answer = anna.post(f"/proposals/{added}/confirm", data={}, headers=HTMX)
    assert answer.headers["hx-trigger"] == "selection-changed"
    assert "Taken over: 5 pages selected" in text_of(answer.text)


@pytest.mark.parametrize("sent", ["", "x take", "1", "1 now", "99 take"])
def test_a_choice_that_makes_no_sense(ben: TestClient, proposal_id: int, sent: str) -> None:
    path = f"/proposals/{proposal_id}/choose"
    assert ben.post(path, data={"choice": sent}).status_code == 404


def test_it_leads_back_only_to_our_pages(ben: TestClient, proposal_id: int, source_id: int) -> None:
    path = f"/proposals/{proposal_id}/refresh"
    assert ben.post(path, data={"next": "/chats/3"}).headers["location"] == "/chats/3"
    for foreign in ("//evil.example", "https://evil.example", "/\\evil.example"):
        answer = ben.post(path, data={"next": foreign})
        assert answer.headers["location"] == f"/sources/{source_id}#suggestion"


def test_a_refusal_leaves_it_open(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    def busy(*_: object, **__: object) -> None:
        raise SourceBusyError

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SourceService, "apply_selection", busy)
        answer = ben.post(f"/proposals/{proposal_id}/confirm", data={})
    assert answer.status_code == 409
    assert CATALOGUES["en"]["proposal_problem.busy"] in answer.text
    assert ben.post(f"/proposals/{proposal_id}/confirm", data={}).status_code == 303


def test_misfits(app: FastAPI, ben: TestClient, database: Database, source_id: int) -> None:
    sources_of(app).decide_node(source_id, f"{HOST}/misc/", "", take=True)
    page = suggest(app, ben, source_id, among="selected", misfit="Termine")
    assert "Leave out 2 pages" in text_of(page)
    assert "check_fit" not in page
    card = page[page.index('id="suggestion"') : page.index('id="tree"')]
    assert ticks(card) == {f"Keep {HOST}": "false", "Keep misc": "false"}
    assert "Only this" not in text_of(card)  # which would leave nobody knows what
    proposal_id = card_id(page)
    number = line_of(app, proposal_id, f"{HOST}/misc/").number
    kept = page_ids(database, source_id)[f"{SITE}misc/1"]
    data = {"line": str(number), "page": f"{kept} take"}
    ben.post(f"/proposals/{proposal_id}/choose", data=data)
    ben.post(f"/proposals/{proposal_id}/confirm", data={})
    now = ticked(database, source_id)
    assert (now["selected"], now["rejected"]) == ({"misc/gut", "misc/1"}, {"misc/0"})


def test_the_check_while_reading(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    path = f"/sources/{source_id}"

    def is_ticked() -> bool:
        found = re.search(r'<input[^>]*name="check_fit"[^>]*>', ben.get(path).text)
        assert found
        return " checked" in found[0]

    assert not is_ticked()  # it needs the language model of the source
    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True))
    assert is_ticked()
    ben.post(f"/proposals/{proposal_id}/confirm", data={"asks_fit": "1", "check_fit": "on"})
    source = sources_of(app).get(source_id)
    assert (source.wish, source.check_fit) == ("Alle Artikel", True)
    assert 'id="fit-off"' in ben.get(path).text
    ben.post(f"{path}/check-fit", data={"on": ""})
    assert not sources_of(app).get(source_id).check_fit


def test_the_tick_of_the_check_is_what_was_chosen(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, proposal_id: int
) -> None:
    path = f"/sources/{source_id}"

    def next_card() -> tuple[int, bool]:
        page = suggest(app, ben, source_id, wish="Alle Artikel")
        found = re.search(r'<input[^>]*name="check_fit"[^>]*>', page)
        assert found
        return card_id(page), " checked" in found[0]

    def switch_ai(on: bool) -> None:
        with database.write() as session:
            session.execute(update(Source).values(llm_enabled=on))

    assert "new or have changed" in text_of(ben.get(path).text)
    # Without the AI of the source nobody could choose it, so that is no answer.
    ben.post(f"/proposals/{proposal_id}/confirm", data={"asks_fit": "1"})
    switch_ai(True)
    card, is_ticked = next_card()
    assert is_ticked
    ben.post(f"/proposals/{card}/confirm", data={"asks_fit": "1", "check_fit": "on"})

    switch_ai(False)  # only for now
    card, is_ticked = next_card()
    assert is_ticked
    ben.post(f"/proposals/{card}/confirm", data={"asks_fit": "1", "check_fit": "on"})
    switch_ai(True)
    assert sources_of(app).get(source_id).check_fit

    ben.post(f"{path}/check-fit", data={"on": ""})
    card, is_ticked = next_card()
    assert not is_ticked
    ben.post(f"/proposals/{card}/confirm", data={"asks_fit": "1"})
    assert not sources_of(app).get(source_id).check_fit


def test_many_single_pages(
    app: FastAPI, ben: TestClient, database: Database, llm: FakeLlm, source_id: int
) -> None:
    site = [FoundPage(f"{SITE}viel/{n:03}", "link", f"Seite {n:03}") for n in range(120)]
    source_id = add_website(app, database, site)
    llm.reply = verdicts(viel="mixed")
    proposal_id = card_id(suggest(app, ben, source_id, wish="x"))
    link = f"/proposals/{proposal_id}/lines/{line_of(app, proposal_id, f'{HOST}/viel/').number}"
    assert len(titles(ben.get(link).text)) == 50
    last = ben.get(f"{link}?page=3").text
    assert titles(last)[-1] == "Seite 119"
    page_id = page_ids(database, source_id)[f"{SITE}viel/119"]
    data = {"line": link.rpartition("/")[2], "at": "3", "page": f"{page_id} take"}
    answer = ben.post(f"/proposals/{proposal_id}/choose", data=data)
    assert answer.headers["location"] == f"{link}?page=3#pages"
    assert ticks(ben.get(answer.headers["location"]).text)["Read Seite 119"] == "true"
    answer = ben.get(f"{link}?page=2&rows=25")
    assert answer.headers["location"] == f"{link}?page=3"


# The tree


def a_line(number: int, folder: str, verdict: Any = "take", origin: str = "", **more: Any) -> Line:
    values: dict[str, Any] = {"node": f"{HOST}/{folder}", "origin": origin, "verdict": verdict}
    values |= {"choice": verdict if verdict in ("take", "leave") else "ask"}
    return Line(number=number, **(values | {"pages": 10, "reason": f"R{number}"} | more))


FLAT = (
    a_line(1, "", "take", "sitemap:portal-sitemap.xml", pages=1000),
    a_line(2, "", "take", "sitemap:portal-sitemap2.xml", pages=700, reason="R1"),
    a_line(3, "", "take", "sitemap:post-sitemap.xml", pages=300),
    a_line(4, "", "leave", "wordpress:posts", pages=200),
    a_line(5, "", "leave", "sitemap:category-sitemap.xml", pages=50),
    a_line(6, "", "unsure", "sitemap:post_tag-sitemap.xml", pages=40),
    a_line(7, "", "leave", pages=5),
    a_line(8, "a/", "take", pages=8),
    a_line(9, "a/b/c/", "leave", pages=7),
    a_line(10, "d/e/", "take", pages=6),
)


@pytest.fixture
def flat(app: FastAPI, source_id: int) -> tuple[int, int]:
    """The card of a chat of Ben, with this chat."""
    chat_id = new_chat(app, source_id=source_id, user_id=2)
    payload = Selection(lines=FLAT, wish="Artikel").model_dump()
    card = add_card(app, chat_id, "selection", payload, source_id=source_id, user_id=2)
    return card, chat_id


def choices(app: FastAPI, card: int) -> str:
    """T: take, l: leave, ?: ask."""
    lines = selection_of(app, card, 2).lines
    return "".join({"take": "T", "leave": "l", "ask": "?"}[one.choice] for one in lines)


def test_lines_as_a_tree(app: FastAPI, ben: TestClient, flat: tuple[int, int]) -> None:
    card, _ = flat
    page = ben.get(f"/proposals/{card}", headers=HTMX).text
    assert names(page) == [
        *(HOST, "Overview pages", "Tags", "Categories"),
        *("Portal", "Posts", "Part 1", "Part 2", "a", "Everything else in it", "b/c"),
        *("d/e", "Everything else in it"),
    ]
    assert 'title="portal-sitemap.xml, portal-sitemap2.xml">Portal<' in page
    assert page.count(">R1<") == 1  # two files, one reason
    states = ticks(page)
    assert states["Read Portal"] == "true"
    assert states["Read Posts"] == states["Read a"] == "mixed"
    assert states["Read Overview pages"] == "mixed"
    assert "300 of 500 pages" in text_of(page)


@pytest.mark.parametrize(
    ("sent", "after"),
    [
        ({"tree": "take"}, "TTTTTTTTTT"),
        ({"tree": "leave"}, "llllllllll"),
        ({"branch": f"leave {HOST}/ ~portal"}, "llTll?lTlT"),
        ({"branch": f"take {HOST}/ ~/lists"}, "TTTlTTlTlT"),
        ({"branch": f"leave {HOST}/a/ "}, "TTTll?lllT"),
        ({"branch": f"take {HOST}/ "}, "TTTTTTTTTT"),
        ({"only": f"{HOST}/ ~portal"}, "TTllllllll"),
        ({"only": f"{HOST}/a/"}, "lllllllTTl"),
        ({"only": "9"}, "llllllllTl"),
    ],
)
def test_many_lines_at_once(
    app: FastAPI, ben: TestClient, flat: tuple[int, int], sent: dict[str, str], after: str
) -> None:
    card, chat_id = flat
    assert choices(app, card) == "TTTll?lTlT"
    part = ben.post(f"/proposals/{card}/choose", data=sent, headers=HTMX)
    assert part.status_code == 200
    assert " open>" not in part.text  # the script opens what the reader had open
    assert choices(app, card) == after
    answer = ben.post(f"/proposals/{card}/choose", data=sent)
    assert answer.headers["location"] == f"/chats/{chat_id}#chat-proposal-{card}"


@pytest.mark.parametrize(
    "sent",
    [
        *({"tree": "x"}, {"branch": "take"}, {"branch": f"x {HOST}/ "}, {"only": "99"}),
        *({"only": "nowhere/"}, {"branch": f"take {HOST}/ ~video"}, {}),
    ],
)
def test_rows_that_are_not_there(
    app: FastAPI, ben: TestClient, flat: tuple[int, int], sent: dict[str, str]
) -> None:
    assert ben.post(f"/proposals/{flat[0]}/choose", data=sent).status_code == 404
    assert choices(app, flat[0]) == "TTTll?lTlT"


def test_none_is_none_also_for_single_pages(
    app: FastAPI, ben: TestClient, proposal_id: int, source_id: int
) -> None:
    """The tick of a line brings back what the model has said; these buttons mean what they say."""
    path = f"/proposals/{proposal_id}/choose"
    ben.post(path, data={"tree": "leave"})
    page = ben.get(f"/sources/{source_id}").text
    assert "None of the 15 pages" in text_of(page)
    ben.post(path, data={"tree": "take"})
    assert "15 of 15 pages" in text_of(ben.get(f"/sources/{source_id}").text)


def test_the_card_of_a_chat_beside_its_tree(
    app: FastAPI, ben: TestClient, database: Database, source_id: int, flat: tuple[int, int]
) -> None:
    """The page of the source has the tree of the chat, for whoever comes from there."""
    card, _ = flat
    way = f"/sources/{source_id}?proposal={card}"
    short = ben.post(f"/proposals/{card}/choose", data={"tree": "take", "shown": "compact"})
    assert short.status_code == 303
    data = {"choice": "1 take", "shown": "compact"}
    part = ben.post(f"/proposals/{card}/choose", data=data, headers=HTMX).text
    assert names(part) == []
    assert f'href="{way}#suggestion"' in part
    assert f'id="chat-proposal-{card}-confirm"' in part
    assert "Wanted: Artikel" in text_of(part)

    assert f"proposal-{card}" not in ben.get(f"/sources/{source_id}").text
    page = ben.get(way).text
    assert f'id="proposal-{card}-lines"' in page
    assert f'name="next" value="{way}"' in page
    data = {"tree": "leave", "shown": "page", "next": way}
    answer = ben.post(f"/proposals/{card}/choose", data=data)
    assert answer.headers["location"] == f"{way}#proposal-{card}"
    # It stays while the page loads itself again.
    data = {"next": way}
    part = ben.post(f"/sources/{source_id}/view", data=data, headers=HTMX).text
    assert f'id="proposal-{card}-lines"' in part
    answer = ben.post(f"/proposals/{card}/confirm", data={"next": way, "shown": "page"})
    assert answer.headers["location"] == f"{way}#proposal-{card}"
    assert "Taken over" in text_of(ben.get(way).text)
    # Nobody else sees it.
    for wrong in ("999", "x", str(2**80)):
        assert ben.get(f"/sources/{source_id}?proposal={wrong}").status_code == 200


def test_the_tree_of_a_foreign_chat_is_not_shown(
    anna: TestClient, source_id: int, flat: tuple[int, int]
) -> None:
    page = anna.get(f"/sources/{source_id}?proposal={flat[0]}").text
    assert f"proposal-{flat[0]}" not in page.replace(f"proposal={flat[0]}", "")


@pytest.mark.xdist_group("measured")
def test_a_card_with_many_lines_is_fast(app: FastAPI, ben: TestClient, source_id: int) -> None:
    chat_id = new_chat(app, source_id=source_id, user_id=2)
    lines = tuple(a_line(n, f"a{n % 9}/b{n % 40}/c{n}/") for n in range(1, 201))
    payload = Selection(lines=lines).model_dump()
    card = add_card(app, chat_id, "selection", payload, source_id=source_id, user_id=2)
    begun = time.process_time()
    for n in range(1, 11):
        data = {"choice": f"{n} leave"}
        ben.post(f"/proposals/{card}/choose", data=data, headers=HTMX)
    seconds = (time.process_time() - begun) / 10
    print(seconds)
    assert seconds < 0.5

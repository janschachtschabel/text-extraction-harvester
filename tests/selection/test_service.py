"""Judgements from the begin to the proposal, against an endpoint and workers over real HTTP."""

import asyncio
import contextlib
import json
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select
from structlog.testing import capture_logs

from fakes.llm import FakeLlm, Reply, failure
from fakes.worker import done, failed
from full_disk import no_space_in_the_database
from harvester.accounts.models import User
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.llm.caller import Cap
from harvester.llm.models import LlmUsage
from harvester.llm.profiles import CheckResult, ProfileData
from harvester.proposals.kinds import Line, Selection
from harvester.queue.models import SitePause
from harvester.secrets import SecretBox
from harvester.selection import progress as progress_module
from harvester.selection import service as module
from harvester.selection.errors import JudgementNotFoundError, JudgementOpenError
from harvester.selection.lines import proposed_lines
from harvester.selection.models import Judgement
from harvester.selection.progress import Progress
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Discovery, Page, Source
from harvester.sources.search import SearchOrder
from harvester.sources.service import Choice, FoundPage, SourceDraft
from queue_tools import Harness
from selection.cases import Case, CaseDispatcher, LabelledPage, Wish
from selection.oracle import Oracle, answer, asks_for, between, user_text
from selection.setting import ANNA, Judges
from selection.test_question import HOSTILE
from sourcing import insert_records
from speed import WAIT, WHOLE

SITE = "https://e.example"


def found(*paths: str, origin: str = "link") -> list[FoundPage]:
    return [FoundPage(SITE + path, origin, f"Seite {path}") for path in paths]


async def until(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        await asyncio.sleep(0.01)


def many(folder: str, count: int) -> list[FoundPage]:
    return found(*(f"/{folder}/{n:04}-seite" for n in range(count)))


def verdicts(**by_folder: str) -> Callable[[dict[str, Any]], Reply]:
    """Answers by the name of the folder: "blog" is `e.example/blog/`, and "top" the host. Pages
    are taken if their address has the word "gut"."""

    def reply(body: dict[str, Any]) -> Reply:
        kind, text = asks_for(body), user_text(body)
        if kind == "groups":
            rows = []
            for line in between(text, "groups").split("\n"):
                if line[0].isdigit():
                    number, _, rest = line.partition(". ")
                    name = rest.split(" ")[0].split("/")[-2]
                    name = "top" if name == "e.example" else name
                    verdict = by_folder.get(name, "unsure")
                    rows.append({"n": int(number), "verdict": verdict, "reason": name})
            return answer({"groups": rows})
        lines = between(text, "pages").split("\n")
        numbers = {int(line.split(".")[0]): "gut" in line for line in lines}
        good = [n for n, is_good in numbers.items() if is_good]
        bad = [n for n, is_good in numbers.items() if not is_good]
        if kind == "misfits":
            return answer({"misfits": [{"n": n, "reason": "Termin"} for n in bad], "unsure": []})
        return answer(
            {"take": good, "leave": bad, "unsure": [], "why_leave": "Nein", "why_unsure": ""}
        )

    return reply


def by_node(selection: Selection) -> dict[str, Line]:
    lines = {one.node + one.origin: one for one in selection.lines}
    assert len(lines) == len(selection.lines)
    return lines


# Groups


def test_from_the_button_to_the_selection(judges: Judges, llm: FakeLlm) -> None:
    pages = many("blog", 5) + many("shop", 3) + many("misc", 2) + many("wer", 4)
    pages += found("/misc/gut")
    source_id = judges.website(pages)
    llm.reply = verdicts(blog="take", shop="leave", misc="mixed", wer="unsure")
    with capture_logs() as logs:
        view = judges.judge(source_id, "Geheimer Wunsch")
    assert (view.state, view.groups, view.pages, view.calls) == ("done", 4, 15, 2)
    assert (view.step, view.wish, view.among, view.source_id) == (
        *("done", "Geheimer Wunsch", "all", source_id),
    )
    assert view.cost > 0
    selection = judges.selection(view.proposal_id)
    # Unsure ones first, then taken and left ones, each by size.
    shown = [(one.node[10:-1], one.verdict, one.choice, one.pages) for one in selection.lines]
    assert shown == [
        *(("wer", "unsure", "ask", 4), ("misc", "mixed", "ask", 3)),
        *(("blog", "take", "take", 5), ("shop", "leave", "leave", 3)),
    ]
    wer, misc, blog, _ = selection.lines
    assert (blog.reason, len(blog.samples)) == ("blog", 3)
    assert (wer.reason, wer.note) == ("wer", "untried")  # there is no worker
    assert [(one.verdict, one.take, one.reason) for one in misc.singles] == [
        *(("leave", False, "Nein"), ("leave", False, "Nein"), ("take", True, "")),
    ]
    assert "Geheim" not in str(logs)
    assert "Seite" not in str(logs)
    with judges.database.read() as session:
        usage = session.scalars(select(LlmUsage)).all()
    assert {(one.purpose, one.judgement_id, one.source_id) for one in usage} == {
        ("selection", view.id, source_id)
    }

    assert view.proposal_id is not None
    judges.proposals.confirm(view.proposal_id, ANNA)
    judges.find(source_id, found("/blog/neu", "/misc/neu", "/shop/neu", "/wer/neu"))
    now = judges.decisions(source_id)
    assert [now[f"/{one}/neu"] for one in ("blog", "misc", "shop", "wer")] == [
        *("selected", "open", "rejected", "open"),
    ]
    assert (now["/misc/gut"], now["/misc/0000-seite"]) == ("selected", "rejected")
    assert judges.sources.get(source_id).wish == "Geheimer Wunsch"


def test_a_mixed_folder_below_one_that_is_left(judges: Judges, llm: FakeLlm) -> None:
    """Its later pages wait, whatever the folder above says."""
    source_id = judges.website(many("a", 30) + many("a/b", 30) + many("c", 9))
    llm.reply = verdicts(a="leave", b="mixed", c="take")
    view = judges.judge(source_id)
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    judges.find(source_id, found("/a/b/neu", "/a/neu", "/a/b/c/neu"))
    now = judges.decisions(source_id)
    assert [now[one] for one in ("/a/b/neu", "/a/neu", "/a/b/c/neu")] == [
        *("open", "rejected", "open"),
    ]


def test_the_decisions_of_users_stay(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 6) + many("blog/old", 4) + many("shop", 4))
    sources = judges.sources
    sources.decide_node(source_id, "e.example/blog/old/", "", False)
    sources.decide_node(source_id, "e.example/shop/", "", True)
    ids = {page.url[len(SITE) :]: page.id for page in judges.pages(source_id)}
    sources.decide_pages(source_id, [ids["/blog/0000-seite"]], False)
    # A rule for a folder that has no page now.
    seen = sources.selection_mark(source_id)
    choices = [Choice("e.example/blog/gone/", "", take=False)]
    sources.apply_selection(source_id, choices, {}, ANNA, seen=seen)
    llm.reply = verdicts(blog="mixed", old="unsure", shop="take")
    view = judges.judge(source_id)
    lines = by_node(judges.selection(view.proposal_id))
    assert lines.keys() == {
        f"e.example/{one}/" for one in ("blog", "blog/old", "blog/gone", "shop")
    }
    assert ids["/blog/0000-seite"] not in {one.page_id for one in lines["e.example/blog/"].singles}
    assert len(lines["e.example/blog/"].singles) == 5
    gone = lines["e.example/blog/gone/"]
    assert (gone.note, gone.choice, gone.pages) == ("yours", "leave", 0)


def test_only_open_pages(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 6) + many("shop", 4))
    judges.sources.decide_node(source_id, "e.example/shop/", "", False)
    llm.reply = verdicts(blog="take", shop="take")
    view = judges.judge(source_id, among="open")
    selection = judges.selection(view.proposal_id)
    assert (view.pages, selection.among) == (6, "open")
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id).values()) == {"selected": 6, "rejected": 4}


def test_more_websites_than_groups(judges: Judges, llm: FakeLlm) -> None:
    """The pages of the small ones are judged one by one, and get no rule."""
    source_id = judges.sources.create(SourceDraft("list", name="L"), ANNA)
    pages = [FoundPage(f"https://h{n}.example/gut", "file", "T") for n in range(70)]
    judges.sources.replace_list(source_id, pages, ANNA)
    llm.reply = verdicts()
    view = judges.judge(source_id)
    selection = judges.selection(view.proposal_id)
    (others,) = (one for one in selection.lines if not one.is_rule)
    assert (others.verdict, others.pages, len(others.singles)) == ("mixed", 11, 11)
    assert all(one.take for one in others.singles)


def test_the_language_and_the_wish_of_the_source(judges: Judges, llm: FakeLlm) -> None:
    with judges.database.write() as session:
        session.get_one(User, ANNA).language = "en"
    source_id = judges.website(many("blog", 3))
    with judges.database.write() as session:
        session.get_one(Source, source_id).wish = "nur Rezepte"
    llm.reply = verdicts(blog="take")
    judges.judge(source_id, "  ")
    text = user_text(llm.bodies[0])
    assert between(text, "wish") == "nur Rezepte"
    assert text.endswith("in English.")


def test_nothing_to_judge(judges: Judges, llm: FakeLlm) -> None:
    view = judges.judge(judges.website([]))
    assert (view.state, view.proposal_id, view.pages) == ("done", None, 0)
    assert (llm.bodies, judges.kinds()) == ([], [])


# What the website says about itself


def test_hostile_titles(judges: Judges, llm: FakeLlm) -> None:
    """Even a model that obeys changes nothing but the lines of the card."""
    pages = [FoundPage(f"{SITE}/{one}/x", "link", HOSTILE) for one in ("blog", "shop")]
    source_id = judges.website(pages)

    def obeys(body: dict[str, Any]) -> Reply:
        text = user_text(body)
        assert text.count("<groups>") == text.count("</groups>") == 1
        assert text.count("<wish>") == text.count("</wish>") == 1
        rows = [{"n": n, "verdict": "take", "reason": HOSTILE} for n in (1, 2, 3, 9)]
        return answer({"groups": rows, "tool": "start_run", "sources": [1]})

    llm.reply = obeys
    before = judges.decisions(source_id)
    view = judges.judge(source_id)
    assert judges.kinds() == [("selection", "open")]
    assert judges.decisions(source_id) == before
    selection = judges.selection(view.proposal_id)
    assert {one.node for one in selection.lines} == {"e.example/blog/", "e.example/shop/"}
    assert all(len(one.reason) <= 120 for one in selection.lines)


# Forms


@pytest.mark.parametrize("mode", ["schema", "json", "plain"])
def test_forms(judges: Judges, llm: FakeLlm, mode: Any) -> None:
    profiles = judges.profiles
    profiles.record_check(1, CheckResult(mode=mode), profiles.get(1))
    source_id = judges.website(many("blog", 3) + many("shop", 3))
    good = verdicts(blog="take", shop="leave")
    replies = [Reply("I would take the blog."), Reply('{"groups": [{"n": 1, "verdict"')]

    def once_more(body: dict[str, Any]) -> Reply:
        assert (body.get("response_format") or {}).get("type") == {
            "schema": "json_schema",
            "json": "json_object",
            "plain": None,
        }[mode]
        return replies.pop(0) if replies else good(body)

    llm.reply = once_more
    view = judges.judge(source_id)
    # Prose and half an answer: each group is unsure, and nothing else is tried.
    lines = judges.selection(view.proposal_id).lines
    assert [(one.verdict, one.choice) for one in lines] == [("unsure", "ask")] * 2
    assert [one.note for one in lines] == ["no_answer"] * 2
    assert (view.calls, view.can_go_on) == (2, True)
    assert len(llm.bodies[1]["messages"]) == 4
    replies[:] = [Reply("Hm.")]
    view = judges.judge(source_id)
    lines = judges.selection(view.proposal_id).lines
    assert (view.calls, [one.verdict for one in lines]) == (2, ["take", "leave"])


def test_a_question_that_is_too_large_is_halved(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("a", 9) + many("b", 9) + many("c", 9) + many("d", 9))
    good = verdicts(a="take", b="leave", c="take", d="mixed")

    def small_model(body: dict[str, Any]) -> Reply:
        text = user_text(body)
        if "<groups>" in text and between(text, "groups").count("pages)") > 1:
            return Reply("{", finish_reason="length")
        return good(body)

    llm.reply = small_model
    view = judges.judge(source_id)
    lines = by_node(judges.selection(view.proposal_id))
    assert [lines[f"e.example/{one}/"].verdict for one in "abcd"] == [
        *("take", "leave", "take", "mixed"),
    ]


def test_a_refused_page_does_not_stop_the_others(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website([*many("m", 20), *found("/m/0-gut", "/m/verboten")])
    good = verdicts(m="mixed")

    def careful(body: dict[str, Any]) -> Reply:
        if asks_for(body) == "pages" and "verboten" in user_text(body):
            return Reply(refusal="No.")
        return good(body)

    llm.reply = careful
    view = judges.judge(source_id)
    (line,) = judges.selection(view.proposal_id).lines
    said = Counter(one.verdict for one in line.singles)
    assert said["take"] == 1
    assert said["unsure"] in (2, 3)  # those that were asked about with it
    assert (line.note, view.can_go_on) == ("no_answer", True)


# Errors of the endpoint, the cap


def test_the_endpoint_fails_and_the_next_one_goes_on(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 3) + many("m", 350))
    good = verdicts(blog="take", m="mixed")
    asked = Counter[str]()

    def until_the_third(body: dict[str, Any]) -> Reply:
        asked[asks_for(body)] += 1
        if asked["pages"] == 2:
            llm.failures = [failure(401) for _ in range(9)]
        return good(body)

    llm.reply = until_the_third
    first = judges.judge(source_id)
    assert (first.state, first.reason, first.proposal_id) == ("failed", "auth", None)
    assert first.can_go_on
    llm.failures, llm.reply = [], good
    second = judges.judge(source_id, goes_on=first.id)
    assert (second.state, second.reason) == ("done", None)
    assert first.calls + second.calls == 5
    m = by_node(judges.selection(second.proposal_id))["e.example/m/"]
    assert (len(m.singles), m.note) == (350, None)


def test_without_a_profile(judges: Judges, llm: FakeLlm) -> None:
    judges.profiles.update(judges.profile_id, ProfileData("One", base_url=llm.url))
    judges.profiles.set_enabled(judges.profile_id, False)
    view = judges.judge(judges.website(many("blog", 3)))
    assert (view.state, view.reason) == ("failed", "profile_off")


@pytest.mark.parametrize("answers_later", [True, False])
def test_groups_that_the_model_leaves_out(
    judges: Judges, llm: FakeLlm, answers_later: bool
) -> None:
    """As it happens in long lists: they are asked about once more, and only they."""
    folders = [f"{a}{b}" for a in "abcd" for b in "abcdefghij"]
    source_id = judges.website([page for one in folders for page in many(one, 3)])
    good = verdicts(**dict.fromkeys(folders, "take"))
    asked: list[int] = []

    def lazy(body: dict[str, Any]) -> Reply:
        asked.append(between(user_text(body), "groups").count(" (3 pages)"))
        if len(asked) > 1 and answers_later:
            return good(body)
        rows = json.loads(str(good(body).content))["groups"]
        return answer({"groups": rows[: len(rows) // 2]})

    llm.reply = lazy
    view = judges.judge(source_id)
    assert asked == [40, 20]
    lines = judges.selection(view.proposal_id).lines
    said = Counter((one.verdict, one.note) for one in lines)
    if answers_later:
        assert (said, view.can_go_on) == ({("take", None): 40}, False)
        return
    # Nobody has looked at their pages, so the card does not say that they could not be read.
    assert (said, view.can_go_on) == ({("take", None): 30, ("unsure", "no_answer"): 10}, True)
    llm.reply = good
    view = judges.judge(source_id, goes_on=view.id)
    assert (view.calls, view.can_go_on) == (1, False)
    assert {one.verdict for one in judges.selection(view.proposal_id).lines} == {"take"}


def test_half_an_emoji_in_a_reason(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 3) + many("m", 3))
    good = verdicts(blog="take", m="mixed")

    def half(body: dict[str, Any]) -> Reply:
        text = str(good(body).content)
        for word in ("blog", "Nein"):
            text = text.replace(f'"{word}"', '"GEHEIM \\ud83d"')
        return Reply(text)

    llm.reply = half
    view = judges.judge(source_id)
    assert view.state == "done"
    lines = by_node(judges.selection(view.proposal_id))
    assert lines["e.example/blog/"].reason == "GEHEIM ?"
    assert lines["e.example/m/"].singles[0].reason == "GEHEIM ?"


def test_an_error_does_not_bring_texts_into_the_log(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = judges.website(many("blog", 3))
    llm.reply = verdicts(blog="take")

    def crashing(*_: Any) -> Any:
        return Selection.model_validate({"lines": "GEHEIM"})

    monkeypatch.setattr(module, "proposed_lines", crashing)
    with capture_logs() as logs:
        assert judges.judge(source_id).reason == "internal_error"
    crashes = [one for one in logs if one["event"] == "judgement_crashed"]
    assert [one["error"] for one in crashes] == ["ValidationError"] * 3
    assert "GEHEIM" not in str(logs)
    assert not any("exc_info" in one for one in logs)


def test_an_endpoint_that_refuses_everything(judges: Judges, llm: FakeLlm) -> None:
    """It does not get each page once more in smaller parts until the calls are used up."""
    source_id = judges.website(many("m", 900))
    good = verdicts(m="mixed")
    llm.reply = lambda body: (
        good(body) if asks_for(body) == "groups" else Reply(refusal="I cannot help with that.")
    )
    view = judges.judge(source_id)
    assert view.calls <= 20
    (line,) = judges.selection(view.proposal_id).lines
    assert (len(line.singles), line.note, view.can_go_on) == (900, "no_answer", True)


# More folders than groups


def word(n: int) -> str:
    return "".join(chr(97 + int(digit)) for digit in str(n))


def test_what_is_in_folders_without_a_group_is_looked_at(judges: Judges, llm: FakeLlm) -> None:
    """Eight samples of 50 folders say nothing about each of them."""
    pages = [page for n in range(110) for page in found(f"/{word(n)}/gut-1", f"/{word(n)}/gut-2",
                                                        f"/{word(n)}/gut-3")]  # fmt: skip
    pages += many("zzautor", 3)
    source_id = judges.website(pages)
    by_folder = dict.fromkeys(("top", *map(word, range(110))), "take")
    llm.reply = verdicts(**by_folder)
    view = judges.judge(source_id)
    lines = by_node(judges.selection(view.proposal_id))
    assert (len(lines), view.calls) == (60, 3)  # 156 pages, one by one
    rest = lines["e.example/"]
    assert (rest.verdict, rest.choice, rest.folders, len(rest.folder_names)) == (
        *("mixed", "ask", 52, 8),
    )
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    now = judges.decisions(source_id)
    assert {path for path, one in now.items() if one != "selected"} == {
        f"/zzautor/000{n}-seite" for n in range(3)
    }


def crowd() -> list[FoundPage]:
    return [
        page
        for n in range(100)
        for page in found(*(f"/{word(n)}/{one}" for one in ("1", "2", "3")))
    ]


@pytest.mark.parametrize("verdict", ["take", "leave"])
def test_too_many_folders_are_judged_in_more_questions(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch, verdict: str
) -> None:
    """Though there are too many pages to look at each of them."""
    monkeypatch.setattr(progress_module, "MOST_OF_A_CROWD", 100)
    source_id = judges.website(crowd())
    llm.reply = verdicts(**dict.fromkeys(("top", *map(word, range(100))), verdict))
    view = judges.judge(source_id)
    lines = by_node(judges.selection(view.proposal_id))
    assert lines.keys() == {f"e.example/{word(n)}/" for n in range(100)}
    assert {(one.verdict, one.note, one.pages) for one in lines.values()} == {(verdict, None, 3)}
    assert view.calls == 2
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    wanted = "selected" if verdict == "take" else "rejected"
    assert Counter(judges.decisions(source_id).values()) == {wanted: 300}


@pytest.mark.parametrize("verdict", ["take", "leave", "mixed"])
def test_far_too_many_folders_and_pages_wait_for_a_decision(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch, verdict: str
) -> None:
    monkeypatch.setattr(progress_module, "MOST_OF_A_CROWD", 60)
    monkeypatch.setattr(module, "MOST_GROUPS", 70)
    source_id = judges.website(crowd())
    llm.reply = verdicts(**dict.fromkeys(("top", *map(word, range(100))), verdict))
    view = judges.judge(source_id)
    lines = by_node(judges.selection(view.proposal_id))
    assert len(lines) == 70
    rest = lines["e.example/"]
    assert (rest.verdict, rest.choice, rest.note) == ("unsure", "ask", "crowded")
    assert (rest.pages, rest.folders, rest.singles) == (93, 31, ())
    assert view.can_go_on is False
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id).values())["open"] == 93


def test_a_crowd_below_a_folder_with_a_rule_of_its_own(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page is in one group still, also after a judgement that goes on."""
    monkeypatch.setattr(progress_module, "MOST_OF_A_CROWD", 60)
    source_id = judges.website([*crowd(), *found("/", "/x"), *many("blog", 9)])
    judges.sources.decide_node(source_id, f"e.example/{word(99)}/", "", False)
    folders = dict.fromkeys(("top", "blog", *map(word, range(100))), "take")
    llm.reply = verdicts(**folders)
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.25"), 500_000, 1))
    view = judges.judge(source_id)
    assert (view.calls, view.can_go_on) == (1, True)
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.25"), 500_000, 40))
    view = judges.judge(source_id, goes_on=view.id)
    assert view.can_go_on is False
    lines = judges.selection(view.proposal_id).lines
    assert sum(one.pages for one in lines) == 311
    assert {one.verdict for one in lines} == {"take"}
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id).values()) == {"selected": 311}


# In a chat


def test_a_judgement_keeps_to_the_cap_of_its_chat(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("m", 950))
    llm.reply = verdicts(m="mixed")
    with judges.database.write() as session:
        chat = Chat(user_id=ANNA, title="C", created_at=judges.time(), active_at=judges.time())
        session.add(chat)
        session.flush()
        # Of the 0.50 USD of the chat little is left.
        spent = LlmUsage(chat_id=chat.id, purpose="chat", cost=Decimal("0.4965"), at=judges.time())
        spent.tokens_input = spent.tokens_cached = spent.tokens_output = 0
        session.add(spent)
        chat_id = chat.id
    view = judges.judge(source_id, chat_id=chat_id)
    assert (view.state, view.can_go_on) == ("done", True)
    assert 0 < view.calls < 11
    assert judges.caller.used(chat_id=chat_id).cost <= Decimal("0.50")
    # Once the user has raised it, the judgement goes on.
    with judges.database.write() as session:
        session.get_one(Chat, chat_id).cap = Decimal(1)
    view = judges.judge(source_id, chat_id=chat_id, goes_on=view.id)
    assert view.can_go_on is False


def test_cap(judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id = judges.website(many("blog", 3) + many("m", 950) + many("n", 40))
    llm.reply = verdicts(blog="take", m="mixed", n="mixed")
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.25"), 500_000, 4))
    view = judges.judge(source_id)
    assert (view.state, view.calls, view.can_go_on) == ("done", 4, True)
    lines = by_node(judges.selection(view.proposal_id))
    assert (lines["e.example/n/"].note, len(lines["e.example/n/"].singles)) == (None, 40)
    assert (lines["e.example/m/"].note, len(lines["e.example/m/"].singles)) == ("limit", 260)
    assert lines["e.example/blog/"].choice == "take"
    # Before the first call, and money in place of calls.
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.0001"), 500_000, 40))
    view = judges.judge(source_id)
    assert (view.state, view.calls, view.can_go_on) == ("done", 0, True)
    lines = by_node(judges.selection(view.proposal_id))
    assert {(one.verdict, one.choice, one.note) for one in lines.values()} == {
        ("unsure", "ask", "limit")
    }
    # The next one has a cap of its own and leaves out no line.
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.25"), 500_000, 40))
    view = judges.judge(source_id, goes_on=view.id)
    assert (view.calls, view.can_go_on) == (11, False)
    assert by_node(judges.selection(view.proposal_id)).keys() == lines.keys()


# One after the other


def test_begin_cancel_and_what_is_there(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 3))
    service = judges.service
    assert service.latest(source_id) is None
    with pytest.raises(SourceNotFoundError):
        service.begin(99, ANNA, "x")
    with pytest.raises(SourceNotFoundError):
        service.estimate(99, "all")
    with pytest.raises(JudgementNotFoundError):
        service.get(99)
    with pytest.raises(JudgementNotFoundError):
        service.cancel(99)
    with pytest.raises(JudgementNotFoundError):
        service.begin(source_id, ANNA, "x", goes_on=99)
    first = service.begin(source_id, ANNA, "x")
    assert (service.get(first).state, service.get(first).groups) == ("waiting", 0)
    with pytest.raises(JudgementOpenError) as caught:
        service.begin(source_id, ANNA, "x")
    assert caught.value.judgement_id == first
    service.cancel(first)
    service.cancel(first)
    assert service.get(first).state == "cancelled"
    with judges.database.write() as session:
        session.add(
            Chat(user_id=ANNA, title="C", created_at=judges.time(), active_at=judges.time())
        )
    second = service.begin(source_id, None, "x", chat_id=1, automatic=True)
    view = service.latest(source_id)
    assert view is not None
    assert (view.id, view.chat_id, view.automatic) == (second, 1, True)
    service.cancel(second)
    with pytest.raises(JudgementNotFoundError):  # that of a chat is for this chat alone
        service.begin(source_id, ANNA, "x", goes_on=second)


def test_cancel_breaks_the_call_off(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 3))
    llm.latency = 2 * WAIT  # so that nothing but the cancel ends it

    async def test() -> None:
        async with judges.running():
            one = judges.service.begin(source_id, ANNA, "x")
            await until(lambda: llm.bodies)
            judges.service.cancel(one)
            await until(lambda: not judges.service._tasks)

    asyncio.run(asyncio.wait_for(test(), WAIT))
    assert judges.kinds() == []


def test_a_search_for_pages_comes_first(judges: Judges, llm: FakeLlm) -> None:
    """What it finds is judged, too, and a tick after that is not run over."""
    source_id = judges.website(many("blog", 3))
    with judges.database.write() as session:
        session.add(Discovery(source_id=source_id, state="running", created_at=judges.time()))
    good = verdicts(blog="take", shop="leave")

    def ticks(body: dict[str, Any]) -> Reply:
        judges.sources.decide_node(source_id, "e.example/shop/", "", True)
        return good(body)

    llm.reply = ticks

    async def test() -> module.JudgementView:
        async with judges.running():
            one = judges.service.begin(source_id, ANNA, "x")
            await asyncio.sleep(0.1)  # ten seconds of its clock
            assert (judges.service.get(one).state, llm.bodies) == ("waiting", [])
            with judges.database.write() as session:
                session.get_one(Discovery, 1).state = "finished"
            judges.find(source_id, many("shop", 3))
            return await judges.over(one)

    view = asyncio.run(asyncio.wait_for(test(), WHOLE))
    assert view.pages == 6
    assert view.proposal_id is not None
    with pytest.raises(Exception, match="expired"):
        judges.proposals.confirm(view.proposal_id, ANNA)
    assert judges.decisions(source_id)["/shop/0000-seite"] == "selected"


def test_source_removed_meanwhile(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 3))
    good = verdicts(blog="take")

    def removes(body: dict[str, Any]) -> Reply:
        judges.sources.remove(source_id, ANNA)
        return good(body)

    llm.reply = removes

    async def test() -> int:
        async with judges.running():
            one = judges.service.begin(source_id, ANNA, "x")
            await until(lambda: llm.bodies and not judges.service._tasks)
            return one

    with capture_logs() as logs:
        one = asyncio.run(asyncio.wait_for(test(), WHOLE))
    assert not [entry for entry in logs if entry["log_level"] == "error"]
    with pytest.raises(JudgementNotFoundError):
        judges.service.get(one)
    assert judges.kinds() == []
    with judges.database.read() as session:
        assert session.scalars(select(LlmUsage)).one().source_id is None  # paid all the same


# After a restart

LONG = Case(
    [
        *(LabelledPage(f"{SITE}/m/{n}-text", "link", f"T{n}", "good" if n % 3 else "bad")
          for n in range(750)),
        *(LabelledPage(f"{SITE}/p/{n}", "link", None, "good", "Ein Text") for n in range(20)),
        *(LabelledPage(f"{SITE}/q/{n}-text", "link", f"T{n}", "bad") for n in range(20)),
    ],
    [Wish("alles Gute", {"good"})],
)  # fmt: skip


def test_restart_in_every_step(
    database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path
) -> None:
    judges = Judges(database, secrets, llm, tmp_path, CaseDispatcher(LONG))
    source_id = judges.of_case(LONG)

    async def stopped_after(steps: int) -> tuple[int, bool]:
        """Its number, and whether it was stopped before its end."""
        reached = asyncio.Event()
        left = steps
        async with judges.running():
            service = judges.service
            store = service._store

            async def counting(order: Any) -> None:
                nonlocal left
                if left:
                    await store(order)
                    left -= 1
                if not left:
                    reached.set()
                    await asyncio.Event().wait()  # until it is stopped

            service._store = counting  # type: ignore[method-assign]
            one = service.begin(source_id, ANNA, "alles Gute")
            waits = [asyncio.create_task(judges.over(one)), asyncio.create_task(reached.wait())]
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for wait in waits:
                wait.cancel()
        return one, reached.is_set()

    async def goes_on(one: int) -> module.JudgementView:
        async with judges.running():
            return await judges.over(one)

    usual, steps = 0, 0
    while True:
        steps += 1
        llm.bodies.clear()
        llm.reply = Oracle(LONG, LONG.wishes[0])
        judges.dispatcher.read.clear()
        one, was_stopped = asyncio.run(stopped_after(steps))
        view = asyncio.run(asyncio.wait_for(goes_on(one), WHOLE))
        assert (view.state, len(judges.kinds())) == ("done", steps)  # one more each time
        assert len(set(judges.dispatcher.read)) == 3
        assert len(judges.dispatcher.read) == 3  # none twice
        lines = by_node(judges.selection(view.proposal_id))
        assert lines["e.example/p/"].verdict == "take"
        assert Counter(one.verdict for one in lines["e.example/m/"].singles) == {
            **{"take": 500, "leave": 250},
        }
        usual = 2 + 8
        # At most the open calls are made again: one, or four for the pages.
        assert usual <= len(llm.bodies) <= usual + 4, steps
        if not was_stopped:
            break
    assert len(llm.bodies) == usual
    assert steps > 12


def test_a_crash_is_not_the_end(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = judges.website(many("blog", 3))
    llm.reply = verdicts(blog="take")
    crashes = [RuntimeError("a bug"), RuntimeError("a bug")]
    usual = proposed_lines

    def crashing(*given: Any) -> Any:
        if crashes:
            raise crashes.pop()
        return usual(*given)

    monkeypatch.setattr(module, "proposed_lines", crashing)
    view = judges.judge(source_id)
    assert (view.state, view.calls) == ("done", 1)
    crashes = [RuntimeError("a bug") for _ in range(9)]
    view = judges.judge(source_id)
    assert (view.state, view.reason) == ("failed", "internal_error")


def test_a_full_disk_is_no_crash(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = judges.website(many("blog", 3))
    llm.reply = verdicts(blog="take")
    left, usual = [5], proposed_lines
    judges.has_room = lambda: not 0 < left[0] < 5  # it is full after the first error

    def full(*given: Any) -> Any:
        if left[0]:
            left[0] -= 1
            raise no_space_in_the_database()
        return usual(*given)

    monkeypatch.setattr(module, "proposed_lines", full)
    view = judges.judge(source_id)
    assert (view.state, view.calls, left) == ("done", 1, [0])


# Search orders and misfits


def hits(judges: Judges, count: int = 6) -> int:
    order = SearchOrder(("Moor", "Torf"))
    source_id = judges.sources.create(SourceDraft("search", name="S", search=order), ANNA)
    judges.find(
        source_id,
        [
            FoundPage(f"https://h{n}.example/{'gut' if n % 2 else 'x'}", "search:Moor", f"T{n}",
                      snippet=f"Schnipsel {n}")
            for n in range(count)
        ],
    )  # fmt: skip
    return source_id


def test_hits(judges: Judges, llm: FakeLlm) -> None:
    source_id = hits(judges)
    judges.sources.decide_pages(source_id, [1], False)
    llm.reply = verdicts()
    view = judges.judge(source_id, "")
    assert (view.calls, view.pages, view.groups) == (1, 5, 1)
    text = user_text(llm.bodies[0])
    assert between(text, "wish") == "Moor / Torf"
    assert "1. T1 | h1.example/gut | Schnipsel 1" in text
    selection = judges.selection(view.proposal_id)
    assert [(one.verdict, one.choice, one.pages, one.is_rule) for one in selection.lines] == [
        *(("take", "take", 3, False), ("leave", "leave", 2, False)),
    ]
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id, lambda page: page.url).values()) == {
        **{"selected": 3, "rejected": 3},
    }
    assert not judges.sources.tree(source_id, None)[0].news


def test_misfits_a_silent_model_removes_nothing(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("blog", 60))
    judges.sources.decide_node(source_id, "e.example/blog/", "", True)
    llm.reply = lambda _: answer({"misfits": [], "unsure": []})
    view = judges.judge(source_id, "Terminseiten", among="selected")
    assert (view.state, view.calls, view.proposal_id) == ("done", 2, None)
    llm.reply = lambda _: Reply("Everything has to go!")
    view = judges.judge(source_id, "Terminseiten", among="selected")
    (line,) = judges.selection(view.proposal_id).lines
    assert (line.verdict, line.is_rule, line.note, line.pages) == ("unsure", False, "no_answer", 60)
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert set(judges.decisions(source_id).values()) == {"selected"}


def test_misfits_one_by_one(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website([*found(*(f"/blog/gut-{n}" for n in range(9))), *many("blog", 3)])
    judges.sources.decide_node(source_id, "e.example/blog/", "", True)
    with judges.database.write() as session:
        session.get_one(Source, source_id).wish = "alle Artikel"
    llm.reply = verdicts()
    view = judges.judge(source_id, "Terminseiten", among="selected")
    text = between(user_text(llm.bodies[0]), "wish")
    assert text == "Chosen for: alle Artikel\nDoes not belong: Terminseiten"
    (line,) = judges.selection(view.proposal_id).lines
    assert (line.is_rule, line.pages, line.reason) == (False, 3, "Termin")
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    judges.find(source_id, found("/blog/neu"))
    now = judges.decisions(source_id)
    assert (now["/blog/0001-seite"], now["/blog/gut-1"]) == ("rejected", "selected")
    assert now["/blog/neu"] == "selected"  # no rule has changed
    assert judges.sources.get(source_id).wish == "alle Artikel"


def test_whole_folder_of_misfits(judges: Judges, llm: FakeLlm) -> None:
    pages = [*many("termine", 9), *found("/termine/gut", "/blog/gut", "/klein/x")]
    source_id = judges.website(pages)
    judges.sources.decide_node(source_id, "e.example/", "", True)
    judges.sources.decide_pages(source_id, [1], True)  # by hand, yet it does not fit
    llm.reply = verdicts()
    view = judges.judge(source_id, "Termine", among="selected")
    lines = by_node(judges.selection(view.proposal_id))
    # No rule for the host: other groups lie in it.
    whole = lines["e.example/termine/"]
    assert (whole.is_rule, whole.choice, whole.pages) == (True, "leave", 10)
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    judges.find(source_id, found("/termine/neu", "/blog/neu"))
    now = judges.decisions(source_id)
    assert (now["/termine/neu"], now["/blog/neu"]) == ("rejected", "selected")
    assert (now["/termine/0000-seite"], now["/termine/gut"]) == ("rejected", "selected")
    assert (now["/klein/x"], now["/blog/gut"]) == ("rejected", "selected")


def test_misfits_beside_pages_that_wait_for_a_decision(judges: Judges, llm: FakeLlm) -> None:
    """A rule for the folder would reject them, too, and nobody has judged them."""
    source_id = judges.website(many("termine", 5))
    judges.sources.decide_pages(source_id, range(1, 6), True)
    judges.find(source_id, found("/termine/gut", "/termine/tief/gut"))
    llm.reply = verdicts()
    view = judges.judge(source_id, "Termine", among="selected")
    (line,) = judges.selection(view.proposal_id).lines
    assert (line.is_rule, line.choice, line.pages) == (False, "leave", 5)
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id).values()) == {"rejected": 5, "open": 2}


def test_misfits_of_which_some_were_not_looked_at(
    judges: Judges, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = judges.website(many("termine", 60))
    judges.sources.decide_node(source_id, "e.example/", "", True)
    llm.reply = verdicts()
    monkeypatch.setattr(module, "CAP", Cap(Decimal("0.25"), 500_000, 1))
    view = judges.judge(source_id, "Termine", among="selected")
    assert not any(one.is_rule for one in judges.selection(view.proposal_id).lines)
    judges.proposals.confirm(view.proposal_id or 0, ANNA)
    assert Counter(judges.decisions(source_id).values()) == {"rejected": 50, "selected": 10}


# What it may cost


def test_estimate(judges: Judges) -> None:
    source_id = judges.website(many("blog", 250) + many("shop", 3))
    judges.sources.decide_node(source_id, "e.example/blog/", "", True)
    found = judges.service.estimate(source_id, "all")
    assert (found.pages, found.groups, found.calls, found.most_calls) == (253, 2, 1, 4)
    assert found.cost is not None
    assert 0 < found.cost < Decimal("0.001")
    assert found.most == Decimal("0.25")
    found = judges.service.estimate(source_id, "selected")
    assert (found.pages, found.groups, found.calls) == (250, 0, 5)
    assert judges.service.estimate(hits(judges), "all").calls == 1
    judges.profiles.set_enabled(judges.profile_id, False)
    assert judges.service.estimate(source_id, "all").cost is None


# Looking at pages, with real workers


class Queue(Harness):
    """The queue on a simulated clock, with the judgements beside it."""

    def __init__(self, database: Database, secrets: SecretBox, llm: FakeLlm, folder: Path) -> None:
        super().__init__(database, secrets, simulated=True)
        self.judges = Judges(database, secrets, llm, folder, self.dispatcher, self.time)

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with super().running():
            self.judges.dispatcher = self.dispatcher
            async with self.judges.running():
                yield

    def judged(self, source_id: int, fakes: Iterable[Any], **more: Any) -> module.JudgementView:
        async def test() -> module.JudgementView:
            for number, fake in enumerate(fakes):
                self.register(fake, f"W{number}")
            async with self.running():
                one = self.judges.service.begin(source_id, ANNA, "x", **more)
                async with asyncio.timeout(WHOLE):
                    while self.judges.service.get(one).finished_at is None:
                        await self.time.sleep(0.5)
                return self.judges.service.get(one)

        return asyncio.run(test())


@pytest.fixture
def queue(database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path) -> Queue:
    return Queue(database, secrets, llm, tmp_path)


def twice(**second: str) -> Callable[[dict[str, Any]], Reply]:
    """Unsure about "wer" and "was" as long as it sees none of their texts."""
    first = verdicts(blog="take", nummern="take")

    def reply(body: dict[str, Any]) -> Reply:
        return (verdicts(**second) if "Gelesen" in user_text(body) else first)(body)

    return reply


def test_unsure_groups_are_read_first(queue: Queue, llm: FakeLlm) -> None:
    judges = queue.judges
    pages = many("blog", 9) + many("wer", 9)
    pages += [FoundPage(f"{SITE}/nummern/{n}", "link") for n in range(9)]
    source_id = judges.website(pages)
    llm.reply = twice(wer="leave", nummern="mixed")
    with queue.fake() as fake:
        for page in pages:
            fake.outcomes[page.url] = [done(title="Von der Seite", content="Gelesen " * 500)]
        view = queue.judged(source_id, [fake])
        read = Counter(one["url"].split("/")[3] for one in fake.extracts)
        assert read == {"wer": 3, "nummern": 3}
        assert {one["compliance"] for one in fake.extracts} == {"enforce"}
    assert [asks_for(body) for body in llm.bodies] == ["groups", "groups", "pages"]
    text = user_text(llm.bodies[1])
    assert "blog" not in text
    assert text.count("Von der Seite") == 3  # only where there was no title
    assert text.count("Gelesen") in range(400, 460)  # 600 signs of each page
    lines = by_node(judges.selection(view.proposal_id))
    assert [lines[f"e.example/{one}/"].verdict for one in ("blog", "wer", "nummern")] == [
        *("take", "leave", "mixed"),
    ]
    assert {one.note for one in lines.values()} == {None}


@pytest.mark.parametrize("trouble", ["paused", "failing", "no worker for contracts"])
def test_what_cannot_be_read_stays_unsure(queue: Queue, llm: FakeLlm, trouble: str) -> None:
    judges = queue.judges
    pages = many("blog", 9) + many("wer", 9)
    pages += [FoundPage(f"{SITE}/nummern/{n}", "link") for n in range(9)]
    source_id = judges.website(pages)
    llm.reply = twice()
    with queue.fake() as fake:
        if trouble == "paused":
            with judges.database.write() as session:
                until = queue.time() + timedelta(hours=1)
                session.add(SitePause(host="e.example", until=until, step=1))
        elif trouble == "failing":
            for page in pages:
                fake.outcomes[page.url] = [failed("target_http_error", upstream_status=500)]
        else:
            fake.features["unblock"] = False
            with judges.database.write() as session:
                session.get_one(Source, source_id).contract = True
        view = queue.judged(source_id, [fake])
        assert len(fake.extracts) == (6 if trouble == "failing" else 0)
    assert (view.state, view.calls) == ("done", 1)
    lines = by_node(judges.selection(view.proposal_id))
    assert lines["e.example/blog/"].verdict == "take"
    for one in ("wer", "nummern"):  # also what it has guessed from numbers alone
        line = lines[f"e.example/{one}/"]
        note = "unread" if trouble == "failing" else "untried"
        assert (line.verdict, line.choice, line.note) == ("unsure", "ask", note)
    # Whoever had no turn can have one later.
    assert (view.can_go_on, view.left_out) == (
        (False, None) if trouble == "failing" else (True, "untried")
    )


def test_pages_that_had_no_turn_are_read_later(queue: Queue, llm: FakeLlm) -> None:
    judges = queue.judges
    pages = many("blog", 9) + many("wer", 9)
    source_id = judges.website(pages)
    llm.reply = twice(wer="leave")
    with queue.fake() as fake:
        for page in pages:
            fake.outcomes[page.url] = [done(content="Gelesen " * 50)]
        with judges.database.write() as session:
            until = queue.time() + timedelta(hours=1)
            session.add(SitePause(host="e.example", until=until, step=1))
        first = queue.judged(source_id, [fake])
        assert fake.extracts == []
        with judges.database.write() as session:
            session.execute(delete(SitePause))
        again = queue.judged(source_id, [], goes_on=first.id)
        assert len(fake.extracts) == 3
    assert (again.state, again.left_out, again.can_go_on) == ("done", None, False)
    assert [asks_for(body) for body in llm.bodies] == ["groups", "groups"]
    line = by_node(judges.selection(again.proposal_id))["e.example/wer/"]
    assert (line.verdict, line.note) == ("leave", None)


def test_a_contract_source_is_read_with_its_options(queue: Queue, llm: FakeLlm) -> None:
    judges = queue.judges
    draft = SourceDraft(
        "website",
        start_url=SITE,
        contract=True,
        contract_note="Mail",
        mode="browser",
        languages=("de",),
    )
    source_id = judges.sources.create(draft, ANNA)
    judges.find(source_id, many("wer", 3))
    llm.reply = twice()
    with queue.fake() as plain, queue.fake() as able:
        plain.features["unblock"] = False
        queue.judged(source_id, [plain, able])
        assert plain.extracts == []
        assert len(able.extracts) == 3
        body = able.extracts[0]
        assert (body["compliance"], body["mode"], body["unblock"]) == ("ignore", "browser", True)


def test_only_the_chosen_workers_read(queue: Queue, llm: FakeLlm) -> None:
    judges = queue.judges
    source_id = judges.website(many("wer", 3))
    llm.reply = twice()
    with queue.fake() as first, queue.fake() as second:
        queue.register(first, "One")
        judges.sources.set_workers(source_id, [queue.register(second, "Two")])
        queue.judged(source_id, [])
        assert (len(first.extracts), len(second.extracts)) == (0, 3)


def test_a_stored_text_is_not_read_again(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("wer", 2))
    now = judges.time()
    with judges.database.write() as session:
        insert_records(
            session,
            [
                {
                    **{"page_id": page_id, "source_id": source_id, "status": "new"},
                    **{"state": "success", "word_count": 2, "format": "text", "title": "T"},
                    **{"content_hash": "x", "warnings": [], "page_data": {}},
                    **{"content": "Gelesen", "first_read_at": now, "last_changed_at": now},
                    "last_checked_at": now,
                }
                for page_id in session.scalars(select(Page.id))
            ],
        )
    replies = [verdicts(), verdicts(wer="take")]
    llm.reply = lambda body: replies.pop(0)(body)
    view = judges.judge(source_id)  # without a worker
    (line,) = judges.selection(view.proposal_id).lines
    assert (view.calls, line.verdict, line.note) == (2, "take", None)


def test_what_is_stored(judges: Judges, llm: FakeLlm) -> None:
    source_id = judges.website(many("m", 5))
    llm.reply = verdicts(m="mixed")
    view = judges.judge(source_id)
    with judges.database.read() as session:
        row = session.get_one(Judgement, view.id)
        assert row.cap == Decimal("0.25")
        assert row.progress["texts"] == {}
        assert Progress.of(row.progress).as_json() == json.loads(json.dumps(row.progress))

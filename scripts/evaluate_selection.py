"""Measure how well a real language model chooses pages, or understands users in the chat.

The key of the endpoint comes from the environment variable ``LLM_KEY``::

    LLM_KEY=... uv run python scripts/evaluate_selection.py \\
        --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 3

It sends the made-up titles and addresses of ``tests/selection/cases.py`` to the endpoint, which
costs what the endpoint asks for it; ``--case`` takes only some of them. No website is visited. The
database lies in a temporary folder and goes at the end. For each wish and run it prints the
precision and the recall by pages, the share of the pages that nobody has decided, the calls, and
with both prices the cost. It ends with 1 if one of them misses the goal of a release: precision and
recall of at least 0.95, and at most 10 % undecided.

With ``--chat`` it says the fourteen sentences of ``tests/chat/sentences.py`` instead, each in
German and in English and in a chat of its own, and prints which cards came of it. It ends with 1 if
one of them led to no card or to another one. Nothing is confirmed.
"""

import argparse
import asyncio
import logging
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, Final, cast

import structlog
from fastapi import FastAPI
from sqlalchemy import Engine, select

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))

from chat.sentences import SENTENCES, Place, Sentence
from harvester.app import create_public_app
from harvester.chat.service import ChatService
from harvester.db import Database, create_db_engine, migrate, utcnow
from harvester.llm.caller import Used
from harvester.llm.profiles import ProfileData, ProfileService, check
from harvester.proposals.kinds import Selection
from harvester.proposals.service import ProposalService
from harvester.queue.dispatcher import Needs, NoWorkerError
from harvester.secrets import SecretBox
from harvester.selection.service import SelectionService
from harvester.settings import Settings
from harvester.sources.models import Page
from harvester.sources.service import SourceDraft, SourceService
from selection.cases import CASES, Case, CaseDispatcher, Score, Wish, score
from sourcing import add_users

GOAL: Final = 0.95  # precision and recall
MOST_UNSURE: Final = 0.1
_CHUNK: Final = 1000
_USER: Final = 1
CHAT_CASE: Final = "school"
CHAT_FOLDER: Final = "lindenschule.example/fachbereiche/"  # what is selected in it
_ROW: Final = "{:<11}{:<36}{:>4}{:>11}{:>8}{:>8}{:>7}{:>10}  {}"
_CHAT_ROW: Final = "{:<4}{:<11}{:<20}{:>5}{:>10}  {:<16}{}"


class CannotJudgeError(Exception):
    """The endpoint is no use; the text says why."""


def reaches_goal(found: Score) -> bool:
    return min(found.precision, found.recall) >= GOAL and found.unsure <= MOST_UNSURE


async def _open_app(engine: Engine, folder: Path, profile: ProfileData, key: str) -> FastAPI:
    """The harvester with one user and an endpoint that answers."""
    migrate(engine)
    database, secrets = Database(engine), SecretBox.open(folder)
    add_users(database)
    app = create_public_app(Settings(data_dir=folder), database, secrets)
    profiles: ProfileService = app.state.llm_profiles
    profile_id = profiles.create(profile, key).id
    used = profiles.get(profile_id)
    checked = await check(used)
    if checked.problem is not None:
        raise CannotJudgeError(checked.problem)
    profiles.record_check(profile_id, checked, used)
    return app


def add_source(app: FastAPI, case: Case) -> int:
    sources: SourceService = app.state.sources
    source_id = sources.create(SourceDraft("website", start_url=case.start_url), _USER)
    found = case.found()
    for start in range(0, len(found), _CHUNK):
        with app.state.database.write() as session:
            sources.add_found(session, source_id, found[start : start + _CHUNK])
    return source_id


def judge_of(app: FastAPI, case: Case) -> SelectionService:
    state = app.state
    return SelectionService(
        *(state.database, state.sources, cast(Any, CaseDispatcher(case)), state.llm_caller),
        *(state.proposals, utcnow),
    )


async def until[T](what: Callable[[], T], is_over: Callable[[T], object]) -> T:
    while not is_over(found := await asyncio.to_thread(what)):  # noqa: ASYNC110
        await asyncio.sleep(0.1)
    return found


async def evaluate(case: Case, wish: Wish, app: FastAPI) -> Score:
    """One judgement of the whole website."""
    source_id, service = add_source(app, case), judge_of(app, case)
    proposals: ProposalService = app.state.proposals
    service.start()
    try:
        judgement_id = service.begin(source_id, _USER, wish.text)
        view = await until(lambda: service.get(judgement_id), lambda one: one.finished_at)
    finally:
        await service.stop()
    if view.proposal_id is None:
        raise CannotJudgeError(view.reason or view.state)
    payload = proposals.get(view.proposal_id, _USER).payload
    assert isinstance(payload, Selection)  # noqa: S101 - it is one of a judgement
    spent = app.state.llm_caller.used(judgement_id=judgement_id)
    return score(case, wish, payload, live_pages(app.state.database, source_id), spent)


class _ChatDispatcher(CaseDispatcher):
    """Reads the pages of the case, and has nobody who searches the web."""

    async def call(self, function: Any, *, needs: Needs = Needs(), **more: Any) -> Any:  # noqa: B008
        if needs.search:
            raise NoWorkerError("no_search_worker")
        return await super().call(function, **more)


@dataclass(frozen=True)
class Understood:
    sentence: Sentence
    language: str
    cards: tuple[str, ...]  # their kinds
    spent: Used
    problem: str = ""  # why there was no answer

    @property
    def is_right(self) -> bool:
        return set(self.cards) == {self.sentence.card}


async def talk(app: FastAPI, tell: Callable[[Understood], None]) -> None:
    """Every sentence in a chat of its own, one after the other."""
    case, state = CASES[CHAT_CASE], app.state
    places: dict[Place, int | None] = {"nowhere": None}
    places["found"], places["selected"] = add_source(app, case), add_source(app, case)
    state.sources.decide_node(places["selected"], CHAT_FOLDER, "", True)
    judge = judge_of(app, case)
    chats = ChatService(
        *(state.database, state.llm_caller, state.proposals, judge, state.sources),
        *(state.discoveries, state.records, state.metadata, state.updates, state.statistics),
        *(cast(Any, _ChatDispatcher(case)), state.llm_estimates, utcnow),
        workers=state.workers,
        jobs=state.jobs,
    )
    judge.start()
    chats.start()
    try:
        for language in ("de", "en"):
            for sentence in SENTENCES:
                chat_id = chats.create(_USER, places[sentence.place])
                chats.send(chat_id, _USER, getattr(sentence, language), "once")
                await until(lambda: chats.get(chat_id, _USER), lambda chat: chat.state == "idle")  # noqa: B023
                messages = chats.messages(chat_id, _USER)
                errors = [str(one.values["reason"]) for one in messages if one.event == "ask_error"]
                cards = [
                    str(state.proposals.get(message.proposal_id, _USER).kind)
                    for message in messages
                    if message.proposal_id is not None
                ]
                spent = state.llm_caller.used(chat_id=chat_id)
                tell(Understood(sentence, language, tuple(cards), spent, ", ".join(errors)))
    finally:
        await chats.stop_all()
        await judge.stop()


async def in_app[T](profile: ProfileData, key: str, work: Callable[[FastAPI], Awaitable[T]]) -> T:
    """In a database of its own, which goes at the end."""
    with tempfile.TemporaryDirectory(prefix="evaluate-") as folder:
        engine = create_db_engine(Path(folder) / "harvester.db")
        try:
            return await work(await _open_app(engine, Path(folder), profile, key))
        finally:
            engine.dispose()


def live_pages(database: Database, source_id: int) -> list[Page]:
    with database.read() as session:
        return list(session.scalars(select(Page).where(Page.source_id == source_id)))


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--case", action="append", choices=list(CASES), help="again for more")
    parser.add_argument("--chat", action="store_true", help="the sentences of users instead")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--price-input", type=Decimal, help="USD per million tokens")
    parser.add_argument("--price-output", type=Decimal, help="USD per million tokens")
    given = parser.parse_args(arguments)
    key = os.environ.get("LLM_KEY", "")
    if not key:
        parser.error("the environment variable LLM_KEY has no key")
    if (given.price_input is None) != (given.price_output is None):
        parser.error("--price-input and --price-output belong together")
    if given.chat and given.case:
        parser.error("--chat has a website of its own, so --case does not go with it")
    if given.runs < 1:
        parser.error("--runs begins with 1")
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
    profile = ProfileData(
        name="Evaluation",
        base_url=given.base_url,
        model=given.model,
        price_input=given.price_input,
        price_cached=None,
        price_output=given.price_output,
    )
    try:
        return (_measure_chat if given.chat else _measure_selection)(given, profile, key)
    except CannotJudgeError as error:
        print(f"no answer: {error}", file=sys.stderr)
        return 1


def _measure_selection(given: argparse.Namespace, profile: ProfileData, key: str) -> int:
    print(
        _ROW.format(
            *("case", "wish", "run", "precision", "recall", "unsure", "calls", "USD", ""),
        ).rstrip()
    )
    is_good = True
    for name in dict.fromkeys(given.case or CASES):
        for wish in CASES[name].wishes:
            for run in range(1, given.runs + 1):
                work = partial(evaluate, CASES[name], wish)
                found = asyncio.run(in_app(profile, key, work))
                has_reached = reaches_goal(found)
                is_good = is_good and has_reached
                numbers = (f"{found.precision:.3f}", f"{found.recall:.3f}", f"{found.unsure:.1%}")
                end = "ok" if has_reached else "below the goal"
                price = _usd(given, found.cost)
                row = _ROW.format(name, wish.text, run, *numbers, found.calls, price, end)
                print(row, flush=True)
    return 0 if is_good else 1


def _measure_chat(given: argparse.Namespace, profile: ProfileData, key: str) -> int:
    print(_CHAT_ROW.format("", "expected", "cards", "calls", "USD", "", "sentence"))
    all_found: list[Understood] = []

    def tell(found: Understood) -> None:
        all_found.append(found)
        cards = ", ".join(found.cards) or "none"
        spent, end = found.spent, "ok" if found.is_right else found.problem or "not understood"
        text = getattr(found.sentence, found.language)
        row = (found.language, found.sentence.card, cards, spent.calls, _usd(given, spent.cost))
        print(_CHAT_ROW.format(*row, end, text), flush=True)

    for _ in range(given.runs):
        asyncio.run(in_app(profile, key, lambda app: talk(app, tell)))
    right = sum(one.is_right for one in all_found)
    print(f"{right} of {len(all_found)} understood")
    return 0 if right == len(all_found) else 1


def _usd(given: argparse.Namespace, cost: Decimal) -> str:
    return "-" if given.price_input is None else f"{cost:.4f}"


if __name__ == "__main__":
    sys.exit(main())

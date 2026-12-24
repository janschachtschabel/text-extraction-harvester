"""Measure how well a real language model chooses pages, with the labelled websites of the tests.

The key of the endpoint comes from the environment variable ``LLM_KEY``::

    LLM_KEY=... uv run python scripts/evaluate_selection.py \\
        --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 3

It sends the made-up titles and addresses of ``tests/selection/cases.py`` to the endpoint, which
costs what the endpoint asks for it; ``--case`` takes only some of them. No website is visited. The
database lies in a temporary folder and goes at the end. For each wish and run it prints the
precision and the recall by pages, the share of the pages that nobody has decided, the calls, and
with both prices the cost. It ends with 1 if one of them misses the goal of a release: precision and
recall of at least 0.95, and at most 10 % undecided.
"""

import argparse
import asyncio
import logging
import os
import sys
import tempfile
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, cast

import structlog
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))

from harvester.app import create_public_app
from harvester.db import Database, create_db_engine, migrate, utcnow
from harvester.llm.profiles import ProfileData, ProfileService, check
from harvester.proposals.kinds import Selection
from harvester.proposals.service import ProposalService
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
_ROW: Final = "{:<11}{:<36}{:>4}{:>11}{:>8}{:>8}{:>7}{:>10}  {}"


class CannotJudgeError(Exception):
    """The endpoint is no use; the text says why."""


def reaches_goal(found: Score) -> bool:
    return min(found.precision, found.recall) >= GOAL and found.unsure <= MOST_UNSURE


async def evaluate(case: Case, wish: Wish, profile: ProfileData, key: str, folder: Path) -> Score:
    """One judgement of the whole website, in a database of its own."""
    engine = create_db_engine(folder / "harvester.db")
    try:
        migrate(engine)
        database, secrets = Database(engine), SecretBox.open(folder)
        add_users(database)
        app = create_public_app(Settings(data_dir=folder), database, secrets)
        sources: SourceService = app.state.sources
        proposals: ProposalService = app.state.proposals
        profiles = ProfileService(database, secrets, utcnow)
        profile_id = profiles.create(profile, key).id
        used = profiles.get(profile_id)
        checked = await check(used)
        if checked.problem is not None:
            raise CannotJudgeError(checked.problem)
        profiles.record_check(profile_id, checked, used)

        source_id = sources.create(SourceDraft("website", start_url=case.start_url), _USER)
        found = case.found()
        for start in range(0, len(found), _CHUNK):
            with database.write() as session:
                sources.add_found(session, source_id, found[start : start + _CHUNK])
        service = SelectionService(
            *(database, sources, cast(Any, CaseDispatcher(case)), app.state.llm_caller),
            *(proposals, utcnow),
        )
        service.start()
        try:
            judgement_id = service.begin(source_id, _USER, wish.text)
            view = service.get(judgement_id)
            while view.finished_at is None:
                await asyncio.sleep(0.1)
                view = service.get(judgement_id)
        finally:
            await service.stop()
        if view.proposal_id is None:
            raise CannotJudgeError(view.reason or view.state)
        payload = proposals.get(view.proposal_id, _USER).payload
        assert isinstance(payload, Selection)  # noqa: S101 - it is one of a judgement
        spent = app.state.llm_caller.used(judgement_id=judgement_id)
        return score(case, wish, payload, live_pages(database, source_id), spent)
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
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--price-input", type=Decimal, help="USD per million tokens")
    parser.add_argument("--price-output", type=Decimal, help="USD per million tokens")
    given = parser.parse_args(arguments)
    key = os.environ.get("LLM_KEY", "")
    if not key:
        parser.error("the environment variable LLM_KEY has no key")
    if (given.price_input is None) != (given.price_output is None):
        parser.error("--price-input and --price-output belong together")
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
    print(
        _ROW.format(
            *("case", "wish", "run", "precision", "recall", "unsure", "calls", "USD", ""),
        ).rstrip()
    )
    is_good = True
    for name in dict.fromkeys(given.case or CASES):
        for wish in CASES[name].wishes:
            for run in range(1, given.runs + 1):
                with tempfile.TemporaryDirectory(prefix="evaluate-") as folder:
                    try:
                        found = asyncio.run(evaluate(CASES[name], wish, profile, key, Path(folder)))
                    except CannotJudgeError as error:
                        print(f"{name}, {wish.text}: no judgement: {error}", file=sys.stderr)
                        return 1
                has_reached = reaches_goal(found)
                is_good = is_good and has_reached
                price = "-" if given.price_input is None else f"{found.cost:.4f}"
                numbers = (f"{found.precision:.3f}", f"{found.recall:.3f}", f"{found.unsure:.1%}")
                end = "ok" if has_reached else "below the goal"
                row = _ROW.format(name, wish.text, run, *numbers, found.calls, price, end)
                print(row, flush=True)
    return 0 if is_good else 1


if __name__ == "__main__":
    sys.exit(main())

"""What is over goes after a while, and what is needed or has cost something stays."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from conftest import Clock
from harvester.accounts.models import LoginSession
from harvester.chat.models import Chat
from harvester.db import Base, Database
from harvester.llm.models import LlmUsage
from harvester.proposals.models import Proposal
from harvester.selection.models import Judgement
from harvester.sources.models import Discovery
from harvester.sources.service import SourceDraft, SourceService
from harvester.updates import cleaning
from harvester.updates.models import Update
from sourcing import add_users

KEEP = timedelta(days=90)


class Attic:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database, self.clock = database, clock
        add_users(database)
        sources = SourceService(database, clock)
        self.source_id = sources.create(
            SourceDraft("website", name="S", start_url="https://e.example"), 1
        )
        self.add(Chat, title="C", user_id=1, active_at=self.ago(500), created_at=self.ago(500))

    def ago(self, days: float) -> datetime:
        return self.clock() - timedelta(days=days)

    def add(self, table: type[Base], **values: Any) -> int:
        with self.database.write() as session:
            row: Any = table(**values)
            session.add(row)
            session.flush()
            return int(row.id)

    def proposal(self, state: str, days: float, **more: Any) -> int:
        """Decided so many days ago; an open one was made then."""
        at = self.ago(days)
        decided = {} if state in ("open", "working", "unclear") else {"decided_at": at}
        known = {"kind": "selection", "payload": {}, "state": state, "created_at": at}
        return self.add(Proposal, **(known | decided | more))

    def judgement(self, days: float, **more: Any) -> int:
        at = self.ago(days)
        known = {"source_id": self.source_id, "among": "all", "wish": "w", "automatic": False}
        known |= {"state": "done", "created_at": at, "finished_at": at}
        return self.add(Judgement, **(known | more))

    def discovery(self, days: float, state: str = "finished", **more: Any) -> int:
        at = self.ago(days)
        known = {"source_id": self.source_id, "state": state, "created_at": at}
        return self.add(Discovery, **(known | {"finished_at": at} | more))

    def update(self, state: str, **steps: int) -> int:
        at = None if state == "finding" else self.clock()
        known = {"source_id": self.source_id, "trigger": "user", "read_all": False}
        known |= {"state": state, "created_at": self.clock(), "finished_at": at}
        return self.add(Update, **(known | steps))

    def clean(self, keep: timedelta | None = KEEP) -> int:
        """The number of portions."""
        before, portions = None if keep is None else self.clock() - keep, 0
        while cleaning.clean_some(self.database, self.clock(), before):
            portions += 1
            assert portions < 1000, "it never ends"
        return portions

    def ids(self, table: type[Base]) -> set[int]:
        key: Any = table.__table__.c["id"]
        with self.database.read() as session:
            return set(session.scalars(select(key)))


@pytest.fixture
def attic(database: Database, clock: Clock) -> Attic:
    return Attic(database, clock)


def test_ended_proposals(attic: Attic) -> None:
    stay = {
        attic.proposal("accepted", 89),
        attic.proposal("working", 400),
        attic.proposal("open", 96),
        # What came of the reading is still to be told in the chat.
        attic.proposal("accepted", 400, kind="reading", result={"reads": {"run": 1}}, chat_id=1),
    }
    for state in ("accepted", "declined", "expired", "replaced", "unclear"):
        attic.proposal(state, 91)
    attic.proposal("open", 98)  # nobody can accept it any more
    attic.proposal("accepted", 91, result={"words": "x"}, chat_id=1)
    attic.clean()
    assert attic.ids(Proposal) == stay
    assert attic.ids(Chat) == {1}


def test_ended_judgements_go_and_what_they_cost_stays(attic: Attic, database: Database) -> None:
    named, going_on = attic.judgement(200), attic.judgement(200, state="judging", finished_at=None)
    of_update, young = attic.judgement(200), attic.judgement(89)
    attic.proposal("accepted", 10, judgement_id=named)
    attic.update("finding", judgement_id=of_update)
    old = attic.judgement(91, chat_id=1)
    attic.proposal("accepted", 91, judgement_id=old)
    of_done_update = attic.judgement(91)
    update_id = attic.update("done", judgement_id=of_done_update)
    for judgement_id in (old, of_done_update, named):
        attic.add(
            LlmUsage,
            **{"purpose": "selection", "judgement_id": judgement_id, "chat_id": 1},
            **{"source_id": attic.source_id, "tokens_input": 5, "tokens_cached": 1},
            **{"tokens_output": 2, "cost": Decimal("0.5"), "at": attic.ago(91)},
        )

    def costs() -> list[Any]:
        names = ("tokens_input", "tokens_cached", "tokens_output", "cost")
        sums = [func.sum(getattr(LlmUsage, name)) for name in names]
        with database.read() as session:
            groups = (LlmUsage.chat_id, LlmUsage.source_id, LlmUsage.purpose, LlmUsage.at)
            return list(session.execute(select(*groups, *sums).group_by(*groups)))

    before = costs()
    attic.clean()
    assert attic.ids(Judgement) == {named, going_on, of_update, young}
    assert costs() == before
    assert before[0][-1] == Decimal("1.5")
    assert update_id in attic.ids(Update)


def test_a_judgement_of_its_own_accord_is_not_made_again(attic: Attic) -> None:
    """Without it the hits of the last search would be judged, and paid, once more."""
    attic.discovery(201)
    old = attic.judgement(200, automatic=True)
    attic.clean()
    assert attic.ids(Judgement) == {old}
    attic.discovery(100)
    last = attic.judgement(99, automatic=True)
    attic.clean()
    assert attic.ids(Judgement) == {last}


def test_the_last_ten_discoveries_of_a_source(attic: Attic, database: Database) -> None:
    other = attic.source_id
    sources = SourceService(database, attic.clock)
    attic.source_id = sources.create(
        SourceDraft("website", name="T", start_url="https://t.example"), 1
    )
    few = {attic.discovery(500 - n) for n in range(3)}
    attic.source_id = other
    ids = [attic.discovery(300 - n, "failed" if n % 2 else "cancelled") for n in range(4)]
    good, going_on = attic.discovery(290), attic.discovery(289, "running", finished_at=None)
    at_a_worker = attic.discovery(288, "failed", job_id="x")
    of_update = attic.discovery(287, "failed")
    update_id = attic.update("finding", discovery_id=of_update)
    last = [attic.discovery(200 - n, "failed") for n in range(10)]
    attic.clean(None)  # also when all else is kept for ever
    needed = {good, going_on, at_a_worker, of_update}
    assert attic.ids(Discovery) == few | needed | set(last)
    assert not attic.ids(Discovery) & set(ids)

    with database.write() as session:
        session.get_one(Update, update_id).finished_at = attic.clock()
    newer = attic.discovery(1)  # which has gone well
    attic.clean(None)
    assert attic.ids(Discovery) == few | {going_on, at_a_worker, newer} | set(last[1:])
    assert update_id in attic.ids(Update)


def test_logins_that_have_ended(attic: Attic) -> None:
    kept = [
        attic.add(
            LoginSession,
            token_hash=str(n),
            user_id=1,
            created_at=attic.ago(9),
            expires_at=attic.ago(-n),
        )
        for n in range(3)
    ]
    attic.clean(None)
    assert attic.ids(LoginSession) == set(kept[1:])


def test_in_portions(attic: Attic, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "_PORTION", 4)
    for _ in range(9):
        attic.proposal("declined", 100)
        attic.judgement(100)
    assert attic.clean() == 6
    assert (attic.ids(Proposal), attic.ids(Judgement)) == (set(), set())


def test_nothing_else_goes_when_all_is_kept(attic: Attic) -> None:
    ids = {attic.proposal("declined", 1000)}
    judged = {attic.judgement(1000)}
    assert attic.clean(None) == 0
    assert (attic.ids(Proposal), attic.ids(Judgement)) == (ids, judged)

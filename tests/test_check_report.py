"""The report for somebody outside: its figures against data that were counted by hand, and that no
word of a source, a page or a person gets into it."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import pytest
from sqlalchemy import select, update

from conftest import Clock
from harvester.accounts.models import User
from harvester.chat.models import Chat
from harvester.check_report import OTHER, Seen, check_report
from harvester.db import Base, Database
from harvester.llm.answer import NOTES
from harvester.llm.models import LlmAnswer, LlmJob, LlmProfile, LlmTask, LlmUsage
from harvester.metadata.definition import Label, parse_definition
from harvester.metadata.models import RecordMetadata
from harvester.metadata.service import MetadataService
from harvester.proposals.kinds import Line, Selection, SinglePage, as_json
from harvester.proposals.models import Proposal
from harvester.queue.models import Run, Task
from harvester.records.models import Record, RecordText
from harvester.selection.models import Judgement
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceDraft, SourceMetadata, SourceService
from harvester.statistics import Statistics
from harvester.updates.models import Update
from harvester.workers.models import Worker
from sourcing import add_users, insert_records

NOW: Final = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)
MARK: Final = "GEHEIM"  # in every word that must not get out
CODES: Final = frozenset({"timeout", "not_found"})


def ago(minutes: int) -> datetime:
    return NOW - timedelta(minutes=minutes)


def record(page_id: int, source_id: int) -> dict[str, Any]:
    return {
        **{"page_id": page_id, "source_id": source_id, "status": "new", "state": "success"},
        **{"title": MARK, "word_count": 1, "format": "text", "content_hash": "-"},
        **{"content": f"{MARK} text", "final_url": f"https://{MARK}.example/x"},
        **{"warnings": [MARK], "page_data": {"description": MARK}},
        **{"first_read_at": NOW, "last_changed_at": NOW, "last_checked_at": NOW},
    }


@pytest.fixture
def source_id(database: Database, clock: Clock) -> int:
    """Eight pages, of which seven were chosen; words of the source are marked everywhere."""
    add_users(database)
    metadata = MetadataService(database, clock)
    metadata.sync_builtin()
    label = {"de": MARK, "en": MARK}
    definition = parse_definition(
        {
            "fields": [
                {"key": "cclom:title", "label": label, "type": "text"},
                {"key": f"{MARK.lower()}_field", "label": label, "type": "text"},
            ]
        }
    )
    metadata.create_vocabulary(Label(de=MARK), [], key=MARK.lower())
    service = SourceService(database, clock)
    source_id = service.create(SourceDraft("list", name=MARK), 1)
    other = service.create(SourceDraft("list", name=MARK), 1)
    own = metadata.create(definition, MARK, MARK, 1)
    service.change_metadata(source_id, SourceMetadata(own), 1)
    with database.write() as session:
        session.execute(update(User).values(name=MARK, name_key=MARK.lower()).where(User.id == 1))
        session.execute(
            update(Source).values(
                **{"start_url": f"https://{MARK}.example/", "wish": MARK, "contract_note": MARK},
                **{"overview_urls": [MARK], "fixed_values": {MARK: MARK}, "selectors": {MARK: {}}},
                **{"llm_enabled": True, "llm_cap": Decimal(1), "schedule": "weekly"},
            )
        )
        chosen: list[dict[str, Any]] = [
            *({"read_state": "success"} for _ in range(3)),
            {"read_state": "partial"},
            {"read_state": "failed", "error_code": "timeout"},
            {"read_state": "failed", "error_code": MARK},
            {"read_state": None},
            {"read_state": None, "decision": "rejected"},
        ]
        for number, values in enumerate(chosen):
            url = f"https://{MARK}.example/{number}"
            known = {"decision": "selected", "node": MARK, "origin": MARK, "title": MARK}
            session.add(
                Page(
                    **{"source_id": source_id, "url": url, "url_key": url, "snippet": MARK},
                    **{"type_guess": MARK, "extra": {MARK: MARK}, "lastmod": MARK},
                    **{"first_seen_at": NOW, "last_seen_at": NOW},
                    **(known | values),
                )
            )
        session.flush()
        ids = list(session.scalars(select(Page.id).order_by(Page.id)))
        insert_records(session, [record(one, source_id) for one in ids[:4]])
        values = {
            "cclom:title": {"value": MARK, "origin": "page"},
            f"{MARK.lower()}_field": {"value": MARK, "origin": "llm", "evidence": MARK},
        }
        done = {"values": values, "state": "done", "notes": {"x": MARK}}
        session.execute(update(RecordMetadata).values(**done))
        for number, group in enumerate(("one", "one", None), 1):
            session.add(
                Worker(
                    **{"name": f"{MARK}{number}", "name_key": f"{MARK}{number}"},
                    key_sealed=MARK,
                    **{"base_url": f"https://{MARK}.example:{number}", "ip_group": group},
                    **{"address": "192.0.2.77", "state": "ready", "state_since": NOW},
                    **{"version": "0.1.17" if number < 3 else MARK, "created_at": NOW},
                    **{"role": "admin" if number == 1 else "user", "last_error": MARK},
                    features={"browser": True, "search": number == 1, MARK: True},
                )
            )
        profile = LlmProfile(
            **{"name": MARK, "name_key": MARK, "base_url": "https://llm.example/v1/secret"},
            **{"api_key": MARK, "model": "luna", "calls_at_once": 1, "text_tokens": 1},
            **{"enabled": True, "for_metadata": True, "for_chat": True},
            **{"created_at": NOW, "updated_at": NOW},
        )
        session.add(profile)
        session.flush()
        old = {"states": {"done": 6, "failed": 1}, "errors": {MARK: 1}}
        runs = [
            Run(
                **{"title": MARK, "kind": "harvest", "state": "finished", "contract": False},
                **{"options": {MARK: MARK}, "pages_per_minute": 60, "pages_at_once": 1},
                **{"created_at": start, "finished_at": end, "counts": counts},
                source_id=source_id,
            )
            for start, end, counts in ((ago(60), ago(58), old), (ago(30), ago(27), None))
        ]
        session.add_all(runs)
        session.flush()
        states = ("done", "done", "done", "partial", "failed", "failed", "cancelled")
        for number, state in enumerate(states):
            session.add(
                Task(
                    **{"run_id": runs[1].id, "position": number, "url": MARK, "host": MARK},
                    **{"state": state, "error_message": MARK, "page_id": ids[number]},
                )
            )
        job = {"source_id": source_id, "kind": "run", "profile_id": profile.id}
        jobs = [
            LlmJob(
                **job,
                **{"state": "done", "records": 4, "done": 2, "skipped": 1, "failed": 1},
                **{"calls": 3, "tokens_input": 3000, "tokens_cached": 1000, "tokens_output": 90},
                **{"cost": Decimal("0.002"), "created_at": ago(30), "finished_at": ago(24)},
            ),
            LlmJob(**job, state="paused", reason="cap", created_at=ago(3)),
            LlmJob(**(job | {"source_id": other}), calls=50, cost=Decimal(9), created_at=ago(3)),
        ]
        session.add_all(jobs)
        session.flush()
        records = list(session.scalars(select(Record.id).order_by(Record.id)))
        for one, state, error in ((0, "done", None), (1, "failed", "no_json"), (2, "failed", MARK)):
            session.add(
                LlmTask(job_id=jobs[0].id, record_id=records[one], state=state, error=error)
            )
        notes = f"{NOTES['no_quote']}: {MARK} | {NOTES['half']}: {MARK}"
        answers = (
            {MARK: {"value": None, "quote": MARK, "note": notes}, "b": {"value": MARK}},
            {"b": {"value": None, "note": f"{NOTES['no_quote']}: {MARK}"}},
        )
        for record_id, answer in zip(records, answers, strict=False):
            session.add(
                LlmAnswer(
                    **{"record_id": record_id, "stage": "base", "request_hash": "-", "at": NOW},
                    **{"question_hash": "-", "content_hash": "-", "answer": answer, "model": MARK},
                    **{"set_id": 1, "set_version": 1, "tokens_input": 1, "tokens_cached": 0},
                    tokens_output=1,
                )
            )
        chat = Chat(
            **{"user_id": 1, "source_id": source_id, "source_name": MARK, "title": MARK},
            **{"created_at": NOW, "active_at": NOW},
        )
        judgement = Judgement(
            **{"source_id": source_id, "among": "all", "wish": MARK, "state": "done"},
            **{"progress": {"is_limited": True, "wish": MARK}, "automatic": False},
            **{"created_at": ago(50), "finished_at": ago(49)},
        )
        session.add_all((chat, judgement))
        session.flush()
        # The first call of the chat came before there was a source.
        for purpose, source, cost in (
            *(("chat", None, Decimal("0.001")), ("chat", source_id, None)),
            ("selection", source_id, Decimal("0.004")),
        ):
            session.add(
                LlmUsage(
                    **{"purpose": purpose, "source_id": source, "profile_id": profile.id},
                    **{"chat_id": chat.id if purpose == "chat" else None, "at": NOW},
                    **{"tokens_input": 10, "tokens_cached": 4, "tokens_output": 5, "cost": cost},
                )
            )
        session.add(
            Proposal(
                **{"kind": "selection", "source_id": source_id, "judgement_id": judgement.id},
                **{"state": "accepted", "payload": proposed(), "created_at": NOW},
                result={"words": MARK},
            )
        )
        for state, counts in (("done", {"new": 4}), ("done", {"unchanged": 4, MARK: 1})):
            session.add(
                Update(
                    **{"source_id": source_id, "trigger": "user", "read_all": False},
                    **{"state": state, "reason": MARK, "counts": counts, "created_at": NOW},
                    llm_job_id=jobs[0].id if "new" in counts else None,
                )
            )
    return source_id


def proposed() -> dict[str, Any]:
    """Of four groups a user has changed one, and in another one a page of its own."""
    lines: list[dict[str, Any]] = [
        {"verdict": "take", "pages": 40, "choice": "take"},
        {"verdict": "take", "pages": 2, "choice": "leave", "proposed": "take"},
        {"verdict": "leave", "pages": 7, "choice": "leave"},
        {
            **{"verdict": "mixed", "pages": 3, "choice": "ask"},
            "singles": (
                SinglePage(page_id=1, verdict="take", reason=MARK, take=True),
                SinglePage(page_id=2, verdict="take", reason=MARK, take=False),
                SinglePage(page_id=3, verdict="unsure", reason=MARK),
            ),
        },
    ]
    known = {"reason": MARK, "samples": (MARK,), "folder_names": (MARK,)}
    return as_json(
        Selection(
            wish=MARK,
            lines=tuple(
                Line(**({"proposed": one["choice"]} | known | one), number=n, node=f"{MARK}/{n}/")
                for n, one in enumerate(lines, 1)
            ),
        )
    )


def report(database: Database, clock: Clock, source_id: int, **options: Any) -> dict[str, Any]:
    figures = Statistics(database, clock).figures(source_id, patience=20)
    assert figures is not None
    known: dict[str, Any] = {"with_model": False, "seen": Seen()}
    with database.read() as session:
        found = check_report(session, source_id, figures, CODES, NOW, **(known | options))
    read: dict[str, Any] = json.loads(json.dumps(found))
    assert read == found  # nothing that JSON would change
    return found


def test_no_word_of_the_source_gets_out(database: Database, clock: Clock, source_id: int) -> None:
    for with_model in (False, True):
        text = json.dumps(report(database, clock, source_id, with_model=with_model)).casefold()
        assert MARK.casefold() not in text
        assert "192.0.2.77" not in text
        assert ".example" not in text.replace("llm.example", "")
        assert "secret" not in text  # of the address of the endpoint only the host
        assert ("luna" in text, "llm.example" in text) == (with_model, with_model)


def test_the_marked_words_are_really_there(database: Database, source_id: int) -> None:
    """Otherwise the test above would prove nothing."""
    tables: list[type[Base]] = [
        *(Source, Page, Record, RecordText, RecordMetadata, Worker, User, Chat),
        *(LlmProfile, LlmAnswer, LlmTask, Run, Task, Judgement, Proposal, Update),
    ]
    with database.read() as session:
        for table in tables:
            assert MARK in str(session.execute(select(table.__table__)).all()), table


def test_the_figures(database: Database, clock: Clock, source_id: int) -> None:
    seen = Seen(10, 1, 0, estimate_usd=Decimal("0.05"))
    found = report(database, clock, source_id, with_model=True, seen=seen)
    assert found["source"] == {
        **{"number": source_id, "kind": "list", "full_extraction": False, "max_pages": 10_000},
        **{"pages_per_minute": 60, "metadata_set": "own", "ai": True, "limit_usd": 1.0},
        "schedule": "weekly",
    }
    assert found["workers"] == {
        **{"number": 3, "address_groups": 2, "with_admin_key": 1},
        "versions": {"0.1.17": 2, OTHER: 1},
        "features": {
            **{"jobs": 0, "browser": 3, "unblock": 0, "ocr": 0, "transcribe": 0, "search": 1},
            "compliance_choice": 0,
        },
    }
    assert found["pages"] == {
        **{"found": 8, "chosen": 7, "read": 3, "read_in_part": 1, "failed": 2, "not_read_yet": 1},
        **{"held_back_by_ai": 0, "not_chosen": 1, "gone": 0},
        "failed_by_reason": {"timeout": 1, OTHER: 1},
    }
    assert found["reading"] == {
        **{"runs": 2, "pages_read": 10, "pages_failed": 3, "minutes": 5.0},
        "pages_per_minute": 2.0,
    }
    assert found["ai"]["metadata"] == {
        **{"jobs": 2, "pages_answered": 2, "pages_without_a_call": 1, "pages_failed": 1},
        **{"calls": 3, "tokens_input": 3000, "tokens_cached": 1000, "tokens_output": 90},
        **{"cost_usd": 0.002, "some_without_prices": False, "minutes": 6.0},
        "failed_by_reason": {"no_json": 1, OTHER: 1},
        "paused_by_reason": {"cap": 1},
        "values_refused_by_reason": {"no_quote": 2, "half": 1},
    }
    tokens = {"tokens_input": 10, "tokens_cached": 4, "tokens_output": 5}
    assert found["ai"]["selection"] == {
        **{"calls": 1, "cost_usd": 0.004, "some_without_prices": False},
        **tokens,
    }
    assert found["ai"]["chat"] == {
        **{"calls": 2, "cost_usd": 0.001, "some_without_prices": True},
        **{name: 2 * number for name, number in tokens.items()},
    }
    assert found["fields"] == [
        {"field": "cclom:title", "filled": 4, "of": 4, "origins": {"page": 4}},
        {"field": "own field 2", "filled": 4, "of": 4, "origins": {"llm": 4}},
    ]
    assert found["selection"] == {
        **{"among": "all", "state": "accepted", "minutes": 1.0, "stopped_at_limit": True},
        "by_verdict": {
            "take": {"groups": 2, "pages": 42},
            "leave": {"groups": 1, "pages": 7},
            "mixed": {"groups": 1, "pages": 3},
        },
        **{"groups_changed": 1, "pages_in_changed_groups": 2, "single_pages_changed": 1},
    }
    none = {"new": 0, "changed": 0, "unchanged": 0, "gone": 0, "failed": 0, "undecided": 0}
    started = {"started_by": "user", "state": "done", "all_pages": False}
    assert found["updates"] == [
        {**started, **none, "unchanged": 4, "ai_calls": 0, "ai_cost_usd": 0},
        {**started, **none, "new": 4, "ai_calls": 3, "ai_cost_usd": 0.002},
    ]
    assert found["seen_by_a_person"] == {
        **{"results": 10, "wrong_subject": 1, "wrong_level": 0, "wrong_license": None},
        **{"chosen_not_fitting": None, "groups_missing": None, "estimate_usd": 0.05},
    }
    assert found["models"] == [
        {"model": "luna", "host": "llm.example", "reasoning_effort": None},
    ]


def test_a_source_with_nothing_in_it(database: Database, clock: Clock) -> None:
    add_users(database)
    MetadataService(database, clock).sync_builtin()
    source_id = SourceService(database, clock).create(SourceDraft("list", name="A"), 1)
    found = report(database, clock, source_id, with_model=True)
    assert found["pages"]["found"] == 0
    assert found["reading"]["pages_per_minute"] is None
    assert found["ai"]["chat"]["calls"] == 0
    assert (found["selection"], found["updates"], found["models"]) == (None, [], [])
    with database.read() as session, pytest.raises(SourceNotFoundError):
        check_report(session, 99, Any, CODES, NOW, with_model=False, seen=Seen())  # type: ignore[arg-type]

"""What to ask the model about a record, if anything. Used by the runner and the estimate.

    readings = read_records(session, recipe, ids)     # in a transaction
    step = planner.plan(reading, recipe, profile)     # after it: this takes a while

`Planner.plan` looks at everything that is stored each time, so the second question, for the
fields of a type that only the first answer has named, comes out of it as soon as that answer is
stored.
"""

import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from harvester.llm.answer import PageText
from harvester.llm.client import Profile, Usage
from harvester.llm.jobs import Only
from harvester.llm.models import LlmAnswer
from harvester.llm.question import Language, Question, build, request_hash
from harvester.metadata.engine import Stage, asked, closed, compute, extension_of, wanted
from harvester.metadata.models import RecordMetadata
from harvester.metadata.page_values import Facts
from harvester.metadata.runner import facts_of
from harvester.metadata.service import Recipe
from harvester.records.models import Record, RecordText

PER_TOKEN: Final = 3.5  # characters, as in `text.fit`
USUAL_ANSWER: Final = 600  # tokens
_STAGES: Final[tuple[Stage, ...]] = ("base", "extension")
_KEPT: Final = 32  # questions


@dataclass(frozen=True)
class KnownAnswer:
    """What tells whether a stored answer is still good."""

    request_hash: str
    content_hash: str
    at: datetime


@dataclass(frozen=True)
class Reading:
    """A record as it is stored."""

    record_id: int
    content_hash: str
    language: Language
    text: str
    facts: Facts
    manual: Mapping[str, Any]
    fingerprint: str | None  # of the recipe that its metadata were computed with
    answers: Mapping[str, KnownAnswer]  # by stage

    @property
    def title(self) -> str | None:
        title = self.facts.page_data.get("title")
        return title if isinstance(title, str) else None


@dataclass(frozen=True)
class Known:
    """A question with what is needed of it again and again."""

    question: Question
    question_hash: str  # with the model
    characters: int  # of the constant part


@dataclass(frozen=True)
class Ask:
    """A call that is needed."""

    stage: Stage
    known: Known
    request_hash: str
    messages: list[dict[str, Any]]
    page: PageText
    expected: Usage  # nothing of it cached


@dataclass(frozen=True)
class Settled:
    """No call is needed. ``answered``: the times of the answers that made it so; ``renewed``:
    the stages whose answers fit the present text although it was another one then."""

    answered: tuple[datetime, ...] = ()
    renewed: tuple[Stage, ...] = ()


def language_of(language: str | None) -> Language:
    """Of the question for a page in this language. German is what most sources here have."""
    return "de" if language is None or language.lower().startswith("de") else "en"


def read_records(session: Session, recipe: Recipe, record_ids: Collection[int]) -> list[Reading]:
    facts = facts_of(session, recipe, record_ids)
    answers: dict[int, dict[str, KnownAnswer]] = {}
    row = LlmAnswer
    query = select(row.record_id, row.stage, row.request_hash, row.content_hash, row.at)
    for one in session.execute(query.where(row.record_id.in_(record_ids))):
        known = KnownAnswer(one.request_hash, one.content_hash, one.at)
        answers.setdefault(one.record_id, {})[one.stage] = known
    rows = session.execute(
        select(
            *(Record.id, Record.content_hash, Record.language, RecordText.content),
            RecordMetadata.fingerprint,
        )
        .join(RecordText, RecordText.record_id == Record.id)
        .join(RecordMetadata, RecordMetadata.record_id == Record.id)
        .where(Record.id.in_(record_ids))
        .order_by(Record.id)
    )
    return [
        Reading(
            record_id=one.id,
            content_hash=one.content_hash,
            language=language_of(one.language),
            text=one.content,
            facts=facts[one.id][0],
            manual=facts[one.id][1],
            fingerprint=one.fingerprint,
            answers=answers.get(one.id, {}),
        )
        for one in rows
    ]


class Planner:
    """Keeps the last questions, since to build one takes longer than all else. For one thread."""

    def __init__(self) -> None:
        self._questions: dict[tuple[object, ...], Known] = {}

    def question(
        self,
        recipe: Recipe,
        profile: Profile,
        stage: Stage,
        extension: str | None,
        language: Language,
        wish: str | None = None,
    ) -> Known:
        """``wish`` for the first question only; see `build`."""
        tools = recipe.tools
        key = (
            *(recipe.set_id, recipe.set_version, tuple(sorted(tools.fingerprints.items()))),
            *(stage, extension, language, profile.text_tokens),
            *(profile.model, profile.reasoning_effort, wish),
        )
        known = self._questions.pop(key, None)
        if known is None:
            question = build(
                *(tools.definition, stage, extension, tools.matchers, profile.text_tokens),
                language,
                wish,
            )
            schema = json.dumps(question.schema, ensure_ascii=False, separators=(",", ":"))
            parts = question.hash_part, profile.model, profile.reasoning_effort
            known = Known(question, _hash(*parts), len(question.system) + len(schema))
        self._questions[key] = known  # as the last one
        while len(self._questions) > _KEPT:
            del self._questions[next(iter(self._questions))]
        return known

    def plan(
        self,
        reading: Reading,
        recipe: Recipe,
        profile: Profile,
        only: Only = "all",
        wish: str | None = None,
    ) -> Ask | Settled:
        """The next question about the record. With ``only`` "missing" an answer to an older
        question is good enough if no field of this one is empty. With a ``wish`` a call that is
        needed also asks if the page fits it; for this alone there is none."""
        definition, matchers = recipe.tools.definition, recipe.tools.matchers
        facts, manual = reading.facts, reading.manual
        values = compute(definition, recipe.extension, facts, manual, matchers).values
        if recipe.extension is not None:
            # All is in the first question. An answer to a second one is from before, and must not
            # keep it from being asked.
            answers = {name: one for name, one in facts.answers.items() if name == "base"}
            facts = replace(facts, answers=answers)
        given = definition, recipe.extension, facts, manual, matchers
        answered: list[datetime] = []
        renewed: list[Stage] = []
        for stage in _STAGES:
            if not wanted(*given, stage):
                continue
            extension = recipe.extension
            if stage == "extension":
                extension = extension_of(definition, None, values)
            of_stage = wish if stage == "base" else None
            known = self.question(recipe, profile, stage, extension, reading.language, of_stage)
            question = known.question
            of_page = request_hash(question, profile.model, profile.reasoning_effort, reading.text)
            # The title is sent, too, and quotes may be from it.
            request = _hash(of_page, reading.title)
            answer = reading.answers.get(stage)
            if answer is not None:
                is_of_text = answer.content_hash == reading.content_hash
                if answer.request_hash == request:
                    answered.append(answer.at)
                    renewed += [] if is_of_text else [stage]
                    continue
                if only == "missing" and is_of_text:
                    filled = closed(definition, values)
                    if all(one.key in filled for one in asked(definition, stage, extension)):
                        continue
            of_others = {key: one for key, one in values.items() if one.origin != "llm"}
            address = facts.final_url or facts.url
            messages = question.messages(of_others, reading.title, address, reading.text)
            characters = known.characters + len(messages[-1]["content"])
            page = PageText(reading.text, facts.page_data, facts.url, facts.final_url)
            expected = Usage(input=round(characters / PER_TOKEN), output=USUAL_ANSWER)
            return Ask(stage, known, request, messages, page, expected)
        return Settled(tuple(answered), tuple(renewed))


def _hash(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

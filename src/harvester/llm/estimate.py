"""What a job will cost, before it begins.

It is measured if the source has enough answers to the present question. Otherwise some records
are taken as a sample: what would be sent for them is built, and only its length is counted.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Final

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.llm.client import Profile, Usage, cost
from harvester.llm.errors import NoProfileError
from harvester.llm.jobs import Only
from harvester.llm.models import LlmAnswer
from harvester.llm.plan import PER_TOKEN, USUAL_ANSWER, Ask, Known, Planner, read_records
from harvester.llm.profiles import ProfileService
from harvester.metadata.engine import asked
from harvester.metadata.service import MetadataService, Recipe
from harvester.records.models import Record
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Source

ENOUGH: Final = 20  # answers to the same question, to go by them
_SAMPLE: Final = 60  # records
_USUAL_TEXT: Final = 3000  # tokens of a page, where nothing has been read yet


@dataclass(frozen=True)
class Estimate:
    calls: int
    tokens_input: int
    tokens_output: int
    cost: Decimal | None  # USD; None: the profile has no prices
    is_measured: bool  # from answers to the same question, else from the lengths of the texts


@dataclass(frozen=True)
class _PerRecord:
    """On average."""

    calls: float
    tokens_input: float
    tokens_cached: float
    tokens_output: float
    is_measured: bool


class Estimator:
    """Uses the database and blocks. Safe to use from several threads."""

    def __init__(
        self, database: Database, metadata: MetadataService, profiles: ProfileService
    ) -> None:
        self._database = database
        self._metadata = metadata
        self._profiles = profiles

    def for_records(
        self, source_id: int, count: int | None = None, *, only: Only = "all"
    ) -> Estimate:
        """``count``: so many pages that are read for the first time or have changed. None: what
        `JobService.recompute` with this ``only`` would ask. `NoProfileError` without a profile
        that can be used."""
        planner = Planner()
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            profile = self._profiles.for_metadata(session, source)
            if profile is None:
                raise NoProfileError
            recipe = self._metadata.recipe(session, source)
            first = [
                planner.question(recipe, profile, "base", recipe.extension, language)
                for language in ("de", "en")
            ]
            hashes = [one.question_hash for one in first]
            records = count
            if count is None:
                records = _without_answer(session, source_id, hashes)
            measured = _measured(session, source_id, hashes)
            ids = _sample(session, source_id)
            readings = read_records(session, recipe, ids)
        if not records or not _asks(recipe):
            return Estimate(0, 0, 0, cost(Usage(), profile), False)
        if count is not None:  # what these have been asked does not count for new texts
            readings = [
                replace(one, answers={}, facts=replace(one.facts, answers={})) for one in readings
            ]
        steps = [planner.plan(one, recipe, profile, only) for one in readings]
        if count is None:
            # Those with an answer to this question are left out of the number already.
            steps = [one for one in steps if isinstance(one, Ask) or not one.answered]
        asks = [one for one in steps if isinstance(one, Ask)]
        share = len(asks) / len(steps) if steps else 1.0
        per = measured or _expected(planner, recipe, profile, first[0], asks)
        number = records * share
        calls = round(number * per.calls)
        usage = Usage(
            input=round(number * per.tokens_input),
            cached=round(number * per.tokens_cached),
            output=round(number * per.tokens_output),
        )
        return Estimate(calls, usage.input, usage.output, cost(usage, profile), per.is_measured)


def _asks(recipe: Recipe) -> bool:
    """Whether the set has a field that the LLM may fill."""
    definition = recipe.tools.definition
    extensions = [recipe.extension]
    if recipe.extension is None:
        extensions += [one.key for one in definition.extensions]
    return any(asked(definition, "base", one) for one in extensions)


def _without_answer(session: Session, source_id: int, hashes: list[str]) -> int:
    row = LlmAnswer
    has_one = exists().where(
        row.record_id == Record.id,
        row.stage == "base",
        row.question_hash.in_(hashes),
        row.content_hash == Record.content_hash,
    )
    query = select(func.count()).select_from(Record).where(Record.source_id == source_id)
    return session.scalar(query.where(~has_one)) or 0


def _sample(session: Session, source_id: int) -> Sequence[int]:
    """Some records from everywhere in the source."""
    here = select(Record.id).where(Record.source_id == source_id)
    total = session.scalar(select(func.count()).select_from(here.subquery())) or 0
    numbered = select(Record.id, func.row_number().over(order_by=Record.id).label("number")).where(
        Record.source_id == source_id
    )
    rows = numbered.subquery()
    step = max(-(-total // _SAMPLE), 1)
    some = select(rows.c.id).where(rows.c.number % step == 0).limit(_SAMPLE)
    return session.scalars(some).all()


def _measured(session: Session, source_id: int, hashes: list[str]) -> _PerRecord | None:
    """The averages of the answers to this question, with those to the second one that the same
    records have."""
    row = LlmAnswer
    base = (
        select(row.record_id)
        .join(Record, Record.id == row.record_id)
        .where(Record.source_id == source_id, row.stage == "base", row.question_hash.in_(hashes))
    )
    sums = select(
        *(func.count(), func.count(row.record_id.distinct())),
        *(func.sum(row.tokens_input), func.sum(row.tokens_cached), func.sum(row.tokens_output)),
    ).where(row.record_id.in_(base))
    calls, records, *tokens = session.execute(sums).one()
    if records < ENOUGH:
        return None
    whole, cached, output = (one / records for one in tokens)
    return _PerRecord(calls / records, whole, cached, output, True)


def _expected(
    planner: Planner, recipe: Recipe, profile: Profile, first: Known, asks: list[Ask]
) -> _PerRecord:
    """From the lengths. The constant part counts as cached, since all calls but the first one
    find it so. Every record gets a second call where its type may ask for one."""
    fixed = first.characters / PER_TOKEN
    if asks:
        whole = sum(one.expected.input for one in asks) / len(asks)
        fixed = min(fixed, whole)
    else:
        whole = fixed + min(_USUAL_TEXT, profile.text_tokens)
    one_call = _PerRecord(1, whole, fixed, USUAL_ANSWER, False)
    definition = recipe.tools.definition
    if recipe.extension is not None:
        return one_call
    more = [
        planner.question(recipe, profile, "extension", one.key, "de").characters / PER_TOKEN
        for one in definition.extensions
        if one.by_llm and one.type_value and asked(definition, "extension", one.key)
    ]
    if not more:
        return one_call
    second = sum(more) / len(more)
    return _PerRecord(2, 2 * whole - fixed + second, fixed + second, 2 * USUAL_ANSWER, False)

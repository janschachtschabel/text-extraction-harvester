"""What the pages say about the language model beyond the jobs themselves: what settings that are
not saved yet would cost, what a job has filled, and how a single record stands.

All of it uses the database and blocks, so async code calls it in a thread.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final, Literal, cast

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from harvester.db import Database
from harvester.llm.errors import NoProfileError
from harvester.llm.estimate import Estimate, Estimator
from harvester.llm.models import LlmJob, LlmTask
from harvester.llm.plan import Ask, Planner, read_records
from harvester.llm.profiles import ProfileService
from harvester.metadata.definition import SetDefinition
from harvester.metadata.engine import asked
from harvester.metadata.models import RecordMetadata
from harvester.metadata.service import MetadataService
from harvester.records.models import Record
from harvester.sources.models import Source

_SAMPLE: Final = 2000  # records of a job
_BY_LLM: Final = '"origin": "llm"'  # as the values are stored; a quote inside of one is escaped

# Whether a question about a record is worth its money: "asks" is a call, "answered" would get the
# same answer again, and "full" has no empty field that the model may fill.
type Prospect = Literal["asks", "answered", "full"]
type TaskState = Literal["waiting", "done", "failed", "skipped"]


@dataclass(frozen=True)
class Draft:
    """What somebody has chosen for a source but not saved."""

    set_id: int | None
    extension: str | None
    profile_id: int | None


@dataclass(frozen=True)
class RecordTask:
    """The newest task about a record that says something now."""

    state: TaskState
    error: str | None
    job_id: int
    pause: str | None  # why its job stands still


class _WithDraft(Database):
    """The database as it would be with a draft. Nothing of it is ever written: to SQLAlchemy the
    values look like the stored ones."""

    def __init__(self, database: Database, source_id: int, draft: Draft) -> None:
        super().__init__(database.engine)
        self._source_id, self._draft = source_id, draft

    @contextmanager
    def read(self) -> Iterator[Session]:
        with super().read() as session:
            source = session.get(Source, self._source_id)  # the session keeps it as long as we do
            if source is not None:
                set_committed_value(source, "metadata_set_id", self._draft.set_id)
                set_committed_value(source, "extension", self._draft.extension)
                set_committed_value(source, "llm_profile_id", self._draft.profile_id)
            yield session


def fills(definition: SetDefinition, extension: str | None) -> bool:
    """Whether the set has a field that the model may fill."""
    extensions = [extension]
    if extension is None:
        extensions += [one.key for one in definition.extensions]
    return any(asked(definition, "base", one) for one in extensions)


class LlmFigures:
    """Safe to use from several threads."""

    def __init__(
        self, database: Database, metadata: MetadataService, profiles: ProfileService
    ) -> None:
        self._database = database
        self._metadata = metadata
        self._profiles = profiles

    def estimate(self, source_id: int, draft: Draft, count: int) -> Estimate:
        """As `Estimator.for_records`, for ``count`` new pages with the settings of the draft."""
        database = _WithDraft(self._database, source_id, draft)
        return Estimator(database, self._metadata, self._profiles).for_records(source_id, count)

    def filled_per_page(self, job_id: int) -> float | None:
        """How many fields the model has filled on average in the pages that this job has asked
        about; of a large job from the last ones. None: a newer job has taken them over."""
        ids = select(LlmTask.record_id).where(LlmTask.job_id == job_id, LlmTask.state == "done")
        some = ids.order_by(LlmTask.record_id.desc()).limit(_SAMPLE).subquery()
        values = RecordMetadata.values
        without = func.replace(values, _BY_LLM, "")
        count = (func.length(values) - func.length(without)) / len(_BY_LLM)
        query = select(func.avg(count)).join(some, some.c.record_id == RecordMetadata.record_id)
        with self._database.read() as session:
            return session.scalar(query.where(RecordMetadata.state == "done"))

    def prospect(self, record_id: int) -> Prospect:
        """What a job for this record would do. `NoProfileError` without a usable profile."""
        with self._database.read() as session:
            record = session.get_one(Record, record_id)
            source = session.get_one(Source, record.source_id)
            profile = self._profiles.for_metadata(session, source)
            if profile is None:
                raise NoProfileError
            recipe = self._metadata.recipe(session, source)
            readings = read_records(session, recipe, [record_id])
        step = Planner().plan(readings[0], recipe, profile)
        if isinstance(step, Ask):
            return "asks"
        return "answered" if step.answered else "full"

    def task(self, record_id: int) -> RecordTask | None:
        """The one that waits in an open job, else how the last one ended."""
        is_open = LlmJob.state.in_(("active", "paused"))
        waits = LlmTask.state == "waiting"
        query = (
            select(LlmTask.state, LlmTask.error, LlmJob.id, LlmJob.reason)
            .join(LlmJob, LlmJob.id == LlmTask.job_id)
            .where(LlmTask.record_id == record_id, ~waits | is_open)
            .order_by(case((waits, 0), else_=1), LlmJob.id.desc())
            .limit(1)
        )
        with self._database.read() as session:
            row = session.execute(query).one_or_none()
        if row is None:
            return None
        state, error, job_id, pause = row
        return RecordTask(cast(TaskState, state), error, job_id, pause)

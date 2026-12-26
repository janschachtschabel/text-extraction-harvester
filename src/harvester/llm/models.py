"""The tables of the language models: profiles, answers, jobs, and the calls outside of jobs."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

# Their rows are named here, so their tables are known wherever this one is.
from harvester.chat import models as _chat  # noqa: F401
from harvester.db import Base, Usd, UtcDateTime
from harvester.rules import models as _rules  # noqa: F401
from harvester.selection import models as _selection  # noqa: F401


class LlmProfile(Base):
    """A model at an endpoint, and what the last check found out about it."""

    __tablename__ = "llm_profiles"
    __table_args__ = (
        CheckConstraint("mode IN ('schema', 'json', 'plain')", name="mode"),
        # At most one row each.
        Index(None, "for_metadata", unique=True, sqlite_where=text("for_metadata")),
        Index(None, "for_chat", unique=True, sqlite_where=text("for_chat")),
        # The id of a removed row is never used again, so an old tab cannot reach another one.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    name_key: Mapped[str] = mapped_column(String, unique=True)  # the name as compared
    base_url: Mapped[str] = mapped_column(String)
    api_key: Mapped[str | None] = mapped_column(String)  # `SecretBox`; None: no calls
    model: Mapped[str] = mapped_column(String)
    reasoning_effort: Mapped[str | None] = mapped_column(String)  # None: it is not sent
    calls_at_once: Mapped[int]
    requests_per_minute: Mapped[int | None]  # None: no limit of ours
    price_input: Mapped[Decimal | None] = mapped_column(Usd)  # per million tokens, as the others
    price_cached: Mapped[Decimal | None] = mapped_column(Usd)
    price_output: Mapped[Decimal | None] = mapped_column(Usd)
    text_tokens: Mapped[int]  # the most of a page's text that is sent
    mode: Mapped[str | None] = mapped_column(String)  # the one that worked; None: not checked
    enabled: Mapped[bool]
    for_metadata: Mapped[bool]  # the one for sources that name none
    for_chat: Mapped[bool]
    checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # `profiles.CheckResult` without its mode.
    check_result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class LlmAnswer(Base):
    """The newest answer about a record, as it came. The values are computed from it again and
    again without another call."""

    __tablename__ = "llm_answers"
    __table_args__ = (CheckConstraint("stage IN ('base', 'extension')", name="stage"),)

    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(String, primary_key=True)
    request_hash: Mapped[str] = mapped_column(String)  # the same question needs no second call
    # Of the question without the page: answers with the same one tell what the next will cost.
    question_hash: Mapped[str] = mapped_column(String)
    content_hash: Mapped[str] = mapped_column(String)  # of the record that the model has read
    # By the keys of the fields: "value", "quote", "note" and "model", as `Facts` has them.
    answer: Mapped[dict[str, Any]] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String)
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_profiles.id", ondelete="SET NULL")
    )
    set_id: Mapped[int]  # no foreign key: only a note
    set_version: Mapped[int]
    tokens_input: Mapped[int]
    tokens_cached: Mapped[int]
    tokens_output: Mapped[int]
    cost: Mapped[Decimal | None] = mapped_column(Usd)  # None: there were no prices
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    # When there was an answer for the first time. None: as ``at``.
    first_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class LlmJob(Base):
    """Records of a source for which a model is asked, and what that has cost so far."""

    __tablename__ = "llm_jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('run', 'recompute', 'record')", name="kind"),
        CheckConstraint("only IN ('missing', 'all')", name="only"),
        CheckConstraint("state IN ('active', 'paused', 'stopped', 'done')", name="state"),
        # As for the profiles.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str] = mapped_column(String)
    # "missing": an answer to an older question is good enough if it leaves no field empty.
    only: Mapped[str] = mapped_column(String, default="all")
    state: Mapped[str] = mapped_column(String, default="active", index=True)
    reason: Mapped[str | None] = mapped_column(String)  # a `PauseReason`
    # The profile that is really used, so that its cost can be told. None: it was removed.
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_profiles.id", ondelete="SET NULL"), index=True
    )
    cap: Mapped[Decimal | None] = mapped_column(Usd)
    records: Mapped[int] = mapped_column(default=0)
    done: Mapped[int] = mapped_column(default=0)
    skipped: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    calls: Mapped[int] = mapped_column(default=0)  # that were paid
    tokens_input: Mapped[int] = mapped_column(default=0)
    tokens_cached: Mapped[int] = mapped_column(default=0)
    tokens_output: Mapped[int] = mapped_column(default=0)
    cost: Mapped[Decimal | None] = mapped_column(Usd)  # None: the profile has no prices
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    hidden_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # as in `queue.models.Run`


class LlmTask(Base):
    """One record of a job. ``done``: with an answer of this job; ``skipped``: it needed no call."""

    __tablename__ = "llm_tasks"
    __table_args__ = (
        CheckConstraint("state IN ('waiting', 'done', 'failed', 'skipped')", name="state"),
        Index(None, "job_id", "state", "record_id"),
    )

    job_id: Mapped[int] = mapped_column(
        ForeignKey("llm_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    state: Mapped[str] = mapped_column(String, default="waiting")
    attempts: Mapped[int] = mapped_column(default=0)  # that an error of the endpoint has ended
    limited: Mapped[int] = mapped_column(default=0)  # and those that a 429 has
    next_attempt: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # A `RecordError`. While it is waiting: the endpoint has refused it, so it stands behind the
    # others. With "done": only the second question got no answer.
    error: Mapped[str | None] = mapped_column(String)


class LlmUsage(Base):
    """One paid call for a chat, a selection or rules. It stays when what it was for is
    removed, since it has cost all the same."""

    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint("purpose IN ('chat', 'selection', 'rules')", name="purpose"),
        # As for the profiles.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_profiles.id", ondelete="SET NULL"), index=True
    )
    purpose: Mapped[str] = mapped_column(String)
    chat_id: Mapped[int | None] = mapped_column(
        ForeignKey("chats.id", ondelete="SET NULL"), index=True
    )
    judgement_id: Mapped[int | None] = mapped_column(
        ForeignKey("judgements.id", ondelete="SET NULL"), index=True
    )
    rule_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("rule_jobs.id", ondelete="SET NULL"), index=True
    )
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), index=True
    )
    tokens_input: Mapped[int]
    tokens_cached: Mapped[int]
    tokens_output: Mapped[int]
    cost: Mapped[Decimal | None] = mapped_column(Usd)  # None: there were no prices
    at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)

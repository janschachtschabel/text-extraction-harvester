"""The tables of the language models: profiles, answers and jobs."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, Usd, UtcDateTime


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


class LlmJob(Base):
    """Records of a source for which a model is asked, and what that has cost so far."""

    __tablename__ = "llm_jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('run', 'recompute')", name="kind"),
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
    state: Mapped[str] = mapped_column(String, default="active", index=True)
    reason: Mapped[str | None] = mapped_column(String)  # why it is paused
    # The profile that is really used, so that its cost can be told. None: it was removed.
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_profiles.id", ondelete="SET NULL"), index=True
    )
    cap: Mapped[Decimal | None] = mapped_column(Usd)
    records: Mapped[int] = mapped_column(default=0)
    done: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)
    tokens_input: Mapped[int] = mapped_column(default=0)
    tokens_cached: Mapped[int] = mapped_column(default=0)
    tokens_output: Mapped[int] = mapped_column(default=0)
    cost: Mapped[Decimal | None] = mapped_column(Usd)  # None: the profile has no prices
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class LlmTask(Base):
    """One record of a job."""

    __tablename__ = "llm_tasks"
    __table_args__ = (
        CheckConstraint(
            "state IN ('waiting', 'working', 'done', 'failed', 'skipped')", name="state"
        ),
        Index(None, "job_id", "state"),
    )

    job_id: Mapped[int] = mapped_column(
        ForeignKey("llm_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    state: Mapped[str] = mapped_column(String, default="waiting")
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(String)  # an `LlmErrorKind`

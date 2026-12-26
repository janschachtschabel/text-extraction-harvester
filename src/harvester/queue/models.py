"""The tables of the queue."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Run(Base):
    """One order: a set of pages and how to read them."""

    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint("state IN ('active', 'paused', 'finished', 'cancelled')", name="state"),
        Index(None, "state"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)  # "harvest"; later packages add more
    state: Mapped[str] = mapped_column(String)
    options: Mapped[dict[str, Any]] = mapped_column(JSON)  # `ExtractOptions`
    contract: Mapped[bool]
    pages_per_minute: Mapped[int]  # per website and IP group, as is the next one
    pages_at_once: Mapped[int]
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    # The ``finished_at`` that the row had when somebody took it out of the list of jobs. One that
    # has gone on since has another one, and is there again.
    hidden_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), index=True
    )
    # Its figures, once its tasks are removed: "states" and "errors", as in `store.RunView`.
    counts: Mapped[dict[str, dict[str, int]] | None] = mapped_column(JSON(none_as_null=True))


class WorkerJob(Base):
    """A batch at a worker. The row is written before the batch is sent, so a row without a
    ``job_id`` after a start means that nobody knows whether the worker has it."""

    __tablename__ = "worker_jobs"
    __table_args__ = (
        Index(None, "closed_at", "worker_id"),
        Index(None, "worker_id"),
        # The id of a removed row is never used again, so a late result cannot reach another.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[int] = mapped_column(ForeignKey("workers.id", ondelete="CASCADE"))
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class Task(Base):
    """One page of a run. The ids of a run's tasks have the order of ``position``."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "state IN ('queued', 'sent', 'done', 'partial', 'failed', 'cancelled')", name="state"
        ),
        Index(None, "state", "not_before"),
        # Begins with (run_id, state), for the counters; the rest finds the next pages of a site.
        Index(None, "run_id", "state", "host", "not_before"),
        Index(None, "worker_id", "finished_at"),
        Index(None, "job_row_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    position: Mapped[int]
    url: Mapped[str] = mapped_column(String)
    host: Mapped[str] = mapped_column(String)  # the website, for the rates: `store.site_of`
    state: Mapped[str] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(default=0)  # that ended with a result or were lost
    not_before: Mapped[datetime | None] = mapped_column(UtcDateTime)  # the wait of a retry
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id", ondelete="SET NULL"))
    job_row_id: Mapped[int | None] = mapped_column(
        ForeignKey("worker_jobs.id", ondelete="SET NULL")
    )
    item_index: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String)  # of the last attempt
    error_message: Mapped[str | None] = mapped_column(String)
    upstream_status: Mapped[int | None]
    mode_used: Mapped[str | None] = mapped_column(String)
    sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # stays when it goes back
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    page_id: Mapped[int | None] = mapped_column(
        ForeignKey("pages.id", ondelete="SET NULL"), index=True
    )


class SitePause(Base):
    """A website that asked for a pause. The row stays after ``until``, so that the next pause is
    longer, until a page sent after it was read."""

    __tablename__ = "site_pauses"

    host: Mapped[str] = mapped_column(String, primary_key=True)
    until: Mapped[datetime] = mapped_column(UtcDateTime)
    step: Mapped[int]  # pauses in a row for which the website named no time
    # The addresses that it has refused, each once; the last one is the reason of this pause.
    causes: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")

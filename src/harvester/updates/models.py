"""The tables of the updates."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime

# Its rows are named here, so its table is known wherever this one is.
from harvester.selection import models as _selection  # noqa: F401


class Update(Base):
    """One update of a source, which leads through its steps: a discovery, a run, and the job for
    the language model that the run has made."""

    __tablename__ = "updates"
    __table_args__ = (
        CheckConstraint("trigger IN ('user', 'schedule')", name="trigger"),
        CheckConstraint(
            "state IN ('waiting', 'finding', 'reading', 'describing', 'done', 'failed', "
            "'cancelled')",
            name="state",
        ),
        Index(None, "source_id", "state"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    trigger: Mapped[str] = mapped_column(String)
    read_all: Mapped[bool]  # also the pages that say that they have not changed
    state: Mapped[str] = mapped_column(String, index=True)
    # Why it has failed (the error code of the discovery, or "internal_error"), or a note about
    # one that is done, see `service.UpdateView.ai_note`.
    reason: Mapped[str | None] = mapped_column(String)
    discovery_id: Mapped[int | None] = mapped_column(
        ForeignKey("discoveries.id", ondelete="SET NULL"), index=True
    )
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    llm_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_jobs.id", ondelete="SET NULL"), index=True
    )
    judgement_id: Mapped[int | None] = mapped_column(  # of the hits that it has found
        ForeignKey("judgements.id", ondelete="SET NULL"), index=True
    )
    counts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)  # `report.Figures`
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # None: it still waits
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    hidden_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # as in `queue.models.Run`


class Change(Base):
    """What a reading has changed about a record: ``content``, ``title`` or the value of a field of
    the metadata. One row for each of them and run, from the value before to the last one."""

    __tablename__ = "changes"
    __table_args__ = (Index(None, "record_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("records.id", ondelete="CASCADE"))
    update_id: Mapped[int | None] = mapped_column(
        ForeignKey("updates.id", ondelete="SET NULL"), index=True
    )
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    key: Mapped[str] = mapped_column(String)
    # ``content``: {"words": 120, "text": "..."}; ``title``: a text; a field: "value", "label" and
    # "origin" as in `metadata.engine.Value`. None: there was nothing, or nothing is left.
    old: Mapped[Any] = mapped_column(JSON(none_as_null=True), nullable=True)
    new: Mapped[Any] = mapped_column(JSON(none_as_null=True), nullable=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)

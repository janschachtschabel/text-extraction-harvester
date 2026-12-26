"""The table of the jobs that look for rules."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class RuleJob(Base):
    """One look for the places of values on sample pages, or for the meaning of found words. What
    it has found is a draft, which counts once a user has saved it. A source keeps the last one of
    each kind."""

    __tablename__ = "rule_jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('places', 'words')", name="kind"),
        CheckConstraint(
            "state IN ('waiting', 'working', 'done', 'failed', 'cancelled')", name="state"
        ),
        Index(None, "source_id", "kind"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, default="waiting", index=True)
    reason: Mapped[str | None] = mapped_column(String)  # why it has failed
    wanted: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # `service.Wanted`
    progress: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # `service.Progress`
    found: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # `Places` or `Words`
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

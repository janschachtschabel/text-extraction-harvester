"""The table of the workers."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Worker(Base):
    """A text-extraction service, and what is known of it since the last check."""

    __tablename__ = "workers"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ready', 'busy', 'limited', 'faulty', 'unreachable', 'off')", name="state"
        ),
        # The id of a removed worker is never used again, so a late result cannot reach another.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    name_key: Mapped[str] = mapped_column(String, unique=True)  # the name as compared
    base_url: Mapped[str] = mapped_column(String, unique=True)
    key_sealed: Mapped[str] = mapped_column(String)  # `SecretBox`
    enabled: Mapped[bool] = mapped_column(default=True)
    max_pages: Mapped[int] = mapped_column(default=20)  # most pages in work at once
    ip_group: Mapped[str | None] = mapped_column(String)  # None: the address counts
    address: Mapped[str | None] = mapped_column(String)  # the host, resolved
    state: Mapped[str] = mapped_column(String)
    state_since: Mapped[datetime] = mapped_column(UtcDateTime)
    version: Mapped[str | None] = mapped_column(String)
    role: Mapped[str | None] = mapped_column(String)  # of the key: "user" or "admin"
    features: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(String)  # a `WorkerProblem`
    last_error_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # the last good answer
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)

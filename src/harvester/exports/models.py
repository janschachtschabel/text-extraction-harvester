"""The table of the exports."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Export(Base):
    """A file with the records of a source, or the order to build it."""

    __tablename__ = "exports"
    __table_args__ = (
        CheckConstraint("format IN ('json', 'jsonl', 'csv', 'zip', 'text')", name="format"),
        CheckConstraint("state IN ('waiting', 'running', 'ready', 'failed')", name="state"),
        # The id of a removed row is never used again, so an old link leads to no other file.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    format: Mapped[str] = mapped_column(String)
    options: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String)
    file_name: Mapped[str | None] = mapped_column(String)
    size: Mapped[int | None]  # bytes
    rows: Mapped[int | None]
    outdated: Mapped[int | None]  # of the rows, those whose metadata were still to be computed
    error_code: Mapped[str | None] = mapped_column(String)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

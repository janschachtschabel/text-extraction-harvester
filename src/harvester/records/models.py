"""The tables of the records."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Record(Base):
    """What was last read from a page. A failed attempt leaves it as it is."""

    __tablename__ = "records"
    __table_args__ = (
        CheckConstraint("status IN ('new', 'changed', 'unchanged')", name="status"),
        CheckConstraint("state IN ('success', 'partial')", name="state"),
        Index(None, "run_id", "text_hash", "replaced_hash"),
        # Few records have lost something, so this finds them without a look at all the others.
        Index("ix_records_lost", "source_id", sqlite_where=text("lost IS NOT NULL")),
        # The id of a removed row is never used again, so nothing reaches another record by it.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), unique=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String)  # compared with the reading before
    state: Mapped[str] = mapped_column(String)
    final_url: Mapped[str | None] = mapped_column(String)
    title: Mapped[str | None] = mapped_column(String)
    language: Mapped[str | None] = mapped_column(String)
    word_count: Mapped[int]
    format: Mapped[str] = mapped_column(String)
    content_type: Mapped[str | None] = mapped_column(String)
    mode_used: Mapped[str | None] = mapped_column(String)
    content_hash: Mapped[str] = mapped_column(String)
    # Of the text alone. ``replaced_hash``: of the one that the last reading has replaced; None: it
    # has left the text as it was, or there was none. Both None: read before version 0.3.
    text_hash: Mapped[str | None] = mapped_column(String)
    replaced_hash: Mapped[str | None] = mapped_column(String)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    page_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Whether that names an image that the metadata can use; without one it needs a screenshot.
    own_image: Mapped[bool] = mapped_column(default=False, server_default="0")
    first_read_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_changed_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_checked_at: Mapped[datetime] = mapped_column(UtcDateTime)
    # What the selectors of the source have found, by the keys of the fields.
    selected_values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    # The keys of those that had found something here and do not any more.
    lost: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))


class RecordText(Base):
    """The text of a record. SQLite reads through a long value to the columns behind it, so it has
    a table of its own, and the lists never touch it."""

    __tablename__ = "record_texts"

    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[str] = mapped_column(String)

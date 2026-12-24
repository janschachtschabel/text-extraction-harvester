"""The table of the stable links."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Feed(Base):
    """An address that gives the data of a source to whoever knows it, and the file behind it."""

    __tablename__ = "feeds"
    __table_args__ = (
        CheckConstraint("format IN ('json', 'jsonl', 'csv')", name="format"),
        # The id of a removed row is never used again, so nothing reaches another link by it.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String)
    token_hash: Mapped[str] = mapped_column(String, unique=True)  # nobody can read the token again
    format: Mapped[str] = mapped_column(String)
    options: Mapped[dict[str, Any]] = mapped_column(JSON)  # `ExportOptions`
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # When the source got contract mode; until an admin switches the link on again.
    stopped_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    uses: Mapped[int] = mapped_column(default=0)
    # The file: its name has the version, which rises with each one.
    version: Mapped[int] = mapped_column(default=0)
    as_of: Mapped[datetime | None] = mapped_column(UtcDateTime)  # None: there is none (yet)
    fingerprint: Mapped[str | None] = mapped_column(String)  # of the data that it was made of
    size: Mapped[int | None]  # bytes
    rows: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String)  # why there is no newer one

"""The table of the previews."""

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, UtcDateTime


class Preview(Base):
    """The screenshot of a record's page, or that there has to be one. While a new one waits, the
    old one stays: there is a picture whenever ``bytes`` is set.

    With "removed" there is none and none is wanted. The row keeps the address for a later one, so
    that files which were handed out before show it again."""

    __tablename__ = "previews"
    __table_args__ = (
        CheckConstraint("state IN ('waiting', 'done', 'failed', 'removed')", name="state"),
        Index(None, "source_id", "state", "record_id"),
    )

    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    # That of the record, for whose turn it is and for the sums of a source.
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    state: Mapped[str] = mapped_column(String)
    # Its address and the name of its file; it stays when a new picture replaces the old one.
    token: Mapped[str] = mapped_column(String, unique=True)
    bytes: Mapped[int | None]
    content_hash: Mapped[str] = mapped_column(String)  # of the record that it is or will be for
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(String)  # of the last attempt
    at: Mapped[datetime] = mapped_column(UtcDateTime)  # when the state was set

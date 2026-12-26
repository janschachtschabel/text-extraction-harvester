"""The table of the judgements."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

# Its rows are named here, so its table is known wherever this one is.
from harvester.chat import models as _chat  # noqa: F401
from harvester.db import Base, Usd, UtcDateTime


class Judgement(Base):
    """One look of a language model at the pages of a source, which ends in a proposal."""

    __tablename__ = "judgements"
    __table_args__ = (
        CheckConstraint("among IN ('all', 'open', 'selected')", name="among"),
        CheckConstraint(
            "state IN ('waiting', 'judging', 'done', 'failed', 'cancelled')", name="state"
        ),
        Index(None, "source_id", "state"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    chat_id: Mapped[int | None] = mapped_column(
        ForeignKey("chats.id", ondelete="SET NULL"), index=True
    )
    among: Mapped[str] = mapped_column(String)  # which pages take part
    wish: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, default="waiting", index=True)
    reason: Mapped[str | None] = mapped_column(String)  # why it has failed
    # The steps that are done, so that it goes on from there after a restart.
    progress: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cap: Mapped[Decimal | None] = mapped_column(Usd)
    automatic: Mapped[bool]  # nobody has pressed a button for it
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    hidden_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # as in `queue.models.Run`

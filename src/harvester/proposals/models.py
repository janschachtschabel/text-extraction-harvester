"""The table of the proposals."""

from datetime import datetime, timedelta
from typing import Any, Final

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

# Their rows are named here, so their tables are known wherever this one is.
from harvester.chat import models as _chat  # noqa: F401
from harvester.db import Base, UtcDateTime
from harvester.selection import models as _selection  # noqa: F401

KEPT_OPEN: Final = timedelta(days=7)  # then an open one cannot be accepted any more


class Proposal(Base):
    """A change that nobody has made yet. Only `service.ProposalService.confirm` makes it, for a
    user and with the rights that this user has at that moment."""

    __tablename__ = "proposals"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('selection', 'source', 'metadata', 'set', 'settings', 'reading', 'stop', "
            "'set_change', 'file')",
            name="kind",
        ),
        CheckConstraint(
            "state IN ('open', 'working', 'accepted', 'declined', 'expired', 'replaced', "
            "'unclear')",
            name="state",
        ),
        Index(None, "source_id", "state"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    # With one, only the user of the chat sees it.
    chat_id: Mapped[int | None] = mapped_column(
        ForeignKey("chats.id", ondelete="CASCADE"), index=True
    )
    judgement_id: Mapped[int | None] = mapped_column(
        ForeignKey("judgements.id", ondelete="SET NULL"), index=True
    )
    state: Mapped[str] = mapped_column(String, default="open", index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)  # by its kind, see `kinds`
    mark: Mapped[str | None] = mapped_column(String)  # of what it was made from
    # What came of it: "words" and "link", and numbers; or why not: "problem".
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

"""The tables of the chats."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, Usd, UtcDateTime


class Chat(Base):
    """A chat, which nobody but its user sees. It may be about a source."""

    __tablename__ = "chats"
    __table_args__ = (
        CheckConstraint("state IN ('idle', 'working', 'waiting')", name="state"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), index=True
    )
    source_name: Mapped[str | None] = mapped_column(String)  # stays when the source is removed
    title: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String, default="idle", index=True)
    waits_for: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    tries: Mapped[int] = mapped_column(default=0)  # starts of the service during one answer
    cap: Mapped[Decimal | None] = mapped_column(Usd)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    active_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ChatMessage(Base):
    """One step of a chat, in a form that no endpoint decides."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'tool', 'event')", name="role"),
        UniqueConstraint("chat_id", "once"),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String)
    content: Mapped[str] = mapped_column(String)
    calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON(none_as_null=True))
    call_id: Mapped[str | None] = mapped_column(String)  # which call a "tool" answers
    once: Mapped[str | None] = mapped_column(String)  # of the form: sent twice, it counts once
    at: Mapped[datetime] = mapped_column(UtcDateTime)

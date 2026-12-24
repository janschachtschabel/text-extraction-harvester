"""What a judgement tells its chat, when a user has had it go on: no answer waits for it."""

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from harvester.chat.caps import CAP
from harvester.chat.dialog import content
from harvester.chat.models import Chat, ChatMessage


def name_card(
    session: Session, chat_id: int, proposal_id: int, left_out: str | None, at: datetime
) -> None:
    """Show the card of a selection in its chat, in the transaction that stores the card. The model
    reads about it with the next message of the user. ``left_out``: why pages are left, if any."""
    more = {"kind": "selection", "proposal_id": proposal_id}
    _tell(session, chat_id, "proposal_added", more, left_out, at)


def name_stop(session: Session, chat_id: int, left_out: str | None, at: datetime) -> None:
    """The judging could not ask anything, so the card from before stays."""
    _tell(session, chat_id, "judging_stopped", {}, left_out, at)


def _tell(
    session: Session,
    chat_id: int,
    code: str,
    more: dict[str, Any],
    left_out: str | None,
    at: datetime,
) -> None:
    chat = session.get(Chat, chat_id)
    if chat is None:
        return
    more = {"code": code, **more, "left_out": left_out}
    if left_out == "chat_cap":
        more["cap"] = str(chat.cap or CAP)  # see `ChatView.cap_reached`
    session.add(ChatMessage(chat_id=chat_id, role="event", content=content("", more), at=at))
    chat.active_at = at

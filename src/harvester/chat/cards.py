"""Cards that no answer of the model has asked for."""

from datetime import datetime

from sqlalchemy.orm import Session

from harvester.chat.dialog import content
from harvester.chat.models import Chat, ChatMessage


def name_card(session: Session, chat_id: int, proposal_id: int, at: datetime) -> None:
    """Show the card of a selection in its chat, in the transaction that stores the card. The model
    reads about it with the next message of the user."""
    chat = session.get(Chat, chat_id)
    if chat is None:
        return
    more = {"code": "proposal_added", "kind": "selection", "proposal_id": proposal_id}
    session.add(ChatMessage(chat_id=chat_id, role="event", content=content("", more), at=at))
    chat.active_at = at

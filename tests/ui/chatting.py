"""Chats for the tests of the pages: what was said is written down directly, or a scripted model
answers."""

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, cast

from fastapi import FastAPI

from harvester.chat.dialog import content
from harvester.chat.models import Chat, ChatMessage
from harvester.chat.service import ChatService
from harvester.proposals.kinds import Kind
from selection.setting import NoWorkers

WISH = "Alle Artikel über Vulkane"
SOURCE_CARD = {
    "kind": "website",
    "start_url": "https://neu.example/blog/",
    "max_pages": 5000,
    "wish": WISH,
}
SET_CARD = {
    "name": "Rezepte",
    "definition": {
        "fields": [
            {"key": "dauer", "label": {"de": "Dauer", "en": "Duration"}, "type": "text"},
            {"key": "zutaten", "label": {"de": "Zutaten", "en": "Ingredients"}, "type": "text"},
        ]
    },
}


def chats_of(app: FastAPI) -> ChatService:
    service: ChatService = app.state.chats
    return service


def add_message(app: FastAPI, chat_id: int, role: str, text: str = "", **more: Any) -> int:
    calls = more.pop("calls", None)
    with app.state.database.write() as session:
        row = ChatMessage(
            chat_id=chat_id, role=role, content=content(text, more), calls=calls, at=app.state.now()
        )
        session.add(row)
    return row.id


def calls(*named: tuple[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": f"c{n}", "name": name, "arguments": json.dumps(arguments)}
        for n, (name, arguments) in enumerate(named)
    ]


def add_card(
    app: FastAPI,
    chat_id: int,
    kind: Kind,
    payload: Mapping[str, Any],
    *,
    source_id: int | None = None,
    user_id: int = 1,
    **more: Any,
) -> int:
    """The card of a tool in a chat."""
    with app.state.database.write() as session:
        card: int = app.state.proposals.add(
            session, kind, payload, source_id=source_id, by=user_id, chat_id=chat_id
        )
    add_message(app, chat_id, "tool", "for the model", proposal_id=card, tool=kind, **more)
    return card


def set_chat(app: FastAPI, chat_id: int, **values: Any) -> None:
    with app.state.database.write() as session:
        chat = session.get_one(Chat, chat_id)
        for name, value in values.items():
            setattr(chat, name, value)


@contextlib.contextmanager
def chatting(app: FastAPI) -> Iterator[None]:
    """The chats and the judgements at work, in a loop of their own, without workers."""
    judgements, chats = app.state.judgements, chats_of(app)
    judgements._reader._dispatcher = cast(Any, NoWorkers())
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    def begin() -> None:
        judgements.start()
        chats.start()

    async def end() -> None:
        await chats.stop_all()
        await judgements.stop()

    loop.call_soon_threadsafe(begin)
    try:
        yield
    finally:
        asyncio.run_coroutine_threadsafe(end(), loop).result(20)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        loop.close()


def rest(app: FastAPI, *chat_ids: int, user_id: int = 1) -> None:
    """Wait until the chats owe nobody an answer."""
    ids: Sequence[int] = chat_ids
    until = time.monotonic() + 30
    while any(chats_of(app).get(one, user_id).state != "idle" for one in ids):
        assert time.monotonic() < until, "no end"
        time.sleep(0.01)

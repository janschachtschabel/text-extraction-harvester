"""The chat that is open: a column of the frame beside every page, or in a narrow window a page of
its own with a way to it on all others.

Which one it is stands in a cookie, so that it is the same after each change of page, also without a
script: the number of a chat, or ``new``, or ``new-5`` for a new one about the source 5. A page
carries only the place for it. The column loads by itself, so that it holds up no page. What cannot
be open any more, or belongs to somebody else, closes without a word.
"""

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote

from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.chat.service import ChatService
from harvester.llm.caller import Caller
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.service import SourceService
from harvester.ui.forms import whole_number
from harvester.ui.session import settings_of, uses_https, visitor

CHAT_COOKIE: Final = "harvester_chat"
_KEY: Final = re.compile(r"new|new-[0-9]{1,18}|[0-9]{1,18}")


def chat_path(chat_id: int) -> str:
    """The page of a chat. In a wide window the pages of its source stand beside it."""
    return f"/chats/{chat_id}"


@dataclass(frozen=True)
class OpenChat:
    id: int | None  # None: a new one, of which nothing is stored yet
    source_id: int | None  # what it is about

    @property
    def key(self) -> str:
        """For the cookie, and for what the browser keeps of it."""
        if self.id is not None:
            return str(self.id)
        return "new" if self.source_id is None else f"new-{self.source_id}"

    @property
    def path(self) -> str:
        if self.id is not None:
            return chat_path(self.id)
        return "/chats" if self.source_id is None else f"/chats?source={self.source_id}"

    @property
    def part(self) -> str:
        """What the column loads."""
        if self.id is not None:
            return f"/chats/{self.id}/column"
        return f"/chats/new/column{'' if self.source_id is None else f'?source={self.source_id}'}"

    def from_page(self, page: str) -> str:
        """The address of its page that knows the way back to this one."""
        if page.partition("?")[0].startswith("/chats"):
            return self.path
        return f"{self.path}{'&' if '?' in self.path else '?'}from={quote(page, safe='')}"


def open_chat(request: Request) -> OpenChat | None:
    """The chat beside this page. Looked up once for each request."""
    if not hasattr(request.state, "open_chat"):
        request.state.open_chat = None
        key, user = request.cookies.get(CHAT_COOKIE), visitor(request)
        if key and user is not None and not user.must_change_password:
            _look_up(request, user, key)
    found: OpenChat | None = request.state.open_chat
    return found


def _look_up(request: Request, user: UserView, key: str) -> None:
    caller: Caller = request.app.state.llm_caller
    try:
        if not caller.state().ready:
            return  # it is back when the model is
        request.state.open_chat = _known(request, user, key)
    except SQLAlchemyError:  # the page may be the one that says so
        return
    if request.state.open_chat is None:
        request.state.chat_cookie = ""


def _known(request: Request, user: UserView, key: str) -> OpenChat | None:
    if not _KEY.fullmatch(key):
        return None
    if key.startswith("new"):
        source_id = whole_number(key.partition("-")[2])
        if key != "new":
            sources: SourceService = request.app.state.sources
            try:
                sources.get(source_id or 0)
            except SourceNotFoundError:
                return None
        return OpenChat(None, source_id)
    chats: ChatService = request.app.state.chats
    chat = chats.find(whole_number(key) or 0, user.id)
    return None if chat is None else OpenChat(chat.id, chat.source_id)


def keep_open(request: Request, chat: OpenChat | None) -> None:
    """From this answer on it is this one; None closes it."""
    request.state.open_chat = chat
    request.state.chat_cookie = "" if chat is None else chat.key


def settle(request: Request, response: Response) -> Response:
    """Tell the browser what has become of the open chat, if that has changed."""
    key: str | None = getattr(request.state, "chat_cookie", None)
    if key:
        response.set_cookie(
            CHAT_COOKIE,
            key,
            max_age=settings_of(request).session_days * 86400,
            httponly=True,
            samesite="lax",
            secure=uses_https(request),
        )
    elif key is not None:
        response.delete_cookie(
            CHAT_COOKIE, httponly=True, samesite="lax", secure=uses_https(request)
        )
    return response

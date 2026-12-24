"""Who is asking: the session cookie, the user behind it, the language and the address.

Routes take `CurrentUser` or `AdminUser` as a parameter; both turn away whoever may not see the
page before the route runs.
"""

from ipaddress import ip_address
from typing import Annotated, Final
from urllib.parse import quote

from fastapi import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from harvester.accounts.service import AccountService, Language, UserView
from harvester.settings import Settings
from harvester.ui.i18n import known_language, negotiate

SESSION_COOKIE: Final = "harvester_session"
LANGUAGE_COOKIE: Final = "harvester_language"
_LANGUAGE_COOKIE_SECONDS: Final = 365 * 86400
# What a user can reach before an own password has replaced the start password.
_BEFORE_OWN_PASSWORD: Final = frozenset({"/account", "/account/password", "/account/language"})


def accounts_of(request: Request) -> AccountService:
    service: AccountService = request.app.state.accounts
    return service


def settings_of(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def see_other(path: str) -> Response:
    """Send the browser on with a GET."""
    return RedirectResponse(path, status_code=303)


class _GoTo(HTTPException):
    """Ends a dependency with a redirect."""

    def __init__(self, path: str) -> None:
        super().__init__(303, headers={"location": path})


def page_path(request: Request) -> str:
    """The page to come back to: the path itself, or for a form the page it belongs to
    (``/users`` for ``/users/3/role``)."""
    path: str = request.scope["path"]
    if not path.startswith("/"):  # "OPTIONS *", or a request line with a whole URL
        return "/"
    if request.method != "GET":
        path = "/" + path.split("/")[1]
    return quote(path)


def visitor(request: Request) -> UserView | None:
    """The user who is logged in, or None; read once per request."""
    if not hasattr(request.state, "visitor"):
        token = request.cookies.get(SESSION_COOKIE)
        request.state.visitor = accounts_of(request).user_for(token) if token else None
    user: UserView | None = request.state.visitor
    return user


def current_user(request: Request) -> UserView:
    """Dependency: the user who is logged in. Everybody else goes to the setup or the login, and
    a user with a start password to the own account."""
    user = visitor(request)
    if user is None:
        if accounts_of(request).setup_state() == "open":
            raise _GoTo("/setup")
        raise _GoTo(f"/login?next={quote(page_path(request), safe='')}")
    if user.must_change_password and request.scope["path"] not in _BEFORE_OWN_PASSWORD:
        raise _GoTo("/account")
    return user


type CurrentUser = Annotated[UserView, Depends(current_user)]


def admin_user(user: CurrentUser) -> UserView:
    """Dependency: the user who is logged in, when it is an admin; else 403."""
    if user.role != "admin":
        raise HTTPException(403)
    return user


type AdminUser = Annotated[UserView, Depends(admin_user)]


def language_of(request: Request) -> Language:
    """The user's own language, else the cookie, else what the browser prefers, else
    ``UI_DEFAULT_LANGUAGE``."""
    user = visitor(request)
    return (
        (user.language if user is not None else None)
        or known_language(request.cookies.get(LANGUAGE_COOKIE))
        or negotiate(
            request.headers.get("accept-language"), settings_of(request).ui_default_language
        )
    )


def _last(request: Request, header: str) -> str:
    """The last entry of a list header: the one that the proxy in front of us added."""
    values = request.headers.getlist(header)
    return values[-1].rpartition(",")[2].strip() if values else ""


def client_of(request: Request) -> str:
    """The address of the visitor for the limit on failed logins."""
    try:
        return str(ip_address(_last(request, "x-forwarded-for")))
    except ValueError:
        return request.client.host if request.client is not None else ""


def _over_https(request: Request) -> bool:
    return "https" in (request.scope["scheme"], _last(request, "x-forwarded-proto").lower())


def start_session(request: Request, response: Response, token: str) -> None:
    """Set the session cookie. It is ``Secure`` only over HTTPS: opened by IP address over plain
    HTTP, a browser would drop it."""
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings_of(request).session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=_over_https(request),
    )


def end_session(request: Request, response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, samesite="lax", secure=_over_https(request)
    )


def remember_language(request: Request, response: Response, language: Language) -> None:
    """Keep the language in this browser, for the pages before the login."""
    response.set_cookie(
        LANGUAGE_COOKIE,
        language,
        max_age=_LANGUAGE_COOKIE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_over_https(request),
    )

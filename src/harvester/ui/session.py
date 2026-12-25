"""Who is asking: the session cookie, the user behind it, the language and the address.

Routes take `CurrentUser` or `AdminUser` as a parameter; both turn away whoever may not see the
page before the route runs.
"""

from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address
from typing import Annotated, Final
from urllib.parse import quote, urlsplit

from fastapi import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from harvester.accounts.service import AccountService, Language, UserView
from harvester.settings import Settings
from harvester.tracing import holds_secret
from harvester.ui.i18n import known_language, negotiate
from harvester.ui.security import is_host, local_or_start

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


STOP_POLLING: Final = 286  # for htmx a good answer, after which it does not ask again


def for_live_part(request: Request) -> bool:
    """Whether htmx asks, for a part of a page that is open already."""
    return request.headers.get("hx-request") == "true"


class _GoTo(HTTPException):
    """Ends a dependency with a redirect. For a live part the whole page goes there: a plain
    redirect would put the other page into the middle of this one."""

    def __init__(self, request: Request, path: str) -> None:
        if for_live_part(request):
            super().__init__(204, headers={"hx-redirect": path})
        else:
            super().__init__(303, headers={"location": path})


def page_path(request: Request) -> str:
    """The page to come back to: the path itself, or for a form the page it belongs to
    (``/users`` for ``/users/3/role``)."""
    path: str = request.scope["path"]
    if not path.startswith("/"):  # "OPTIONS *", or a request line with a whole URL
        return "/"
    if holds_secret(path):  # the address of a stable link, which no page may show
        return "/"
    if request.method != "GET":
        path = "/" + path.split("/")[1]
    return quote(path)


def _open_page(request: Request) -> str:
    """The page to come back to after the login, for a live part the one that it belongs to."""
    if not for_live_part(request):
        return page_path(request)
    try:
        parts = urlsplit(request.headers.get("hx-current-url", ""))
    except ValueError:
        return "/"
    return local_or_start(parts.path + (f"?{parts.query}" if parts.query else ""))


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
            raise _GoTo(request, "/setup")
        raise _GoTo(request, f"/login?next={quote(_open_page(request), safe='')}")
    if user.must_change_password and request.scope["path"] not in _BEFORE_OWN_PASSWORD:
        raise _GoTo(request, "/account")
    return user


type CurrentUser = Annotated[UserView, Depends(current_user)]


def admin_user(request: Request, user: CurrentUser) -> UserView:
    """Dependency: the user who is logged in, when it is an admin; else 403. A page whose live
    part is refused is loaded again, and then says so itself."""
    if user.role != "admin":
        raise HTTPException(403, headers={"hx-refresh": "true"} if for_live_part(request) else None)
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


def _address(text: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(text)
    except ValueError:
        return None
    mapped = address.ipv4_mapped if isinstance(address, IPv6Address) else None
    return mapped or address


def client_of(request: Request) -> str:
    """The address of the visitor for the limit on failed logins; of IPv6 the part that a
    connection has, since the rest changes all the time. What ``X-Forwarded-For`` says counts only
    from a private address, where the proxy is: a stranger could write another one each time."""
    peer = request.client.host if request.client is not None else ""
    sender = _address(peer)
    if sender is not None and sender.is_private:
        sender = _address(_last(request, "x-forwarded-for")) or sender
    if isinstance(sender, IPv6Address):
        return str(IPv6Network((sender, 64), strict=False))
    return peer if sender is None else str(sender)


def uses_https(request: Request) -> bool:
    """Whether the browser came over HTTPS, perhaps to a proxy in front of us."""
    return "https" in (request.scope["scheme"], _last(request, "x-forwarded-proto").lower())


def base_url(request: Request) -> str:
    """The address of this service as others reach it: ``DOMAIN``, else what the user has open."""
    if domain := settings_of(request).domain:
        return f"https://{domain}"
    host = request.headers.get("host", "")
    return f"{'https' if uses_https(request) else 'http'}://{host}" if is_host(host) else ""


def start_session(request: Request, response: Response, token: str) -> None:
    """Set the session cookie. It is ``Secure`` only over HTTPS: opened by IP address over plain
    HTTP, a browser would drop it."""
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings_of(request).session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=uses_https(request),
    )


def end_session(request: Request, response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, samesite="lax", secure=uses_https(request)
    )


def remember_language(request: Request, response: Response, language: Language) -> None:
    """Keep the language in this browser, for the pages before the login."""
    response.set_cookie(
        LANGUAGE_COOKIE,
        language,
        max_age=_LANGUAGE_COOKIE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=uses_https(request),
    )

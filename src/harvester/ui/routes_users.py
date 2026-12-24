"""The management of users, for admins only."""

from typing import Annotated, Final

from fastapi import APIRouter, Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.errors import AccountError, LastAdminError
from harvester.accounts.service import Role, UserView
from harvester.ui.forms import Form, Problem, SentForm, explain, incomplete, missing
from harvester.ui.i18n import translate
from harvester.ui.session import AdminUser, accounts_of, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

_ROLES: Final[dict[str, Role]] = {"admin": "admin", "user": "user"}
_ACTIVE: Final = {"true": True, "false": False}
_SAVED: Final = "/users?saved=1"


def _user_id(user_id: str) -> int:
    """Dependency: the id in the path; one that cannot exist is a 404, as an unknown one."""
    if not user_id.isascii() or not user_id.isdigit() or len(user_id) > 15:
        raise HTTPException(404)
    return int(user_id)


type UserId = Annotated[int, Depends(_user_id)]


def _users_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    return render(
        request,
        "users.html",
        problem=problem,
        users=accounts_of(request).list_users(),
        name=form["name"].strip(),
        role=form["role"],
        saved=problem is None and "saved" in request.query_params,
    )


def _start_password_page(
    request: Request, user: UserView, start_password: str, *, created: bool
) -> Response:
    """The only page that ever shows this password."""
    return render(
        request,
        "user_created.html",
        name=user.name,
        start_password=start_password,
        created=created,
    )


@router.get("/users")
def users(request: Request, _admin: AdminUser) -> Response:
    return _users_page(request, Form())


@router.post("/users")
def create_user(request: Request, _admin: AdminUser, form: SentForm) -> Response:
    problem = missing(request, form, "name")
    role = _ROLES.get(form["role"])
    if problem is None and role is None:
        text = translate(language_of(request), "problem.role_missing")
        problem = Problem(422, text, "role")
    if problem is not None or role is None:
        return _users_page(request, form, problem)
    try:
        user, start_password = accounts_of(request).create_user(form["name"].strip(), role)
    except AccountError as error:
        return _users_page(request, form, explain(request, error))
    return _start_password_page(request, user, start_password, created=True)


@router.post("/users/{user_id}/reset-password")
def reset_password(request: Request, _admin: AdminUser, user_id: UserId) -> Response:
    accounts = accounts_of(request)
    start_password = accounts.reset_password(user_id)
    user = next(user for user in accounts.list_users() if user.id == user_id)
    return _start_password_page(request, user, start_password, created=False)


@router.post("/users/{user_id}/role")
def set_role(request: Request, admin: AdminUser, user_id: UserId, form: SentForm) -> Response:
    role = _ROLES.get(form["role"])
    if role is None:
        return _users_page(request, Form(), incomplete(request))
    try:
        accounts_of(request).set_role(user_id, role)
    except LastAdminError as error:
        return _users_page(request, Form(), explain(request, error))
    # Whoever gives up the own admin role may not see the list any more.
    return see_other("/" if user_id == admin.id and role != "admin" else _SAVED)


@router.post("/users/{user_id}/active")
def set_active(request: Request, admin: AdminUser, user_id: UserId, form: SentForm) -> Response:
    active = _ACTIVE.get(form["active"])
    if active is None:
        return _users_page(request, Form(), incomplete(request))
    try:
        accounts_of(request).set_active(user_id, active)
    except LastAdminError as error:
        return _users_page(request, Form(), explain(request, error))
    # A deactivation has ended the sessions, also the own one.
    return see_other("/login" if user_id == admin.id and not active else _SAVED)

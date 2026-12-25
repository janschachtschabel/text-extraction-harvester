"""The management of users, for admins only."""

from functools import partial
from typing import Final
from urllib.parse import urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.errors import (
    AccountError,
    LastAdminError,
    StillActiveError,
    UserNotFoundError,
)
from harvester.accounts.service import Role, UserView
from harvester.ui.forms import Form, Problem, RowId, SentForm, explain, incomplete, missing
from harvester.ui.i18n import translate
from harvester.ui.lists import ROW_CHOICES, other_rows, pager_of, place_of, sheet_of
from harvester.ui.session import AdminUser, accounts_of, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

_ROLES: Final[dict[str, Role]] = {"admin": "admin", "user": "user"}
_ACTIVE: Final = {"true": True, "false": False}
_MAX_TEXT: Final = 200  # of a search
_SAVED: Final = "/users?saved=1"


def _path(text: str, page: int) -> str:
    values = {"text": text, "page": page if page > 1 else None}
    query = urlencode({name: value for name, value in values.items() if value})
    return f"/users?{query}" if query else "/users"


def _users_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    values = request.query_params
    text, place = values.get("text", "").strip()[:_MAX_TEXT], place_of(request, values)
    if elsewhere := other_rows(request, place, _path(text, place.page)):
        return elsewhere
    everybody = accounts_of(request).list_users()
    found = [one for one in everybody if text.casefold() in one.name.casefold()]
    sheet = sheet_of(found, place)
    return render(
        request,
        "users.html",
        problem=problem,
        users=sheet,
        text=text,
        has_filter=bool(text) or len(everybody) > ROW_CHOICES[0],
        is_alone=len(everybody) == 1,
        pager=pager_of(sheet, place.rows, partial(_path, text), card="list"),
        name=form["name"].strip(),
        role=form["role"],
        saved=problem is None and "saved" in request.query_params,
        removed=problem is None and "removed" in request.query_params,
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
def reset_password(request: Request, _admin: AdminUser, user_id: RowId) -> Response:
    accounts = accounts_of(request)
    start_password = accounts.reset_password(user_id)
    user = next(user for user in accounts.list_users() if user.id == user_id)
    return _start_password_page(request, user, start_password, created=False)


@router.post("/users/{user_id}/role")
def set_role(request: Request, admin: AdminUser, user_id: RowId, form: SentForm) -> Response:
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
def set_active(request: Request, admin: AdminUser, user_id: RowId, form: SentForm) -> Response:
    active = _ACTIVE.get(form["active"])
    if active is None:
        return _users_page(request, Form(), incomplete(request))
    try:
        accounts_of(request).set_active(user_id, active)
    except LastAdminError as error:
        return _users_page(request, Form(), explain(request, error))
    # A deactivation has ended the sessions, also the own one.
    return see_other("/login" if user_id == admin.id and not active else _SAVED)


@router.post("/users/{user_id}/remove")
def remove_user(request: Request, admin: AdminUser, user_id: RowId, form: SentForm) -> Response:
    accounts, language = accounts_of(request), language_of(request)
    user = next((one for one in accounts.list_users() if one.id == user_id), None)
    if user is None:
        raise UserNotFoundError
    if user.active:
        return _users_page(request, Form(), explain(request, StillActiveError()))
    if form["sure"] != "yes":
        return render(
            request,
            "confirm.html",
            question=translate(language, "users.remove_title", name=user.name),
            consequence=translate(language, "users.remove_text", name=user.name),
            yes=translate(language, "users.remove_yes"),
            action=f"/users/{user_id}/remove",
            return_to="/users",
        )
    try:
        accounts.remove_user(user_id, admin.id)
    except AccountError as error:
        return _users_page(request, Form(), explain(request, error))
    return see_other("/users?removed=1")

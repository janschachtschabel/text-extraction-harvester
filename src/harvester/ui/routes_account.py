"""The own account: password and language."""

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts import passwords
from harvester.accounts.errors import AccountError, LoginFailedError
from harvester.ui.forms import Problem, SentForm, explain, missing, not_repeated
from harvester.ui.i18n import known_language, translate
from harvester.ui.security import local_or_start
from harvester.ui.session import (
    CurrentUser,
    accounts_of,
    language_of,
    remember_language,
    see_other,
    start_session,
)
from harvester.ui.templating import render

router = APIRouter()


def _account_page(request: Request, problem: Problem | None = None) -> Response:
    return render(
        request,
        "account.html",
        problem=problem,
        saved=problem is None and "saved" in request.query_params,
        min_length=passwords.MIN_LENGTH,
    )


@router.get("/account")
def account(request: Request, _user: CurrentUser) -> Response:
    return _account_page(request)


@router.post("/account/password")
def change_password(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """A new password ends every session of the user, so this browser gets a new one."""
    problem = missing(request, form, "current_password", "new_password") or not_repeated(
        request, form, "new_password"
    )
    if problem is not None:
        return _account_page(request, problem)
    try:
        token = accounts_of(request).change_password(
            user.id, form["current_password"], form["new_password"]
        )
    except LoginFailedError:
        text = translate(language_of(request), "problem.current_password_wrong")
        return _account_page(request, Problem(422, text, "current_password"))
    except AccountError as error:
        return _account_page(request, explain(request, error, rule_field="new_password"))
    response = see_other("/" if user.must_change_password else "/account?saved=1")
    start_session(request, response, token)
    return response


@router.post("/account/language")
def choose_own_language(request: Request, user: CurrentUser, form: SentForm) -> Response:
    language = known_language(form["language"])
    if language is None:
        raise HTTPException(422)
    accounts_of(request).set_language(user.id, language)
    response = see_other(local_or_start(form["next"]))
    remember_language(request, response, language)  # so the login page keeps it
    return response

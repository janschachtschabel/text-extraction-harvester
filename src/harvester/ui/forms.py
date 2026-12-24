"""Reading forms, and what is wrong with them.

Forms are parsed here and not by FastAPI, which would answer a missing field with JSON.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Final
from urllib.parse import parse_qsl

from fastapi import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request

from harvester.accounts import passwords
from harvester.accounts.errors import (
    AccountError,
    BusyError,
    LastAdminError,
    LoginFailedError,
    NameInvalidError,
    NameTakenError,
    PasswordRuleError,
    PasswordUnchangedError,
    SetupCodeError,
    TooManyAttemptsError,
)
from harvester.ui.i18n import translate, translate_count
from harvester.ui.session import language_of

_FORM_TYPE: Final = "application/x-www-form-urlencoded"
_MAX_FIELDS: Final = 50
BUSY_RETRY_SECONDS: Final = 10


class Form(dict[str, str]):
    """The fields of a form. One that was not sent is empty."""

    def __missing__(self, _name: str) -> str:
        return ""


async def _read_form(request: Request) -> Form:
    """Dependency: the form of the request, empty when the body is none. `SecurityMiddleware`
    bounds the body."""
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != _FORM_TYPE:
        return Form()
    text = (await request.body()).decode("utf-8", "replace")
    try:
        return Form(parse_qsl(text, keep_blank_values=True, max_num_fields=_MAX_FIELDS))
    except ValueError:  # too many fields
        return Form()


type SentForm = Annotated[Form, Depends(_read_form)]


def whole_number(text: str) -> int | None:
    """The number that ``text`` is, if it is a plain one that fits into the database."""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 15 else None


def _row_id(request: Request) -> int:
    """Dependency: the one id in the path; one that cannot exist is a 404, as an unknown one."""
    (text,) = request.path_params.values()
    number = whole_number(text)
    if number is None:
        raise HTTPException(404)
    return number


type RowId = Annotated[int, Depends(_row_id)]


@dataclass(frozen=True)
class Problem:
    """Why a form was refused: ``text`` is shown at ``field``, or above the form without one."""

    status: int
    text: str
    field: str | None = None
    headers: Mapping[str, str] | None = None


_MISSING: Final = {
    "name": "problem.name_missing",
    "password": "problem.password_missing",
    "current_password": "problem.current_password_missing",
    "new_password": "problem.new_password_missing",
}


def missing(request: Request, form: Form, *names: str) -> Problem | None:
    """The first of the fields ``names`` that ``form`` leaves empty."""
    for name in names:
        if not form[name].strip():
            return Problem(422, translate(language_of(request), _MISSING[name]), name)
    return None


def not_repeated(request: Request, form: Form, name: str) -> Problem | None:
    """A problem at ``password_repeat`` unless it equals the new password in the field ``name``:
    a typo there would lock the user out."""
    if form["password_repeat"] == form[name]:
        return None
    text = translate(language_of(request), "problem.password_repeat")
    return Problem(422, text, "password_repeat")


def incomplete(request: Request) -> Problem:
    """A form that our own pages do not send."""
    return Problem(422, translate(language_of(request), "error.422.text"))


# The errors with a fixed answer: status, field and text key.
_ANSWERS: Final[Mapping[type[AccountError], tuple[int, str | None, str]]] = {
    SetupCodeError: (422, "code", "problem.setup_code"),
    NameInvalidError: (422, "name", "problem.name_invalid"),
    NameTakenError: (409, "name", "problem.name_taken"),
    PasswordUnchangedError: (422, "new_password", "problem.password_unchanged"),
    LoginFailedError: (401, None, "problem.login_failed"),
    LastAdminError: (409, None, "problem.last_admin"),
}


def explain(request: Request, error: AccountError, *, rule_field: str = "password") -> Problem:
    """What to tell the visitor about ``error``; ``rule_field`` is the input of the new
    password. An error that no form can cause is raised again."""
    language = language_of(request)
    if isinstance(error, TooManyAttemptsError):
        minutes = math.ceil(error.retry_after / 60)
        text = translate_count(language, "problem.too_many", minutes)
        return Problem(429, text, headers={"retry-after": str(error.retry_after)})
    if isinstance(error, BusyError):
        text = translate(language, "problem.busy")
        return Problem(503, text, headers={"retry-after": str(BUSY_RETRY_SECONDS)})
    if isinstance(error, PasswordRuleError):
        text = translate(
            language,
            "problem.password_length",
            min=passwords.MIN_LENGTH,
            max=passwords.MAX_LENGTH,
        )
        return Problem(422, text, rule_field)
    if type(error) not in _ANSWERS:
        raise error
    status, name, key = _ANSWERS[type(error)]
    return Problem(status, translate(language, key), name)

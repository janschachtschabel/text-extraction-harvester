"""Reading forms, and what is wrong with them.

Forms are parsed here and not by FastAPI, which would answer a missing field with JSON.
"""

import math
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated, BinaryIO, Final, Self
from urllib.parse import parse_qsl

from fastapi import Depends
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request

from harvester import disk
from harvester.accounts import passwords
from harvester.accounts.errors import (
    AccountError,
    BusyError,
    LastAdminError,
    LoginFailedError,
    NameInvalidError,
    NameTakenError,
    OwnAccountError,
    PasswordRuleError,
    PasswordUnchangedError,
    SetupCodeError,
    StillActiveError,
    TooManyAttemptsError,
)
from harvester.ui.i18n import translate, translate_count
from harvester.ui.session import language_of

_FORM_TYPE: Final = "application/x-www-form-urlencoded"
_UPLOAD_TYPE: Final = "multipart/form-data"
_MAX_FIELDS: Final = 500
_MAX_TEXT: Final = 5_000_000  # bytes of a text beside a file; unlike that it is kept in memory
MOST_FILES: Final = 100  # in one form
BUSY_RETRY_SECONDS: Final = 10


class Form(dict[str, str]):
    """The fields of a form. One that was not sent is empty; of a repeated one this is the last
    value, and ``all`` has every one."""

    _pairs: tuple[tuple[str, str], ...] = ()

    @classmethod
    def of(cls, pairs: Iterable[tuple[str, str]]) -> Self:
        form = cls(pairs := tuple(pairs))
        form._pairs = pairs
        return form

    def all(self, name: str) -> list[str]:
        return [value for one, value in self._pairs if one == name]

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
        return Form.of(parse_qsl(text, keep_blank_values=True, max_num_fields=_MAX_FIELDS))
    except ValueError:  # too many fields
        return Form()


type SentForm = Annotated[Form, Depends(_read_form)]


@dataclass(frozen=True)
class Upload:
    """A form with files, which lie on the disk until they are asked for."""

    form: Form
    files: Sequence[tuple[str, BinaryIO]] = field(default=(), repr=False)  # the names, as sent

    @property
    def name(self) -> str:
        """Of the first file; empty without one."""
        return self.files[0][0] if self.files else ""

    @property
    def content(self) -> bytes:
        """The first file, read anew: of several uploads at once only the one whose turn it is has
        to be in memory."""
        return self.contents()[0][1] if self.files else b""

    def contents(self) -> list[tuple[str, bytes]]:
        """All files, by their names."""
        found = []
        for name, file in self.files:
            file.seek(0)
            found.append((name, file.read()))
        return found


@asynccontextmanager
async def _received(request: Request, most_files: int) -> AsyncIterator[Upload]:
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != _UPLOAD_TYPE:
        yield Upload(Form())
        return
    try:
        sent = await request.form(
            max_files=most_files, max_fields=_MAX_FIELDS, max_part_size=_MAX_TEXT
        )
    except HTTPException as error:
        if error.status_code != 400:
            raise
        if "exceeded maximum size" in str(error.detail):  # a text, since a file has no such bound
            raise HTTPException(413, "error.pasted_too_large") from None
        yield Upload(Form())  # broken, or more than allowed
        return
    except OSError as error:
        if disk.is_full_error(error):
            raise HTTPException(507) from None
        raise
    try:
        every = sent.multi_items()
        pairs = [(name, one) for name, one in every if isinstance(one, str)]
        files = [one for _, one in every if isinstance(one, UploadFile)]
        yield Upload(Form.of(pairs), [(one.filename, one.file) for one in files if one.filename])
    finally:
        await sent.close()


async def _sent_upload(request: Request) -> AsyncIterator[Upload]:
    """Dependency: a form with at most one file. A route names the user before it, so that nobody
    else gets a large body read."""
    async with _received(request, 1) as upload:
        yield upload


async def _sent_uploads(request: Request) -> AsyncIterator[Upload]:
    """Dependency: the same with several files."""
    async with _received(request, MOST_FILES) as upload:
        yield upload


type SentUpload = Annotated[Upload, Depends(_sent_upload)]
type SentUploads = Annotated[Upload, Depends(_sent_uploads)]


def whole_number(text: str) -> int | None:
    """The number that ``text`` is, if it is a plain one that fits into the database."""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 15 else None


def _path_id(request: Request, position: int) -> int:
    """One that cannot exist is a 404, as an unknown one."""
    number = whole_number(list(request.path_params.values())[position])
    if number is None:
        raise HTTPException(404)
    return number


def _row_id(request: Request) -> int:
    """Dependency: the first id in the path."""
    return _path_id(request, 0)


def _second_id(request: Request) -> int:
    """Dependency: the id behind it, as in ``/sources/3/results/7``."""
    return _path_id(request, 1)


type RowId = Annotated[int, Depends(_row_id)]
type SecondId = Annotated[int, Depends(_second_id)]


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
    OwnAccountError: (409, None, "problem.own_account"),
    StillActiveError: (409, None, "problem.still_active"),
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

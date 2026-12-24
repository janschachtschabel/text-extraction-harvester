"""The Jinja templates and what each of them can use.

Every template gets ``t`` and ``tn`` (texts), ``ago``, ``lang``, ``user`` (None before the
login), ``navigation``, ``here`` (the page to come back to) and ``problem`` (what is wrong with
the form that was sent, or None).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Final

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from harvester.accounts.service import Language, UserView
from harvester.ui.forms import Problem
from harvester.ui.i18n import LANGUAGES, translate, translate_count
from harvester.ui.session import language_of, page_path, visitor


@dataclass(frozen=True)
class NavigationItem:
    """An entry of the navigation; its text is ``nav.<key>``."""

    key: str
    path: str
    admin_only: bool = False


NAVIGATION: Final = (
    NavigationItem("start", "/"),
    NavigationItem("users", "/users", admin_only=True),
)

# StrictUndefined: a misspelt name in a template is an error, not an empty text.
_ENVIRONMENT: Final = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def _navigation(user: UserView | None) -> list[NavigationItem]:
    """What ``user`` can open now; with a start password that is only the own account."""
    if user is None or user.must_change_password:
        return []
    return [item for item in NAVIGATION if user.role == "admin" or not item.admin_only]


def time_ago(language: Language, moment: datetime, now: datetime) -> str:
    """How long ago ``moment`` was. A clock time would need the visitor's time zone."""
    hours = int((now - moment).total_seconds() // 3600)
    if hours < 1:
        return translate(language, "time.recently")
    if hours < 24:
        return translate_count(language, "time.hours_ago", hours)
    return translate_count(language, "time.days_ago", hours // 24)


def render(
    request: Request,
    template: str,
    /,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    problem: Problem | None = None,
    **context: Any,
) -> Response:
    """The page ``template`` in the language of the visitor. A ``problem`` brings its own status
    and headers."""
    if problem is not None:
        status_code, headers = problem.status, problem.headers
    language = language_of(request)
    user = visitor(request)
    now: datetime = request.app.state.now()
    values = {
        "t": partial(translate, language),
        "tn": partial(translate_count, language),
        "ago": lambda moment: time_ago(language, moment, now),
        "lang": language,
        "languages": LANGUAGES,
        "user": user,
        "navigation": _navigation(user),
        "here": page_path(request),
        "problem": problem,
        **context,
    }
    content = _ENVIRONMENT.get_template(template).render(values)
    return HTMLResponse(content, status_code, headers)

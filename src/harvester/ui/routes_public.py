"""The pages before the login, the start page and the logout."""

from typing import Final
from urllib.parse import quote

from fastapi import APIRouter
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from harvester import disk
from harvester.accounts import passwords
from harvester.accounts.errors import AccountError, SetupClosedError
from harvester.ui.chat_column import keep_open, settle
from harvester.ui.chat_words import chat_values, first_questions, new_talk
from harvester.ui.forms import Form, Problem, SentForm, explain, missing, not_repeated
from harvester.ui.i18n import known_language, translate
from harvester.ui.routes_llm import kept_llm_keys_of
from harvester.ui.routes_workers import kept_keys_of, queue_of, worker_summary
from harvester.ui.security import local_or_start
from harvester.ui.session import (
    SESSION_COOKIE,
    CurrentUser,
    accounts_of,
    client_of,
    end_session,
    for_live_part,
    language_of,
    remember_language,
    see_other,
    settings_of,
    start_session,
    visitor,
)
from harvester.ui.start_page import running_values, start_values
from harvester.ui.templating import render

router = APIRouter()

_DOWN: Final = ("faulty", "unreachable")  # workers that somebody has to look at


@router.get("/")
def start(request: Request, user: CurrentUser) -> Response:
    is_admin = user.role == "admin"
    summary = worker_summary(request)
    # Without a worker nothing that somebody asks for could be done.
    questions = first_questions(request)
    talk = new_talk(request, questions)
    return render(
        request,
        "start.html",
        user_count=len(accounts_of(request).list_users()) if is_admin else 0,
        has_worker=bool(summary),
        workers_down=sum(count for state, count in summary if state in _DOWN) if is_admin else 0,
        space=disk.low(settings_of(request).data_dir) if is_admin else None,
        failed=queue_of(request).failed_pages(),
        asks_for_model=is_admin and talk.state.problem == "no_profile",
        **chat_values(talk if summary and talk.state.ready else None),
        **start_values(request),
    )


@router.get("/jobs/now")
def running_jobs(request: Request, _user: CurrentUser) -> Response:
    """The live part of the start page."""
    if not for_live_part(request):
        return see_other("/")
    return render(request, "_start_jobs.html", **running_values(request))


def _setup_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    return render(
        request,
        "setup.html",
        name=form["name"].strip(),
        min_length=passwords.MIN_LENGTH,
        code_required=settings_of(request).setup_code is not None,
        minutes=settings_of(request).setup_window_minutes,
        problem=problem,
    )


@router.get("/setup")
def setup_page(request: Request) -> Response:
    if accounts_of(request).setup_state() != "open":
        return see_other("/login")
    return _setup_page(request, Form())


@router.post("/setup")
def setup(request: Request, form: SentForm) -> Response:
    accounts = accounts_of(request)
    if accounts.setup_state() == "open":
        problem = missing(request, form, "name", "password") or not_repeated(
            request, form, "password"
        )
        if problem is not None:
            return _setup_page(request, form, problem)
    try:
        token = accounts.complete_setup(
            form["name"].strip(), form["password"], form["code"], client_of(request)
        )
    except SetupClosedError:
        text = translate(language_of(request), "problem.setup_closed")
        return _login_page(request, Form(), Problem(409, text))
    except AccountError as error:
        return _setup_page(request, form, explain(request, error))
    response = see_other("/")
    start_session(request, response, token)
    return response


def _login_page(request: Request, form: Form, problem: Problem | None = None) -> Response:
    target = local_or_start(form["next"])
    return render(
        request,
        "login.html",
        name=form["name"].strip(),
        next=target,
        here="/login" if target == "/" else f"/login?next={quote(target, safe='')}",
        setup_expired=accounts_of(request).setup_state() == "expired",
        minutes=settings_of(request).setup_window_minutes,
        problem=problem,
    )


@router.get("/login")
def login_page(request: Request) -> Response:
    if visitor(request) is not None:
        return see_other("/")
    if accounts_of(request).setup_state() == "open":
        return see_other("/setup")
    return _login_page(request, Form(next=request.query_params.get("next", "")))


@router.post("/login")
def login(request: Request, form: SentForm) -> Response:
    problem = missing(request, form, "name", "password")
    if problem is not None:
        return _login_page(request, form, problem)
    try:
        token = accounts_of(request).log_in(
            form["name"].strip(), form["password"], client_of(request)
        )
    except AccountError as error:
        return _login_page(request, form, explain(request, error))
    if replaced := request.cookies.get(SESSION_COOKIE):
        accounts_of(request).log_out(replaced)  # the new cookie takes its place
    response = see_other(local_or_start(form["next"]))
    start_session(request, response, token)
    return response


@router.post("/logout")
def logout(request: Request) -> Response:
    if (user := visitor(request)) is not None:
        kept_keys_of(request).drop_all_of(user.id)
        kept_llm_keys_of(request).drop_all_of(user.id)
    if token := request.cookies.get(SESSION_COOKIE):
        accounts_of(request).log_out(token)
    response = see_other("/login")
    end_session(request, response)
    keep_open(request, None)
    return settle(request, response)


@router.post("/language")
def choose_language(request: Request, form: SentForm) -> Response:
    """The language of this browser, for the pages before the login."""
    language = known_language(form["language"])
    if language is None:
        raise HTTPException(422)
    response = see_other(local_or_start(form["next"]))
    remember_language(request, response, language)
    return response

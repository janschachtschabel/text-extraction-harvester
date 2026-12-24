"""The language models, for admins only: which ones there are, what they cost, and the form to
connect one."""

import asyncio
import re
from decimal import Decimal
from typing import Final, cast

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language, UserView
from harvester.chat.caps import cap_of
from harvester.llm.client import Effort, Profile
from harvester.llm.errors import InputProblem, LlmInputError, ProfileInUseError
from harvester.llm.profiles import (
    EFFORTS,
    MAX_CALLS,
    MAX_PRICE,
    MAX_REQUESTS,
    MAX_TEXT_TOKENS,
    MIN_TEXT_TOKENS,
    CheckResult,
    ProfileData,
    ProfileService,
    ProfileView,
    check,
)
from harvester.secrets import SecretUnreadableError
from harvester.selection.service import CAP as SELECTION_CAP
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete, missing, whole_number
from harvester.ui.i18n import format_number, translate
from harvester.ui.kept_keys import KeptKey, KeptKeys
from harvester.ui.routes_workers import is_own_machine
from harvester.ui.session import AdminUser, language_of, see_other
from harvester.ui.templating import render

router = APIRouter()

type LlmCheck = tuple[Profile, CheckResult]  # what was checked, and what came out

_CHECK_SECONDS: Final = 60  # somebody waits in front of the form; tools take 15 of them
_ENABLED: Final = {"true": True, "false": False}
# The texts are `llm.done.<key>`.
_DONE: Final = frozenset({"added", "changed", "removed", "chosen", "chosen_chat", "no_chat"})
_PRICES: Final = ("price_input", "price_cached", "price_output")
_FIELDS: Final[dict[InputProblem, str]] = {
    "name_invalid": "name",
    "name_taken": "name",
    "url_scheme": "base_url",
    "url_host": "base_url",
    "url_credentials": "base_url",
    "url_query": "base_url",
    "url_invalid": "base_url",
    "key_missing": "key",
    "key_invalid": "key",
    "model_invalid": "model",
    "calls_range": "calls_at_once",
    "requests_range": "requests_per_minute",
    "tokens_range": "text_tokens",
    "price_input_invalid": "price_input",
    "price_cached_invalid": "price_cached",
    "price_output_invalid": "price_output",
    "price_input_missing": "price_input",
    "price_output_missing": "price_output",
}


def profiles_of(request: Request) -> ProfileService:
    service: ProfileService = request.app.state.llm_profiles
    return service


def kept_llm_keys_of(request: Request) -> KeptKeys[LlmCheck]:
    memory: KeptKeys[LlmCheck] = request.app.state.kept_llm_keys
    return memory


# The page


def _page(request: Request, problem: Problem | None = None) -> Response:
    service = profiles_of(request)
    profiles = service.list()
    done = request.query_params.get("done")
    checked = whole_number(request.query_params.get("checked", ""))
    return render(
        request,
        "llm.html",
        problem=problem,
        profiles=profiles,
        spent=service.spent_this_month(),
        done=done if done in _DONE else None,
        checked=next((one for one in profiles if one.id == checked), None),
        chat_cap=cap_of(None),
        selection_cap=SELECTION_CAP,
    )


@router.get("/llm")
def language_models(request: Request, _admin: AdminUser) -> Response:
    return _page(request)


# The form


def _price_text(language: Language, price: Decimal | None) -> str:
    """As it is typed: with a comma in German, and without a point for the thousands."""
    if price is None:
        return ""
    exponent = price.normalize().as_tuple().exponent
    digits = max(2, -exponent) if isinstance(exponent, int) else 2
    text = f"{price:.{digits}f}"
    return text.replace(".", ",") if language == "de" else text


def _price(form: Form, name: str) -> Decimal | None:
    text = form[name].strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,9}([.,][0-9]{1,9})?", text):
        raise LlmInputError(cast(InputProblem, f"{name}_invalid"))
    return Decimal(text.replace(",", "."))


def _filled(language: Language, data: ProfileData) -> Form:
    """The form with the values of a profile."""
    form = Form(
        name=data.name,
        base_url=data.base_url,
        model=data.model,
        reasoning_effort=data.reasoning_effort or "",
        calls_at_once=str(data.calls_at_once),
        requests_per_minute=str(data.requests_per_minute or ""),
        text_tokens=str(data.text_tokens),
    )
    form |= {name: _price_text(language, getattr(data, name)) for name in _PRICES}
    return Form(form)


def _priced(form: Form) -> str:
    """The prices in a form together with the model that they are for."""
    return "|".join(form[name].strip() for name in (*_PRICES, "model"))


def _without_old_prices(form: Form) -> Form:
    """Prices belong to a model. When only the model was changed, the prices of the one before
    would show a wrong cost, so they go: an unknown cost is better."""
    *prices, model = form["priced"].split("|", len(_PRICES))
    if model == form["model"].strip() or prices != [form[name].strip() for name in _PRICES]:
        return form
    return Form(form, **dict.fromkeys(_PRICES, ""))


def _data(form: Form) -> ProfileData:
    # 0 is outside of every range, so the service refuses it in its turn, after the name.
    requests = form["requests_per_minute"].strip()
    return ProfileData(
        name=form["name"],
        base_url=form["base_url"],
        model=form["model"],
        reasoning_effort=cast(Effort | None, form["reasoning_effort"] or None),
        calls_at_once=whole_number(form["calls_at_once"].strip()) or 0,
        requests_per_minute=(whole_number(requests) or 0) if requests else None,
        text_tokens=whole_number(form["text_tokens"].strip()) or 0,
        **{name: _price(form, name) for name in _PRICES},
    )


def _form_page(
    request: Request,
    form: Form,
    profile: ProfileView | None,
    *,
    problem: Problem | None = None,
    kept: str = "",
    key_kept: bool = False,
    result: CheckResult | None = None,
) -> Response:
    failure = None if result is None else result.problem
    return render(
        request,
        "llm_form.html",
        form=form,
        profile=profile,
        problem=problem,
        kept=kept,
        key_kept=key_kept,
        result=result,
        own_machine=failure == "unreachable" and is_own_machine(form["base_url"]),
        priced=_priced(form),
        efforts=EFFORTS,
        max_calls=MAX_CALLS,
        min_tokens=MIN_TEXT_TOKENS,
        max_tokens=MAX_TEXT_TOKENS,
    )


def _explain(request: Request, form: Form, error: LlmInputError) -> Problem:
    if error.problem == "name_invalid" and (problem := missing(request, form, "name")):
        return problem
    language = language_of(request)
    text = translate(
        language,
        f"llm_input.{error.problem}",
        max_calls=MAX_CALLS,
        max_requests=format_number(language, MAX_REQUESTS),
        max_price=format_number(language, MAX_PRICE),
        min_tokens=format_number(language, MIN_TEXT_TOKENS),
        max_tokens=format_number(language, MAX_TEXT_TOKENS),
    )
    return Problem(409 if error.problem == "name_taken" else 422, text, _FIELDS[error.problem])


async def _check(profile: Profile) -> CheckResult:
    try:
        async with asyncio.timeout(_CHECK_SECONDS):
            return await check(profile)
    except TimeoutError:
        return CheckResult(problem="timeout")


def _save(service: ProfileService, data: ProfileData, key: str, profile: ProfileView | None) -> int:
    if profile is None:
        return service.create(data, key).id
    service.update(profile.id, data, key)
    return profile.id


async def _submit(
    request: Request, admin: UserView, form: Form, profile: ProfileView | None
) -> Response:
    """Test the connection, or save. A test that fails does not stand in the way of saving."""
    if form["action"] not in ("check", "save") or form["reasoning_effort"] not in ("", *EFFORTS):
        return _form_page(request, form, profile, problem=incomplete(request))
    form = _without_old_prices(form)
    service, memory = profiles_of(request), kept_llm_keys_of(request)
    kept: KeptKey[LlmCheck] | None = memory.find(admin.id, form["kept"])
    key = form["key"].strip() or (kept.key if kept is not None else "")

    def keep(base_url: str, result: LlmCheck | None = None) -> str:
        """The new token replaces the one that came with the form."""
        if kept is not None:
            memory.drop(form["kept"])
        return memory.keep(admin.id, base_url, key, result)

    try:
        data = _data(form)
        if form["action"] == "check":
            own_id = None if profile is None else profile.id
            try:
                draft = await run_in_threadpool(service.draft, data, key, own_id)
            except SecretUnreadableError:
                result = CheckResult(problem="key_unreadable")
                return _form_page(request, form, profile, result=result)
            result = await _check(draft)
            token = keep(draft.base_url, (draft, result))
            form = Form(form, base_url=draft.base_url)
            return _form_page(request, form, profile, kept=token, key_kept=bool(key), result=result)
        profile_id = await run_in_threadpool(_save, service, data, key, profile)
    except LlmInputError as error:
        if error.problem.startswith("key_"):
            key = ""
        return _form_page(
            request,
            form,
            profile,
            problem=_explain(request, form, error),
            kept=keep("") if key else "",
            key_kept=bool(key),
        )
    if kept is not None:
        memory.drop(form["kept"])
        if kept.result is not None:  # it counts only if it was made with what is saved now
            used, result = kept.result
            await run_in_threadpool(service.record_check, profile_id, result, used)
    return see_other(f"/llm?done={'added' if profile is None else 'changed'}#llm-{profile_id}")


@router.get("/llm/new")
def new_profile(request: Request, _admin: AdminUser) -> Response:
    # The usual case needs nothing but the key.
    return _form_page(request, _filled(language_of(request), ProfileData("OpenAI")), None)


@router.post("/llm")
async def add_profile(request: Request, admin: AdminUser, form: SentForm) -> Response:
    return await _submit(request, admin, form, None)


@router.get("/llm/{profile_id}/edit")
def edit_profile(request: Request, _admin: AdminUser, profile_id: RowId) -> Response:
    profile = profiles_of(request).view(profile_id)
    return _form_page(request, _filled(language_of(request), profile), profile)


@router.post("/llm/{profile_id}")
async def change_profile(
    request: Request, admin: AdminUser, profile_id: RowId, form: SentForm
) -> Response:
    profile = await run_in_threadpool(profiles_of(request).view, profile_id)
    return await _submit(request, admin, form, profile)


# The buttons of a card


@router.post("/llm/{profile_id}/check")
async def check_profile(request: Request, _admin: AdminUser, profile_id: RowId) -> Response:
    service = profiles_of(request)
    try:
        used = await run_in_threadpool(service.get, profile_id)
    except LlmInputError:
        pass  # there is no key, which the page says
    except SecretUnreadableError:
        result = CheckResult(problem="key_unreadable")
        await run_in_threadpool(service.record_check, profile_id, result, None)
    else:
        await run_in_threadpool(service.record_check, profile_id, await _check(used), used)
    return see_other(f"/llm?checked={profile_id}")


@router.post("/llm/{profile_id}/enabled")
def enable_profile(
    request: Request, _admin: AdminUser, profile_id: RowId, form: SentForm
) -> Response:
    enabled = _ENABLED.get(form["enabled"])
    if enabled is None:
        return _page(request, incomplete(request))
    profiles_of(request).set_enabled(profile_id, enabled)
    return see_other(f"/llm#llm-{profile_id}")


@router.post("/llm/{profile_id}/metadata")
def use_for_metadata(request: Request, _admin: AdminUser, profile_id: RowId) -> Response:
    profiles_of(request).use_for(profile_id, "metadata")
    return see_other(f"/llm?done=chosen#llm-{profile_id}")


@router.post("/llm/{profile_id}/chat")
def use_for_chat(
    request: Request, _admin: AdminUser, profile_id: RowId, form: SentForm
) -> Response:
    is_on = form["on"] != "no"
    profiles_of(request).use_for(profile_id, "chat", is_on)
    return see_other(f"/llm?done={'chosen_chat' if is_on else 'no_chat'}#llm-{profile_id}")


@router.post("/llm/{profile_id}/remove")
def remove_profile(
    request: Request, _admin: AdminUser, profile_id: RowId, form: SentForm
) -> Response:
    language = language_of(request)
    if form["sure"] != "yes":
        name = profiles_of(request).view(profile_id).name
        return render(
            request,
            "confirm.html",
            question=translate(language, "llm.remove_title", name=name),
            consequence=translate(language, "llm.remove_text"),
            yes=translate(language, "llm.remove_yes"),
            action=f"/llm/{profile_id}/remove",
            return_to="/llm",
        )
    try:
        profiles_of(request).remove(profile_id)
    except ProfileInUseError as error:
        return _page(request, Problem(409, translate(language, f"llm_in_use.{error.by}")))
    return see_other("/llm?done=removed")

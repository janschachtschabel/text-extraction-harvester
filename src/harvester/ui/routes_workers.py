"""The workers, for admins only: how they do, and the form to connect one."""

import asyncio
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Final, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.store import QueueStore, WorkerStats
from harvester.secrets import SecretUnreadableError
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete, missing, whole_number
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.kept_keys import KeptKey, KeptKeys
from harvester.ui.session import AdminUser, for_live_part, language_of, see_other
from harvester.ui.templating import render
from harvester.workers.client import WorkerFeatures
from harvester.workers.errors import (
    InputProblem,
    WorkerInputError,
    WorkerNotFoundError,
    WorkerProblem,
)
from harvester.workers.service import (
    DEFAULT_MAX_PAGES,
    MAX_MAX_PAGES,
    CheckResult,
    WorkerService,
    WorkerView,
    normalize_base_url,
)

router = APIRouter()

# What a reader sees: the stored states, and two that follow from other facts.
type ShownState = Literal["ready", "busy", "checking", "limited", "faulty", "unreachable", "off"]

STATE_ORDER: Final[tuple[ShownState, ...]] = (
    *("ready", "busy", "checking", "limited", "faulty", "unreachable", "off"),
)
_CHECK_SECONDS: Final = 15  # somebody waits in front of the form
_ENABLED: Final = {"true": True, "false": False}
_DONE: Final = frozenset({"added", "changed", "removed"})  # texts `workers.done.<key>`
_GOOD: Final = "good"  # the result of a check without a problem
# In the order in which they are shown; `jobs` is no choice but a condition.
# Of what the harvester uses: it never orders a transcript.
_FEATURES: Final = ("browser", "ocr", "search", "unblock")
_FIELDS: Final[dict[InputProblem, str]] = {
    "name_invalid": "name",
    "name_taken": "name",
    "url_scheme": "base_url",
    "url_host": "base_url",
    "url_credentials": "base_url",
    "url_query": "base_url",
    "url_invalid": "base_url",
    "url_taken": "base_url",
    "key_missing": "key",
    "key_invalid": "key",
    "max_pages_range": "max_pages",
    "group_invalid": "ip_group",
}


def workers_of(request: Request) -> WorkerService:
    service: WorkerService = request.app.state.workers
    return service


def queue_of(request: Request) -> QueueStore:
    store: QueueStore = request.app.state.queue
    return store


def kept_keys_of(request: Request) -> KeptKeys[CheckResult]:
    memory: KeptKeys[CheckResult] = request.app.state.kept_keys
    return memory


def wake_dispatcher(request: Request) -> None:
    """After every change of a run or a worker."""
    dispatcher: Dispatcher = request.app.state.dispatcher
    dispatcher.wake()


# What is shown


@dataclass(frozen=True)
class Abilities:
    """What a worker can do with its key, in the terms of the page."""

    features: Sequence[str]  # texts `feature.<key>`
    full_extraction: Literal["yes", "key", "off"]  # "key": not with this one; "off": not there
    may_ignore_robots: bool


def _abilities(role: str | None, features: WorkerFeatures) -> Abilities:
    return Abilities(
        [name for name in _FEATURES if getattr(features, name)],
        "key" if role != "admin" else "yes" if features.unblock else "off",
        # As `WorkerView.enforces_robots`, which a worker that is not saved yet does not have.
        not (features.compliance_choice or features.compliance_default == "enforce"),
    )


@dataclass(frozen=True)
class WorkerCard:
    worker: WorkerView
    stats: WorkerStats
    state: ShownState
    problem: WorkerProblem | None  # that explains the state
    abilities: Abilities | None  # None: not known yet
    partners: Sequence[str]  # the names of the others in its group


def _shown_state(worker: WorkerView, stats: WorkerStats) -> ShownState:
    if worker.state == "ready" and stats.in_work >= worker.max_pages:
        return "busy"
    if (
        worker.state == "unreachable"
        and worker.version is None  # nothing is known of this address and key
        and (worker.last_error_at is None or worker.last_error_at < worker.state_since)
    ):
        return "checking"
    return worker.state


def worker_cards(request: Request) -> list[WorkerCard]:
    workers = workers_of(request).list_workers()
    figures = queue_of(request).worker_stats()
    cards = []
    for worker in workers:
        stats = figures.get(worker.id, WorkerStats())  # none: added between the two calls
        state = _shown_state(worker, stats)
        cards.append(
            WorkerCard(
                worker,
                stats,
                state,
                worker.last_error if state in ("limited", "faulty", "unreachable") else None,
                None if worker.version is None else _abilities(worker.role, worker.features),
                [one.name for one in workers if one.group == worker.group and one != worker],
            )
        )
    cards.sort(key=lambda one: one.problem is None)  # those that need help first
    return cards


def worker_summary(request: Request) -> list[tuple[ShownState, int]]:
    """How many workers are in each state that occurs."""
    counts = Counter(card.state for card in worker_cards(request))
    return [(state, counts[state]) for state in STATE_ORDER if counts[state]]


def _failure(result: CheckResult) -> WorkerProblem | None:
    """What stands in the way of using the worker."""
    if result.info is not None and not result.info.features.jobs:
        return "jobs_off"
    return result.error


@dataclass(frozen=True)
class CheckNews:
    """What "Check now" has just shown."""

    name: str
    problem: str | None  # texts `worker_problem.<key>`


def _check_news(request: Request, cards: Sequence[WorkerCard]) -> CheckNews | None:
    """From the address, so whatever makes no sense there is ignored."""
    checked = whole_number(request.query_params.get("checked", ""))
    result = request.query_params.get("result")
    for card in cards:
        if card.worker.id == checked:
            if result == _GOOD:
                return CheckNews(card.worker.name, None)
            if f"worker_problem.{result}.what" in CATALOGUES[language_of(request)]:
                return CheckNews(card.worker.name, result)
    return None


@router.get("/workers")
def workers(request: Request, _admin: AdminUser) -> Response:
    done = request.query_params.get("done")
    cards = worker_cards(request)
    return render(
        request,
        "workers.html",
        cards=cards,
        done=done if done in _DONE else None,
        news=_check_news(request, cards),
    )


@router.get("/workers/live")
def workers_live(request: Request, _admin: AdminUser) -> Response:
    if not for_live_part(request):
        return see_other("/workers")
    return render(request, "_worker_cards.html", cards=worker_cards(request))


# The form


def _find(request: Request, worker_id: int) -> WorkerView:
    for worker in workers_of(request).list_workers():
        if worker.id == worker_id:
            return worker
    raise WorkerNotFoundError


def is_own_machine(base_url: str) -> bool:
    """Whether the address names the machine that asks, which in a container is the harvester."""
    host = urlsplit(base_url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


def _with_scheme(address: str) -> str:
    """An address as people write it, without ``https://``. Never ``http://``, since the key goes
    there."""
    address = address.strip()
    return f"https://{address}" if address and "://" not in address else address


def _form_page(
    request: Request,
    form: Form,
    worker: WorkerView | None,
    *,
    problem: Problem | None = None,
    kept: str = "",
    key_kept: bool = False,
    result: CheckResult | None = None,
    https_added: bool = False,
) -> Response:
    info = None if result is None else result.info
    failure = None if result is None else _failure(result)
    return render(
        request,
        "worker_form.html",
        form=form,
        worker=worker,
        problem=problem,
        kept=kept,
        key_kept=key_kept,
        checked=result is not None,
        failure=failure,
        info=info,
        abilities=None if info is None else _abilities(info.role, info.features),
        own_machine=failure == "unreachable" and is_own_machine(form["base_url"]),
        https_added=https_added and failure in ("unreachable", "invalid_answer"),
        most_pages=MAX_MAX_PAGES,
    )


def _explain(request: Request, form: Form, error: WorkerInputError) -> Problem:
    if error.problem == "name_invalid" and (problem := missing(request, form, "name")):
        return problem
    text = translate(language_of(request), f"worker_input.{error.problem}", max=MAX_MAX_PAGES)
    status = 409 if error.problem in ("name_taken", "url_taken") else 422
    return Problem(status, text, _FIELDS[error.problem])


async def _check(service: WorkerService, base_url: str, key: str) -> CheckResult:
    try:
        async with asyncio.timeout(_CHECK_SECONDS):
            return await service.check(base_url, key)
    except TimeoutError:
        return CheckResult(error="unreachable")


async def _check_stored(service: WorkerService, worker_id: int, base_url: str) -> CheckResult:
    """A check with the key that the worker has already, which goes to no other address."""
    try:
        key = await run_in_threadpool(service.stored_key, worker_id, base_url)
    except SecretUnreadableError:
        return CheckResult(error="key_unreadable")
    return await _check(service, base_url, key)


def _save(service: WorkerService, form: Form, key: str, worker: WorkerView | None) -> int:
    # 0 is outside of the range, so the service refuses it in its turn, after the name.
    max_pages = whole_number(form["max_pages"].strip()) or 0
    values = (form["name"], form["base_url"], key, max_pages, form["ip_group"])
    if worker is None:
        return service.add(*values).id
    service.update(worker.id, *values)
    return worker.id


async def _submit(
    request: Request, admin: UserView, form: Form, worker: WorkerView | None
) -> Response:
    """Check the connection, or save. A check that fails does not stand in the way of saving."""
    if form["action"] not in ("check", "save"):
        return _form_page(request, form, worker, problem=incomplete(request))
    service = workers_of(request)
    memory = kept_keys_of(request)
    kept: KeptKey[CheckResult] | None = memory.find(admin.id, form["kept"])
    typed = form["key"].strip()
    key = typed or (kept.key if kept is not None else "")
    result: CheckResult | None = None

    def keep(base_url: str) -> str:
        """The new token replaces the one that came with the form."""
        if kept is not None:
            memory.drop(form["kept"])
        return memory.keep(admin.id, base_url, key, result)

    try:
        typed_url = form["base_url"].strip()
        form = Form(form, base_url=_with_scheme(typed_url))
        base_url = normalize_base_url(form["base_url"])
        if form["action"] == "check":
            if key or worker is None:
                result = await _check(service, base_url, key)
            else:
                result = await _check_stored(service, worker.id, base_url)
            token = keep(base_url)
            return _form_page(
                request,
                Form(form, base_url=base_url),
                worker,
                kept=token,
                key_kept=bool(key),
                result=result,
                https_added=form["base_url"] != typed_url,
            )
        worker_id = await run_in_threadpool(_save, service, form, key, worker)
    except WorkerInputError as error:
        if error.problem.startswith("key_"):
            key = ""
        return _form_page(
            request,
            form,
            worker,
            problem=_explain(request, form, error),
            kept=keep("") if key else "",
            key_kept=bool(key),
        )
    if kept is not None:
        memory.drop(form["kept"])
        if kept.result is not None and not typed and kept.base_url == base_url:
            await run_in_threadpool(service.record_check, worker_id, kept.result)
    wake_dispatcher(request)  # which checks a worker that nothing is known of
    return see_other(f"/workers?done={'added' if worker is None else 'changed'}#worker-{worker_id}")


@router.get("/workers/new")
def new_worker(request: Request, _admin: AdminUser) -> Response:
    return _form_page(request, Form(max_pages=str(DEFAULT_MAX_PAGES)), None)


@router.post("/workers")
async def add_worker(request: Request, admin: AdminUser, form: SentForm) -> Response:
    return await _submit(request, admin, form, None)


@router.get("/workers/{worker_id}/edit")
def edit_worker(request: Request, _admin: AdminUser, worker_id: RowId) -> Response:
    worker = _find(request, worker_id)
    form = Form(
        name=worker.name,
        base_url=worker.base_url,
        max_pages=str(worker.max_pages),
        ip_group=worker.ip_group or "",
    )
    return _form_page(request, form, worker)


@router.post("/workers/{worker_id}")
async def change_worker(
    request: Request, admin: AdminUser, worker_id: RowId, form: SentForm
) -> Response:
    worker = await run_in_threadpool(_find, request, worker_id)
    return await _submit(request, admin, form, worker)


# The buttons of a card


@router.post("/workers/{worker_id}/check")
async def check_worker(request: Request, _admin: AdminUser, worker_id: RowId) -> Response:
    service = workers_of(request)
    try:
        used = await run_in_threadpool(service.client_data, worker_id)
    except SecretUnreadableError:
        result = CheckResult(error="key_unreadable")
        await run_in_threadpool(service.record_check, worker_id, result)
    else:
        result = await _check(service, used.base_url, used.key)
        await run_in_threadpool(service.record_check, worker_id, result, used)
    wake_dispatcher(request)
    # Not to the card: the result stands above all of them.
    return see_other(f"/workers?checked={worker_id}&result={_failure(result) or _GOOD}")


@router.post("/workers/{worker_id}/enabled")
def enable_worker(
    request: Request, _admin: AdminUser, worker_id: RowId, form: SentForm
) -> Response:
    enabled = _ENABLED.get(form["enabled"])
    if enabled is None:
        problem = incomplete(request)
        cards = worker_cards(request)
        return render(request, "workers.html", problem=problem, cards=cards, done=None, news=None)
    workers_of(request).set_enabled(worker_id, enabled)
    wake_dispatcher(request)
    return see_other(f"/workers#worker-{worker_id}")


@router.post("/workers/{worker_id}/remove")
def remove_worker(
    request: Request, _admin: AdminUser, worker_id: RowId, form: SentForm
) -> Response:
    if form["sure"] != "yes":
        language = language_of(request)
        name = _find(request, worker_id).name
        return render(
            request,
            "confirm.html",
            question=translate(language, "workers.remove_title", name=name),
            consequence=translate(language, "workers.remove_text"),
            yes=translate(language, "workers.remove_yes"),
            action=f"/workers/{worker_id}/remove",
            return_to="/workers",
        )
    workers_of(request).remove(worker_id)
    wake_dispatcher(request)
    return see_other("/workers?done=removed")

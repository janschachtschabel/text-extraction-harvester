"""The registry of the workers: what admins enter, and what the checks find out.

All methods but ``check`` use the database and block, so async code calls them in a thread.
"""

import asyncio
import re
import socket
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from ipaddress import ip_address
from typing import Final, Literal, cast
from urllib.parse import urlsplit

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.secrets import SecretBox
from harvester.sources.models import Source
from harvester.workers.client import WorkerClient, WorkerFeatures, WorkerInfo, WorkerLimits
from harvester.workers.errors import (
    InputProblem,
    WorkerError,
    WorkerInputError,
    WorkerNotFoundError,
    WorkerProblem,
)
from harvester.workers.models import Worker

# ready: takes pages; limited: asked for a pause (429); faulty: it answers, but not usefully;
# unreachable: no answer, or not checked yet; off: switched off. That a ready worker is busy is not
# stored: a view compares its pages in work with ``max_pages``.
type WorkerState = Literal["ready", "limited", "faulty", "unreachable", "off"]

DEFAULT_MAX_PAGES: Final = 20
MAX_MAX_PAGES: Final = 80  # four batches of 20 pages, the most a worker gets at once
_MAX_NAME: Final = 64
_MAX_URL: Final = 500
_MAX_KEY: Final = 1024
_RESOLVE_SECONDS: Final = 5
# Parts of the service that people copy from their browser.
_KNOWN_ENDS: Final = ("/v1", "/ui", "/docs")
_HOST: Final = re.compile(r"[a-z0-9_]([a-z0-9._-]*[a-z0-9_])?")

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class WorkerView:
    """What the rest of the application sees of a worker. The key is not part of it."""

    id: int
    name: str
    base_url: str
    enabled: bool
    max_pages: int
    ip_group: str | None  # as given by an admin
    address: str | None
    state: WorkerState
    state_since: datetime
    version: str | None
    role: Literal["user", "admin"] | None
    features: WorkerFeatures
    limits: WorkerLimits
    last_error: WorkerProblem | None  # stays after the worker has recovered
    last_error_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime

    @property
    def group(self) -> str:
        """Workers of one group count as one address for the websites."""
        return self.ip_group or self.address or f"worker-{self.id}"

    @property
    def can_unblock(self) -> bool:
        """Whether the worker can do contract mode."""
        return self.role == "admin" and self.features.unblock

    @property
    def enforces_robots(self) -> bool:
        """Whether robots.txt is respected outside contract mode: it is the worker's default, or
        the harvester may ask for it."""
        return self.features.compliance_choice or self.features.compliance_default == "enforce"


@dataclass(frozen=True)
class ClientData:
    """What a ``WorkerClient`` needs."""

    base_url: str
    key: str = field(repr=False)
    sealed: str = field(repr=False)  # the key as stored, which tells one entry from the next


@dataclass(frozen=True)
class CheckResult:
    """What a call to a worker showed: ``error`` after a failed one; ``info`` when it was a check.
    Both: the worker answers the check, but its jobs cannot be used.
    The wait of a limited worker (``retry_after``) is not stored; the dispatcher keeps it."""

    info: WorkerInfo | None = None
    error: WorkerProblem | None = None
    retry_after: float | None = None
    status: int | None = None  # the HTTP status of a refusal
    address: str | None = None  # None: not resolved


def normalize_base_url(raw: str, known_ends: Sequence[str] = _KNOWN_ENDS) -> str:
    """The address of a service in the form in which it is stored and compared. One of
    ``known_ends`` is cut off."""
    raw = raw.strip()
    if len(raw) > _MAX_URL or not raw.isprintable() or " " in raw:
        raise WorkerInputError("url_invalid")
    scheme, separator, rest = raw.partition("://")
    if not separator or scheme.lower() not in ("http", "https"):
        raise WorkerInputError("url_scheme")
    raw = f"{scheme.lower()}://{rest}"
    # `from None`: the errors repeat parts of the address, which may hold a password.
    try:
        parts = urlsplit(raw)
        _ = parts.port  # raises for a port that is none
    except ValueError:
        raise WorkerInputError("url_invalid") from None
    if parts.username is not None or parts.password is not None:
        raise WorkerInputError("url_credentials")
    if parts.query or parts.fragment:
        raise WorkerInputError("url_query")
    if not parts.hostname:
        raise WorkerInputError("url_host")
    try:
        url = httpx.URL(raw)  # lower case, punycode, no default port, no dots in the path
    except httpx.InvalidURL:
        raise WorkerInputError("url_invalid") from None
    host = url.raw_host.decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    elif not _HOST.fullmatch(host):
        raise WorkerInputError("url_invalid")
    port = "" if url.port is None else f":{url.port}"
    path = url.raw_path.decode("ascii").partition("?")[0].rstrip("/")
    for end in known_ends:
        if path.endswith(end):
            path = path.removesuffix(end).rstrip("/")
            break
    return f"{url.scheme}://{host}{port}{path}"


def _clean_label(raw: str, problem: InputProblem) -> str:
    """A short text on one line; may be empty."""
    label = unicodedata.normalize("NFC", raw.strip())
    if len(label) > _MAX_NAME or not label.isprintable():
        raise WorkerInputError(problem)
    return label


def _clean_name(raw: str) -> str:
    name = _clean_label(raw, "name_invalid")
    if not name:
        raise WorkerInputError("name_invalid")
    return name


def _clean_key(raw: str) -> str:
    key = raw.strip()
    if not key:
        raise WorkerInputError("key_missing")
    if not re.fullmatch(rf"[!-~]{{1,{_MAX_KEY}}}", key):  # what fits into a header
        raise WorkerInputError("key_invalid")
    return key


def _check_max_pages(max_pages: int) -> None:
    if not 1 <= max_pages <= MAX_MAX_PAGES:
        raise WorkerInputError("max_pages_range")


def _view(worker: Worker) -> WorkerView:
    return WorkerView(
        id=worker.id,
        name=worker.name,
        base_url=worker.base_url,
        enabled=worker.enabled,
        max_pages=worker.max_pages,
        ip_group=worker.ip_group,
        address=worker.address,
        state=cast(WorkerState, worker.state),
        state_since=worker.state_since,
        version=worker.version,
        role=cast(Literal["user", "admin"] | None, worker.role),
        features=WorkerFeatures.model_validate(worker.features),
        limits=WorkerLimits.model_validate(worker.limits),
        last_error=cast(WorkerProblem | None, worker.last_error),
        last_error_at=worker.last_error_at,
        last_seen_at=worker.last_seen_at,
        created_at=worker.created_at,
    )


def _worker(session: Session, worker_id: int) -> Worker:
    worker = session.get(Worker, worker_id)
    if worker is None:
        raise WorkerNotFoundError
    return worker


def _require_free(session: Session, name_key: str, base_url: str, own_id: int | None) -> None:
    """Raise when another worker than ``own_id`` has the name or the address."""
    others = select(Worker.id).where(Worker.id != (own_id or 0)).limit(1)
    if session.scalar(others.where(Worker.name_key == name_key)) is not None:
        raise WorkerInputError("name_taken")
    if session.scalar(others.where(Worker.base_url == base_url)) is not None:
        raise WorkerInputError("url_taken")


def _require_same_address(worker: Worker, base_url: str) -> None:
    """The stored key may only go to the stored address."""
    if base_url != worker.base_url:
        raise WorkerInputError("key_missing")


def stores_keys(database: Database) -> bool:
    """Whether the database holds keys that only the present secret key can read."""
    with database.read() as session:
        kept = select(Worker.id).where(Worker.key_sealed != "").limit(1)
        return session.scalar(kept) is not None


def forget_keys(database: Database, now: datetime) -> int:
    """Clear the keys of all workers and return their number. The workers stay, each without a
    usable key until an admin enters it again."""
    with database.write() as session:
        workers = session.scalars(select(Worker)).all()
        for worker in workers:
            worker.key_sealed = ""
            worker.last_error, worker.last_error_at = "key_unreadable", now
            if worker.enabled:
                worker.state, worker.state_since = "faulty", now
    return len(workers)


class WorkerService:
    """All rules about workers. Safe to use from several threads."""

    def __init__(self, database: Database, secrets: SecretBox, now: Callable[[], datetime]) -> None:
        self._database = database
        self._secrets = secrets
        self._now = now

    def list_workers(self) -> list[WorkerView]:
        """All workers, by name."""
        with self._database.read() as session:
            query = select(Worker).order_by(Worker.name_key)
            return [_view(worker) for worker in session.scalars(query)]

    def add(
        self,
        name: str,
        base_url: str,
        key: str,
        max_pages: int = DEFAULT_MAX_PAGES,
        ip_group: str | None = None,
    ) -> WorkerView:
        """Register a worker. It is ``unreachable`` until ``record_check`` has a good result."""
        name = _clean_name(name)
        base_url = normalize_base_url(base_url)
        sealed = self._secrets.seal(_clean_key(key))
        _check_max_pages(max_pages)
        group = _clean_label(ip_group or "", "group_invalid") or None
        with self._database.write() as session:
            _require_free(session, name.casefold(), base_url, None)
            worker = Worker(
                name=name,
                name_key=name.casefold(),
                base_url=base_url,
                key_sealed=sealed,
                enabled=True,
                max_pages=max_pages,
                ip_group=group,
                state="unreachable",
                state_since=self._now(),
                features={},
                limits={},
                created_at=self._now(),
            )
            session.add(worker)
        _log.info("worker_added", worker_id=worker.id)
        return _view(worker)

    def update(
        self,
        worker_id: int,
        name: str,
        base_url: str,
        key: str,
        max_pages: int,
        ip_group: str | None,
    ) -> None:
        """Change a worker; an empty ``key`` keeps the old one, but only with the old address:
        nobody may send a stored key to another server. With a new address or key nothing is
        known of the worker any more, and it waits for a check like a new one."""
        name = _clean_name(name)
        base_url = normalize_base_url(base_url)
        sealed = self._secrets.seal(_clean_key(key)) if key.strip() else None
        _check_max_pages(max_pages)
        group = _clean_label(ip_group or "", "group_invalid") or None
        with self._database.write() as session:
            worker = _worker(session, worker_id)
            if sealed is None:
                _require_same_address(worker, base_url)
            _require_free(session, name.casefold(), base_url, worker_id)
            if sealed is not None or base_url != worker.base_url:
                worker.version = worker.role = worker.address = None
                worker.features, worker.limits = {}, {}
                if worker.enabled:
                    self._set_state(worker, "unreachable")
            worker.name, worker.name_key = name, name.casefold()
            worker.base_url = base_url
            worker.key_sealed = sealed or worker.key_sealed
            worker.max_pages = max_pages
            worker.ip_group = group
        _log.info("worker_changed", worker_id=worker_id)

    def remove(self, worker_id: int) -> None:
        """It leaves the choices of the sources, too. One that has chosen nobody else then has an
        empty choice, and waits: that all may work for it is for a user to say."""
        with self._database.write() as session:
            session.delete(_worker(session, worker_id))
            for source in session.scalars(select(Source).where(Source.worker_ids.is_not(None))):
                if worker_id in (chosen := source.worker_ids or []):
                    source.worker_ids = [one for one in chosen if one != worker_id]
        _log.info("worker_removed", worker_id=worker_id)

    def set_enabled(self, worker_id: int, enabled: bool) -> None:
        """Switch a worker on or off. Switched on it waits for a check like a new one."""
        with self._database.write() as session:
            worker = _worker(session, worker_id)
            if worker.enabled == enabled:
                return
            worker.enabled = enabled
            self._set_state(worker, "unreachable" if enabled else "off")
        _log.info("worker_enabled_set", worker_id=worker_id, enabled=enabled)

    def client_data(self, worker_id: int) -> ClientData:
        """The address and the key of a worker, only for a ``WorkerClient``. Raises
        ``SecretUnreadableError`` when the key was stored with another secret key."""
        with self._database.read() as session:
            worker = _worker(session, worker_id)
        sealed = worker.key_sealed
        return ClientData(worker.base_url, self._secrets.reveal(sealed), sealed)

    def stored_key(self, worker_id: int, base_url: str) -> str:
        """The key of a worker to check it at ``base_url``, as an admin has typed it. For any
        other address than the stored one that key is missing (``WorkerInputError``)."""
        base_url = normalize_base_url(base_url)
        with self._database.read() as session:
            worker = _worker(session, worker_id)
        _require_same_address(worker, base_url)
        return self._secrets.reveal(worker.key_sealed)

    async def check(self, base_url: str, key: str) -> CheckResult:
        """Ask a worker who it is and resolve its address; uses no database. An address or a key
        that cannot be right raises ``WorkerInputError``."""
        base_url, key = normalize_base_url(base_url), _clean_key(key)
        address, answer = await asyncio.gather(_resolve(base_url), _ask(base_url, key))
        if isinstance(answer, WorkerError):
            return CheckResult(
                error=answer.kind,
                retry_after=answer.retry_after,
                status=answer.status,
                address=address,
            )
        return CheckResult(info=answer, address=address)

    def record_check(
        self, worker_id: int, result: CheckResult, used: ClientData | None = None
    ) -> WorkerState | None:
        """Store what a check or another call showed, and return the state that follows from it.
        A worker that is off stays off. ``used``: what the call was made with; when the address or
        the key has been changed since, the result says nothing about the worker: it is dropped,
        and the answer is None.
        """
        with self._database.write() as session:
            worker = _worker(session, worker_id)
            if used is not None and (used.base_url, used.sealed) != (
                worker.base_url,
                worker.key_sealed,
            ):
                return None
            worker.address = result.address or worker.address
            problem = result.error
            if result.info is not None:
                info = result.info
                worker.version, worker.role = info.version, info.role
                worker.features = info.features.model_dump()
                worker.limits = info.limits.model_dump()
                if not info.features.jobs:
                    problem = "jobs_off"
            if result.error is None or result.info is not None:
                worker.last_seen_at = self._now()
            if problem is not None:
                worker.last_error, worker.last_error_at = problem, self._now()
            if worker.enabled:
                self._set_state(worker, _state_after(problem))
            return cast(WorkerState, worker.state)

    def _set_state(self, worker: Worker, state: WorkerState) -> None:
        if worker.state == state:
            return
        _log.info("worker_state", worker_id=worker.id, state=state, before=worker.state)
        worker.state, worker.state_since = state, self._now()


def _state_after(problem: WorkerProblem | None) -> WorkerState:
    match problem:
        case None:
            return "ready"
        case "limited" | "unreachable":
            return problem
        case _:
            return "faulty"


async def _ask(base_url: str, key: str) -> WorkerInfo | WorkerError:
    async with WorkerClient(base_url, key) as client:
        try:
            return await client.info()
        except WorkerError as error:
            return error


async def _resolve(base_url: str) -> str | None:
    """The IP address of the host. Of several it is always the same one, IPv4 first, so workers
    with the same addresses get into the same group."""
    url = httpx.URL(base_url)
    try:
        async with asyncio.timeout(_RESOLVE_SECONDS):
            found = await asyncio.get_running_loop().getaddrinfo(
                url.raw_host.decode("ascii"), None, type=socket.SOCK_STREAM
            )
    except (OSError, UnicodeError):  # TimeoutError is an OSError
        return None
    addresses = {ip_address(str(entry[4][0]).partition("%")[0]) for entry in found}
    first = min(addresses, key=lambda one: (one.version, int(one)), default=None)
    return None if first is None else str(first)

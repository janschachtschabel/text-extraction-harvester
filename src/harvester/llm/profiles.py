"""The profiles of the language models: what admins enter, and what the checks find out.

All methods of the service use the database and block, so async code calls them in a thread.
"""

import asyncio
import json
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal, cast
from urllib.parse import urlsplit

import structlog
from sqlalchemy import func, literal, select, update
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.llm.client import Effort, LimitName, LlmClient, Mode, Profile, ToolUse
from harvester.llm.errors import (
    ChatProblem,
    CheckProblem,
    InputProblem,
    LlmError,
    LlmInputError,
    ProfileInUseError,
    ProfileNotFoundError,
    Setting,
)
from harvester.llm.models import LlmJob, LlmProfile, LlmUsage
from harvester.secrets import SecretBox, SecretUnreadableError
from harvester.sources.models import Source
from harvester.workers.errors import WorkerInputError
from harvester.workers.service import normalize_base_url

# ready: the last check went well; faulty: it did not; unchecked: there was none since the last
# change; no_key: no calls are possible; off: switched off.
type ProfileState = Literal["ready", "faulty", "unchecked", "no_key", "off"]
type Use = Literal["metadata", "chat"]

EFFORTS: Final[tuple[Effort, ...]] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MAX_CALLS: Final = 64
MAX_REQUESTS: Final = 100_000
MIN_TEXT_TOKENS: Final = 500
MAX_TEXT_TOKENS: Final = 200_000
MAX_PRICE: Final = 10_000
_MAX_NAME: Final = 64
_MAX_KEY: Final = 1024
# Parts of an address that people copy from the documentation of an endpoint.
_KNOWN_ENDS: Final = ("/chat/completions", "/models")
_MODES: Final[tuple[Mode, ...]] = ("schema", "json", "plain")
_LIMITS: Final[tuple[LimitName, ...]] = ("max_completion_tokens", "max_tokens")

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ProfileData:
    """What an admin enters, but for the key. The defaults are those of a new profile."""

    name: str
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-6-luna"
    reasoning_effort: Effort | None = "none"
    calls_at_once: int = 8
    requests_per_minute: int | None = None
    price_input: Decimal | None = Decimal("0.10")  # the list price of the model above
    price_cached: Decimal | None = Decimal("0.01")
    price_output: Decimal | None = Decimal("0.50")
    text_tokens: int = 8000


@dataclass(frozen=True)
class CheckResult:
    """What a check found out. With a ``problem`` the rest is from the last good one."""

    problem: CheckProblem | None = None
    mode: Mode | None = None
    seconds: float | None = None  # until the answer
    sends_effort: bool = True  # False: the endpoint does not take the effort of the profile
    limit_name: LimitName = "max_completion_tokens"
    tools: ToolUse | None = None  # None: not known, as in checks from before this was asked


@dataclass(frozen=True)
class ProfileView(ProfileData):
    """What the pages see of a profile. The key is not part of it."""

    id: int = 0
    has_key: bool = False
    enabled: bool = True
    for_metadata: bool = False
    for_chat: bool = False
    check: CheckResult | None = None
    checked_at: datetime | None = None

    @property
    def state(self) -> ProfileState:
        if not self.enabled:
            return "off"
        if not self.has_key:
            return "no_key"
        if self.check is None:
            return "unchecked"
        return "ready" if self.check.problem is None else "faulty"

    @property
    def host(self) -> str:
        """Where the texts of the pages go."""
        return host_of(self.base_url)


@dataclass(frozen=True)
class Spent:
    """What the jobs of a profile, the chats and the selections have used."""

    records: int  # only the jobs have some
    tokens_input: int
    tokens_output: int
    cost: Decimal
    unpriced: bool  # a part of it had no prices, so ``cost`` is only the rest

    def __add__(self, other: "Spent") -> "Spent":
        return Spent(
            self.records + other.records,
            self.tokens_input + other.tokens_input,
            self.tokens_output + other.tokens_output,
            self.cost + other.cost,
            self.unpriced or other.unpriced,
        )


def host_of(base_url: str) -> str:
    return urlsplit(base_url).hostname or base_url


def _clean_url(raw: str) -> str:
    try:
        return normalize_base_url(raw, _KNOWN_ENDS)
    except WorkerInputError as error:
        raise LlmInputError(cast(InputProblem, error.problem)) from None


def _clean_key(raw: str) -> str | None:
    key = raw.strip()
    if not key:
        return None
    if not re.fullmatch(rf"[!-~]{{1,{_MAX_KEY}}}", key):  # what fits into a header
        raise LlmInputError("key_invalid")
    return key


def _check_price(price: Decimal | None, problem: InputProblem) -> None:
    if price is not None and not (price.is_finite() and 0 <= price <= MAX_PRICE):
        raise LlmInputError(problem)


def _clean(data: ProfileData) -> ProfileData:
    """The data in the form in which they are stored, or the first problem."""
    name = unicodedata.normalize("NFC", data.name.strip())
    if not 1 <= len(name) <= _MAX_NAME or not name.isprintable():
        raise LlmInputError("name_invalid")
    base_url = _clean_url(data.base_url)
    model = data.model.strip()
    if not re.fullmatch(r"[!-~]{1,200}", model):
        raise LlmInputError("model_invalid")
    _check_price(data.price_input, "price_input_invalid")
    _check_price(data.price_cached, "price_cached_invalid")
    _check_price(data.price_output, "price_output_invalid")
    if data.price_input is None and (data.price_cached, data.price_output) != (None, None):
        raise LlmInputError("price_input_missing")
    if data.price_output is None and data.price_input is not None:
        raise LlmInputError("price_output_missing")
    if not 1 <= data.calls_at_once <= MAX_CALLS:
        raise LlmInputError("calls_range")
    if data.requests_per_minute is not None and not 1 <= data.requests_per_minute <= MAX_REQUESTS:
        raise LlmInputError("requests_range")
    if not MIN_TEXT_TOKENS <= data.text_tokens <= MAX_TEXT_TOKENS:
        raise LlmInputError("tokens_range")
    return replace(data, name=name, base_url=base_url, model=model)


def _found(row: LlmProfile) -> CheckResult | None:
    if row.check_result is None:
        return None
    return CheckResult(mode=cast(Mode | None, row.mode), **row.check_result)


def _data_of(row: LlmProfile) -> dict[str, Any]:
    return {name: getattr(row, name) for name in ProfileData.__dataclass_fields__}


def _view(row: LlmProfile) -> ProfileView:
    return ProfileView(
        **_data_of(row),
        id=row.id,
        has_key=row.api_key is not None,
        enabled=row.enabled,
        for_metadata=row.for_metadata,
        for_chat=row.for_chat,
        check=_found(row),
        checked_at=row.checked_at,
    )


def _profile(session: Session, profile_id: int) -> LlmProfile:
    row = session.get(LlmProfile, profile_id)
    if row is None:
        raise ProfileNotFoundError
    return row


def _require_free(session: Session, name: str, own_id: int) -> None:
    taken = select(LlmProfile.id).where(LlmProfile.name_key == name.casefold())
    if session.scalar(taken.where(LlmProfile.id != own_id)) is not None:
        raise LlmInputError("name_taken")


def _what_was_checked(profile: Profile) -> tuple[object, ...]:
    return profile.base_url, profile.model, profile.reasoning_effort, profile.key


def stores_keys(database: Database) -> bool:
    """Whether the database holds keys that only the present secret key can read."""
    with database.read() as session:
        kept = select(LlmProfile.id).where(LlmProfile.api_key.is_not(None)).limit(1)
        return session.scalar(kept) is not None


def forget_keys(database: Database) -> int:
    """Clear the keys of all profiles and return their number. The profiles stay."""
    with database.write() as session:
        rows = session.scalars(select(LlmProfile).where(LlmProfile.api_key.is_not(None))).all()
        for row in rows:
            row.api_key = None
    return len(rows)


class ProfileService:
    """All rules about profiles. Safe to use from several threads."""

    def __init__(self, database: Database, secrets: SecretBox, now: Callable[[], datetime]) -> None:
        self._database = database
        self._secrets = secrets
        self._now = now

    def view(self, profile_id: int) -> ProfileView:
        with self._database.read() as session:
            return _view(_profile(session, profile_id))

    def get(self, profile_id: int) -> Profile:
        """The profile with its key, only for an `LlmClient`. Without a key an `LlmInputError`;
        a `SecretUnreadableError` when it was stored with another secret key."""
        with self._database.read() as session:
            return self._open(_profile(session, profile_id))

    def for_metadata(self, session: Session, source: Source) -> Profile | None:
        """The profile that ``source`` names, else the one for metadata. None when there is none,
        or it is switched off or has no usable key; another one never takes its place, since that
        would send the texts to an address that nobody has chosen."""
        named = source.llm_profile_id
        wanted = LlmProfile.for_metadata if named is None else LlmProfile.id == named
        row = session.scalar(select(LlmProfile).where(wanted, LlmProfile.enabled))
        try:
            return None if row is None else self._open(row)
        except (LlmInputError, SecretUnreadableError):
            return None

    def for_chat(self, session: Session) -> Profile | None:
        """The profile for the chat and the selection. None as for the metadata; `chat` says
        why."""
        found = self.chat(session)
        return found if isinstance(found, Profile) else None

    def chat(self, session: Session) -> Profile | ChatProblem:
        row = session.scalar(select(LlmProfile).where(LlmProfile.for_chat))
        if row is None:
            return "no_profile"
        if not row.enabled:
            return "profile_off"
        try:
            return self._open(row)
        except LlmInputError:
            return "no_key"
        except SecretUnreadableError:
            return "key_unreadable"

    def _open(self, row: LlmProfile) -> Profile:
        if row.api_key is None:
            raise LlmInputError("key_missing")
        found = _found(row) or CheckResult()
        return Profile(
            **_data_of(row),
            id=row.id,
            key=self._secrets.reveal(row.api_key),
            mode=found.mode,
            sends_effort=found.sends_effort,
            limit_name=found.limit_name,
            tools=found.tools,
        )

    def draft(self, data: ProfileData, key: str, profile_id: int | None = None) -> Profile:
        """What an admin has typed, for a check before it is saved. Without a ``key`` the one of
        ``profile_id`` is used, but only for the stored address."""
        data, new = _clean(data), _clean_key(key)
        if new is None:
            if profile_id is None:
                raise LlmInputError("key_missing")
            stored = self.get(profile_id)
            if stored.base_url != data.base_url:
                raise LlmInputError("key_missing")
            new = stored.key
        return Profile(**asdict(data), id=profile_id or 0, key=new)

    def create(self, data: ProfileData, key: str = "") -> ProfileView:
        """Add a profile. The first one is used for metadata and for the chat. Without a key it
        waits for one."""
        data, new = _clean(data), _clean_key(key)
        with self._database.write() as session:
            _require_free(session, data.name, 0)
            is_first = session.scalar(select(LlmProfile.id).limit(1)) is None
            row = LlmProfile(
                **asdict(data),
                name_key=data.name.casefold(),
                api_key=None if new is None else self._secrets.seal(new),
                enabled=True,
                for_metadata=is_first,
                for_chat=is_first,
                created_at=self._now(),
                updated_at=self._now(),
            )
            session.add(row)
        _log.info("llm_profile_added", profile_id=row.id)
        return _view(row)

    def update(self, profile_id: int, data: ProfileData, key: str = "") -> None:
        """Change a profile; an empty ``key`` keeps the old one, but only with the old address:
        nobody may send a stored key to another server. What a check has found out is forgotten
        when it may no longer be true."""
        data, new = _clean(data), _clean_key(key)
        with self._database.write() as session:
            row = _profile(session, profile_id)
            if new is None and row.api_key is not None and data.base_url != row.base_url:
                raise LlmInputError("key_missing")
            _require_free(session, data.name, profile_id)
            checked = ("base_url", "model", "reasoning_effort")
            if new is not None or any(getattr(row, n) != getattr(data, n) for n in checked):
                row.mode = row.checked_at = row.check_result = None
            for name, value in asdict(data).items():
                setattr(row, name, value)
            row.name_key = data.name.casefold()
            if new is not None:
                row.api_key = self._secrets.seal(new)
            row.updated_at = self._now()
        _log.info("llm_profile_changed", profile_id=profile_id)

    def remove(self, profile_id: int) -> None:
        """Not while a source names it, or a job is not finished that asks it. No other profile
        takes over what it was used for."""
        with self._database.write() as session:
            row = _profile(session, profile_id)
            named = select(Source.id).where(Source.llm_profile_id == profile_id).limit(1)
            if session.scalar(named) is not None:
                raise ProfileInUseError("source")
            jobs = select(LlmJob.id).where(LlmJob.profile_id == profile_id).limit(1)
            if session.scalar(jobs.where(LlmJob.state.in_(("active", "paused")))) is not None:
                raise ProfileInUseError("job")
            session.delete(row)
        _log.info("llm_profile_removed", profile_id=profile_id)

    def set_enabled(self, profile_id: int, enabled: bool) -> None:
        with self._database.write() as session:
            _profile(session, profile_id).enabled = enabled
        _log.info("llm_profile_enabled_set", profile_id=profile_id, enabled=enabled)

    def use_for(self, profile_id: int, use: Use, on: bool = True) -> None:
        """Make it the one profile for the metadata or for the chat, or with ``on`` False not any
        more: then there is none."""
        column = f"for_{use}"
        with self._database.write() as session:
            _profile(session, profile_id)
            # One after the other, since there is never more than one.
            chosen = update(LlmProfile).where(LlmProfile.id == profile_id)
            session.execute((update(LlmProfile) if on else chosen).values({column: False}))
            if on:
                session.execute(chosen.values({column: True}))
        _log.info("llm_profile_chosen", profile_id=profile_id, use=use, on=on)

    def record_check(self, profile_id: int, result: CheckResult, used: Profile | None) -> bool:
        """Store what a check found out. ``used``: what it was made with (None: its key could not
        be read); when that has been changed since, the result is dropped, and the answer is
        False. After a failed check the mode that worked before stays."""
        with self._database.write() as session:
            row = _profile(session, profile_id)
            try:
                known = _what_was_checked(self._open(row))
            except (LlmInputError, SecretUnreadableError):
                known = None
            if known != (None if used is None else _what_was_checked(used)):
                return False
            if result.problem is not None:
                before = _found(row) or CheckResult()
                result = replace(before, problem=result.problem, seconds=None)
            found = asdict(result)
            row.mode = found.pop("mode")
            row.check_result, row.checked_at = found, self._now()
        _log.info("llm_profile_checked", profile_id=profile_id, problem=result.problem)
        return True

    def note_tools(self, used: Profile, tools: ToolUse) -> bool:
        """Store what a call with ``used`` has shown about tools. Not if there was no check of the
        profile as it is now, whose result this is a part of; then the answer is False."""
        with self._database.write() as session:
            row = session.get(LlmProfile, used.id)
            if row is None or row.check_result is None:
                return False
            checked = ("base_url", "model", "reasoning_effort")
            if any(getattr(row, name) != getattr(used, name) for name in checked):
                return False
            row.check_result = row.check_result | {"tools": tools}
        _log.info("llm_profile_tools_noted", profile_id=used.id, tools=tools)
        return True

    def spent_this_month(self) -> dict[int, Spent]:
        """By profile: the jobs that began since the first of the month (UTC), and the calls of
        the chats and the selections since then."""
        begin = self._now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        job, used = LlmJob, LlmJob.tokens_input + LlmJob.tokens_output
        query = (
            select(
                job.profile_id,
                func.sum(job.done),
                func.sum(job.tokens_input),
                func.sum(job.tokens_output),
                func.sum(job.cost),
                func.max(job.cost.is_(None) & (used > 0)),
            )
            .where(job.created_at >= begin)
            .group_by(job.profile_id)
        )
        call = LlmUsage
        others = (
            select(
                call.profile_id,
                literal(0),
                func.sum(call.tokens_input),
                func.sum(call.tokens_output),
                func.sum(call.cost),
                func.max(call.cost.is_(None)),
            )
            .where(call.at >= begin)
            .group_by(call.profile_id)
        )
        spent: dict[int, Spent] = {}
        with self._database.read() as session:
            for profile_id, records, read, written, cost, unpriced in (
                *session.execute(query),
                *session.execute(others),
            ):
                if profile_id is None:
                    continue
                more = Spent(records, read, written, cost or Decimal(0), bool(unpriced))
                known = spent.get(profile_id)
                spent[profile_id] = more if known is None else known + more
        return spent

    # The last method: inside of the class its name hides the type.
    def list(self) -> Sequence[ProfileView]:
        """All profiles, by name."""
        with self._database.read() as session:
            query = select(LlmProfile).order_by(LlmProfile.name_key)
            return [_view(row) for row in session.scalars(query)]


# The check

# It says nothing of JSON, so a server that ignores the schema without a word is found out.
_QUESTION: Final = [
    {"role": "system", "content": "Answer the question."},
    {"role": "user", "content": "Which city is the capital of France?"},
]
_FORM: Final = {
    "type": "object",
    "properties": {"capital": {"type": "string"}, "country": {"type": "string"}},
    "required": ["capital", "country"],
    "additionalProperties": False,
}
_CHECK_TOKENS: Final = 2000  # room for a model that thinks although it should not
_TOOL_QUESTION: Final = [
    {"role": "system", "content": "Use the tool to answer the question."},
    {"role": "user", "content": "How is the weather in Paris now?"},
]
_TOOL: Final = {
    "type": "function",
    "function": {
        "name": "weather",
        "description": "Tells the weather in a city now.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}
_TOOL_SECONDS: Final = 15
_PASSES: Final = frozenset({"rate_limit", "quota", "timeout", "unreachable"})


def _fits(text: str) -> bool:
    """Whether an answer has the form that was asked for."""
    text = text.rpartition("</think>")[2]
    try:
        found = json.loads(text[text.find("{") : text.rfind("}") + 1])
    except (ValueError, RecursionError):
        return False
    return found.keys() == _FORM["properties"].keys() and all(  # type: ignore[attr-defined]
        isinstance(value, str) for value in found.values()
    )


async def check(profile: Profile) -> CheckResult:
    """Ask a tiny question in the best way that the endpoint may know, then in simpler ones, and
    then one that needs a tool. It costs a few tokens and uses no database."""
    result = await _check_form(profile)
    if result.problem is not None:
        return result
    found = replace(
        profile,
        mode=result.mode,
        sends_effort=result.sends_effort,
        limit_name=result.limit_name,
    )
    return replace(result, tools=await _check_tools(found))


async def _check_tools(profile: Profile) -> ToolUse | None:
    """Whether the model calls a tool when it has to. A server that knows none refuses this or
    says nothing about it, so whatever is no such call means that the chat asks in steps. None:
    trouble that passes, which says nothing about tools; the first call of a chat finds out."""
    try:
        async with asyncio.timeout(_TOOL_SECONDS), LlmClient(profile) as client:
            answer = await client.complete(
                _TOOL_QUESTION, None, max_tokens=_CHECK_TOKENS, tools=[_TOOL]
            )
        (call,) = answer.tool_calls
        arguments = json.loads(call.arguments)
    except TimeoutError:
        return None
    except LlmError as error:
        # Without a status it is an answer that nobody can read.
        is_down = error.kind == "server" and error.status is not None
        return None if is_down or error.kind in _PASSES else "steps"
    except (ValueError, RecursionError):  # not one call, or no JSON
        return "steps"
    is_fine = isinstance(arguments, dict) and isinstance(arguments.get("city"), str)
    return "native" if call.name == "weather" and is_fine else "steps"


async def _check_form(profile: Profile) -> CheckResult:
    efforts = (True, False) if profile.reasoning_effort is not None else (False,)
    tries: list[dict[Setting, Any]] = [
        {"mode": mode, "effort": effort, "limit": limit}
        for mode in _MODES
        for effort in efforts
        for limit in _LIMITS
    ]
    problem: CheckProblem = "no_json"
    while tries:
        way = tries.pop(0)
        useless: Setting | None = None  # the setting that every other way must have differently
        tried = replace(
            profile, mode=way["mode"], sends_effort=way["effort"], limit_name=way["limit"]
        )
        try:
            async with LlmClient(tried) as client:
                begin = time.monotonic()
                answer = await client.complete(_QUESTION, _FORM, max_tokens=_CHECK_TOKENS)
                seconds = time.monotonic() - begin
        except LlmError as error:
            problem = error.kind
            if error.too_large:
                break
            if error.kind == "bad_request":
                useless = error.about
            elif error.kind in ("server", "refused", "cut_off"):  # maybe only at this form
                useless = "mode"
            else:
                break
        else:
            if _fits(answer.text):
                return CheckResult(
                    mode=tried.mode,
                    seconds=round(seconds, 3),
                    sends_effort=tried.sends_effort or profile.reasoning_effort is None,
                    limit_name=tried.limit_name,
                )
            problem, useless = "no_json", "mode"
        if useless is not None:
            tries = [other for other in tries if other[useless] != way[useless]]
    return CheckResult(problem=problem)

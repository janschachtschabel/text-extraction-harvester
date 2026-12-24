"""What can go wrong with language models. No text holds a key, an address or a text of a page."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from harvester.llm.client import Usage

type LlmErrorKind = Literal[
    "auth",  # the key is wrong or may not do this
    "quota",  # the account has no money left, or its limit for the month is reached
    "rate_limit",  # 429: too many calls or tokens for now
    "not_found",  # no such model, or no such interface at the address
    "bad_request",  # the endpoint does not take this request; see ``too_large``
    "server",  # an error of the endpoint, or an answer that cannot be read
    "timeout",
    "unreachable",
    "refused",  # the model or a filter does not want to answer
    "cut_off",  # the answer is longer than allowed
]
# Why a record has no answer, or not the second part of it.
type RecordError = Literal[
    LlmErrorKind,
    "too_large",  # its text is too long for the model or for the limits of the account
    "no_json",  # also the second answer was not in the form that was asked for
    "internal_error",
]
# Why a job is paused, and with what a user can do about it.
type PauseReason = Literal[
    "user",
    "filling",  # its records are still being collected
    "cap",
    "no_profile",  # there is none for the source, or it is switched off
    "no_key",
    "key_unreadable",  # it was stored with another secret key
    "profile_off",
    "source_off",  # the LLM of the source was switched off
    # Of `LlmErrorKind`: the first four are for a user to solve; the endpoint had the others again
    # and again, and nothing else came from it.
    "auth",
    "quota",
    "not_found",
    "bad_request",
    "rate_limit",
    "server",
    "timeout",
    "unreachable",
    "useless",  # many answers in a row, and none in the form that was asked for
    "internal_error",  # the source or the profile cannot be read; the log says why
]
type CheckProblem = Literal[
    LlmErrorKind,
    "no_json",  # it answers, but not in the form that was asked for
    "key_unreadable",  # the stored key cannot be decrypted
]
type Setting = Literal["mode", "effort", "limit", "tools"]  # what an older server may not know
# Why the chat and the selection have no model to ask.
type ChatProblem = Literal[
    "no_profile",  # none is chosen for them
    "no_key",
    "key_unreadable",  # it was stored with another secret key
    "profile_off",
]
type AskReason = Literal[
    LlmErrorKind,
    ChatProblem,
    "too_large",  # for the model or for the limits of the account; a shorter question may pass
    "cap",  # the next call might cost more than is left
]
type InputProblem = Literal[
    "name_invalid",
    "name_taken",
    "url_scheme",
    "url_host",
    "url_credentials",
    "url_query",
    "url_invalid",
    "key_missing",
    "key_invalid",
    "model_invalid",
    "calls_range",
    "requests_range",
    "tokens_range",
    "price_input_invalid",
    "price_cached_invalid",
    "price_output_invalid",
    "price_input_missing",
    "price_output_missing",
]


class LlmError(Exception):
    """A call failed. ``retry_after``: the wait in seconds that the endpoint asks for;
    ``status``: its HTTP status; ``usage``: what an answer has used that is no use (``refused``,
    ``cut_off``), since it is paid all the same; ``about``: the setting that it does not take, if
    it says so; ``too_large``: with ``bad_request``, the messages are too long for the model or for
    the tokens per minute of the account. Waiting does not help, and shorter ones may pass."""

    def __init__(
        self,
        kind: LlmErrorKind,
        retry_after: float | None = None,
        *,
        status: int | None = None,
        usage: Usage | None = None,
        about: Setting | None = None,
        too_large: bool = False,
    ) -> None:
        super().__init__(kind if status is None else f"{kind} (HTTP {status})")
        self.kind: LlmErrorKind = kind
        self.retry_after = retry_after
        self.status = status
        self.usage = usage
        self.about: Setting | None = about
        self.too_large = too_large


class LlmInputError(Exception):
    """A value for a profile is not usable; ``problem`` says which and why."""

    def __init__(self, problem: InputProblem) -> None:
        super().__init__(problem)
        self.problem: InputProblem = problem


class ProfileNotFoundError(Exception):
    """There is no such profile."""

    def __init__(self) -> None:
        super().__init__("no such profile")


class ProfileInUseError(Exception):
    """The profile cannot go: a source names it, or a job that is not finished."""

    def __init__(self, by: Literal["source", "job"]) -> None:
        super().__init__(f"a {by} uses the profile")
        self.by: Literal["source", "job"] = by


class JobNotFoundError(Exception):
    """There is no such job."""

    def __init__(self) -> None:
        super().__init__("no such job")


class JobOpenError(Exception):
    """The source has a job of this kind that is not over; ``job_id`` names it."""

    def __init__(self, job_id: int) -> None:
        super().__init__(f"job {job_id} is not over")
        self.job_id = job_id


class CapTooLowError(Exception):
    """The job has cost as much as this already."""

    def __init__(self) -> None:
        super().__init__("the cap is not above the cost")


class CapChangedError(Exception):
    """The cap is another one than the user has seen, or the job does not wait for one any more."""

    def __init__(self) -> None:
        super().__init__("the cap was changed")


class LlmOffError(Exception):
    """Nobody has switched the LLM on for this source."""

    def __init__(self) -> None:
        super().__init__("the LLM is off for this source")


class NoProfileError(Exception):
    """There is no profile for the source, or it is switched off."""

    def __init__(self) -> None:
        super().__init__("no profile for this source")


class AskError(Exception):
    """There is no answer for the chat or the selection; ``reason`` says why. ``about``: as in
    `LlmError`, for example "tools". ``is_of_chat``: with "cap", it is that of the chat which a
    judgement was begun in, and not its own."""

    def __init__(
        self, reason: AskReason, about: Setting | None = None, *, is_of_chat: bool = False
    ) -> None:
        super().__init__(reason)
        self.reason: AskReason = reason
        self.about: Setting | None = about
        self.is_of_chat = is_of_chat

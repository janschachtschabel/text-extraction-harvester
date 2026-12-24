"""What can go wrong with workers. No text holds a key or an address."""

from typing import Literal

type WorkerErrorKind = Literal[
    "unreachable",  # no connection, no answer in time, or a proxy says that nobody is there
    "unauthorized",  # 401: the key is wrong
    "forbidden",  # 403: the key may not do this
    "limited",  # 429: too many requests, or too many open jobs
    "overloaded",  # 503 or an error of the worker itself
    "refused",  # 4xx: the worker does not take this request
    "gone",  # the worker does not know the job
    "invalid_answer",  # a redirect, or something that is no answer of a text-extraction service
]
# What is wrong with a worker: a failed call, or one of the last three.
type WorkerProblem = Literal[
    WorkerErrorKind,
    "jobs_off",  # it answers, but its jobs are switched off, and pages are sent as jobs
    "key_unreadable",  # its stored key cannot be decrypted
    "unreadable_jobs",  # it answers, but its answers with pages cannot be read, one after another
]
type InputProblem = Literal[
    "name_invalid",
    "name_taken",
    "url_scheme",
    "url_host",
    "url_credentials",
    "url_query",
    "url_invalid",
    "url_taken",
    "key_missing",
    "key_invalid",
    "max_pages_range",
    "group_invalid",
]


class WorkerError(Exception):
    """A call to a worker failed. ``retry_after`` is the wait in seconds that the worker asks
    for, ``status`` its HTTP status when there was one."""

    def __init__(
        self, kind: WorkerErrorKind, retry_after: float | None = None, *, status: int | None = None
    ) -> None:
        super().__init__(kind if status is None else f"{kind} (HTTP {status})")
        self.kind: WorkerErrorKind = kind
        self.retry_after = retry_after
        self.status = status


class WorkerInputError(Exception):
    """A value for a worker is not usable; ``problem`` says which and why."""

    def __init__(self, problem: InputProblem) -> None:
        super().__init__(problem)
        self.problem: InputProblem = problem


class WorkerNotFoundError(Exception):
    """There is no such worker."""

    def __init__(self) -> None:
        super().__init__("no such worker")

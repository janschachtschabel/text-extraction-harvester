"""What can go wrong with proposals. No text holds a name, a wish or an address."""

from typing import Literal

type ProposalState = Literal[
    "open", "working", "accepted", "declined", "expired", "replaced", "unclear"
]
# Why a proposal was not carried out. The first five: it has expired; with the others it is still
# open, and the user can do something about it or try again.
type ProposalProblem = Literal[
    "changed",  # what it was made from is not as it was
    "old",
    "source_gone",
    "job_over",  # what it would stop or pause has ended
    "job_paused",  # what it would pause stands still already
    "admin_needed",
    "busy",  # the source is being read, searched or changed
    "update_open",
    "nothing_to_read",
    "one_time",  # an order is read once and never updated
    "set_gone",
    "extension_gone",
    "profile_gone",
    "name_taken",
    "value",  # one that cannot be used
    "internal_error",
]


class ProposalError(Exception):
    """The base of all errors of the proposals."""


class ProposalNotFoundError(ProposalError):
    """There is no such proposal for this user, or nothing in it with this number."""

    def __init__(self) -> None:
        super().__init__("no such proposal")


class ProposalOverError(ProposalError):
    """Nothing can be done with it any more; ``state`` and, if it has expired, ``problem`` say
    why."""

    def __init__(self, state: ProposalState, problem: ProposalProblem | None = None) -> None:
        super().__init__(state if problem is None else f"{state}: {problem}")
        self.state: ProposalState = state
        self.problem: ProposalProblem | None = problem


class UserInactiveError(ProposalError):
    """The user has been switched off or removed, so nothing happens in this name."""

    def __init__(self) -> None:
        super().__init__("the user is not active")

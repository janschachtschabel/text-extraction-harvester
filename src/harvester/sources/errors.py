"""What can go wrong with sources. No text holds an address or a name."""

from typing import Literal

type InputProblem = Literal[
    "name_missing",
    "name_invalid",
    "start_url_missing",
    "start_url_invalid",
    "overview_urls_invalid",
    "max_pages_range",
    "depth_range",
    "mode_invalid",
    "format_invalid",
    "languages_invalid",
    "contract_note_missing",
    "pages_per_minute_range",
    "pages_at_once_range",
]


class SourceError(Exception):
    """The base of all errors of the sources."""


class SourceInputError(SourceError):
    """A value for a source is not usable; ``problem`` says which and why."""

    def __init__(self, problem: InputProblem) -> None:
        super().__init__(problem)
        self.problem: InputProblem = problem


class SourceNotFoundError(SourceError):
    """There is no such source."""

    def __init__(self) -> None:
        super().__init__("no such source")


class NodeNotFoundError(SourceError):
    """The source has no page there."""

    def __init__(self) -> None:
        super().__init__("no page in this node")


class AdminNeededError(SourceError):
    """Only an admin sets contract mode, or changes a source that has it on."""

    def __init__(self) -> None:
        super().__init__("only an admin may do this")


class SourceBusyError(SourceError):
    """A run or a discovery of the source is not over."""

    def __init__(self) -> None:
        super().__init__("the source is in use")


class NothingToReadError(SourceError):
    """No page is selected, or all of them have been read."""

    def __init__(self) -> None:
        super().__init__("no page to read")

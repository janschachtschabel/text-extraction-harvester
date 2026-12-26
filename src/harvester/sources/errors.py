"""What can go wrong with sources. No text holds an address or a name."""

from typing import Literal

type InputProblem = Literal[
    "name_missing",
    "name_invalid",
    "start_url_missing",
    "start_url_invalid",
    "area_missing",  # the address is that of the whole website
    "overview_urls_invalid",
    "max_pages_range",
    "depth_range",
    "mode_invalid",
    "format_invalid",
    "languages_invalid",
    "contract_note_missing",
    "pages_per_minute_range",
    "pages_at_once_range",
    "llm_cap_invalid",
    "terms_missing",
    "terms_invalid",
    "search_language_invalid",
    "search_choice_invalid",
    "allowed_invalid",
    "blocked_invalid",
    "most_new_range",
    "workers_missing",
]

type FileProblem = Literal[
    "too_large",
    "too_many_rows",
    "too_many_columns",
    "too_many_cells",
    "cell_too_long",
    "too_nested",
    "takes_too_long",
    "unknown_format",
    "unreadable",
    "list_misplaced",  # in a JSON file
    "no_rows",
    "disk_full",
]


class FileError(Exception):
    """A file that cannot be taken; ``code`` says why."""

    def __init__(self, code: FileProblem) -> None:
        super().__init__(code)
        self.code: FileProblem = code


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


class SourceChangedError(SourceError):
    """Somebody has changed what a form or a proposal was made from: the metadata of the source or
    their set, its settings, its pages or the decisions about them."""

    def __init__(self) -> None:
        super().__init__("the source has changed")


class SourceBusyError(SourceError):
    """A run or a discovery of the source is not over, or it is being removed or gets a new list."""

    def __init__(self) -> None:
        super().__init__("the source is in use")


class OneTimeError(SourceError):
    """It is an order, which nobody keeps up to date: no updates, no schedule, no stable links."""

    def __init__(self) -> None:
        super().__init__("the source is read once only")


class NothingToReadError(SourceError):
    """No page is selected, or all of them have been read."""

    def __init__(self) -> None:
        super().__init__("no page to read")

"""What can go wrong with sets and vocabularies. No text holds a name or a value."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

type ProblemCode = Literal[
    "missing",  # something needed is not there or empty
    "unknown",  # it names something that does not exist
    "invalid",  # of another kind than expected
    "twice",
    "not_for_type",  # a setting that fields of this type do not have
    "too_long",
    "too_many",
    "too_deep",
    "no_uri",  # what stands in the place of a web address is none
]
type InputProblem = Literal[
    "name_missing",
    "name_invalid",
    "name_taken",
    "description_too_long",
    "key_invalid",
    "key_taken",
    "too_many_selectors",  # more than a worker takes
    "default_hidden",  # the set for new sources has to be there
    "own_hidden",  # only a template can be hidden
]
type ValueProblem = Literal[
    "not_in_list",
    "too_long",
    "wrong_form",  # the field has a pattern
    "invalid",  # no number, date, address or whatever the type of the field is
]
type FileProblem = Literal[
    "too_large",
    "unreadable",
    "unknown_format",
    "zip_too_large",  # unpacked, or with too many files
    "too_much",  # more values than one set or list has
    "no_schemas",
    "several_cores",  # two schemas that name others
    "same_name",
    "mixed",  # a ZIP file or a set among several files
]


@dataclass(frozen=True)
class Problem:
    """``path`` says where, for example ``fields.3.vocabulary``, ``entries.0.value`` or
    ``lines.0.uri``."""

    path: str
    code: ProblemCode


class MetadataError(Exception):
    """The base of all errors of the metadata."""


class DefinitionError(MetadataError):
    """A set or a vocabulary does not fit together; ``problems`` has the first ones."""

    def __init__(self, problems: Sequence[Problem]) -> None:
        super().__init__(", ".join(sorted({one.code for one in problems})))
        self.problems = list(problems)


class MetadataInputError(MetadataError):
    """A name, a key, a description or a list of selectors is not usable, or a set cannot be
    hidden."""

    def __init__(self, problem: InputProblem) -> None:
        super().__init__(problem)
        self.problem: InputProblem = problem


class MetadataValueError(MetadataError):
    """What a user enters for a field does not fit; ``left`` is the part, at most 500 characters."""

    def __init__(self, problem: ValueProblem, left: str) -> None:
        super().__init__(problem)
        self.problem: ValueProblem = problem
        self.left = left


class MetadataFileError(MetadataError):
    """A file that is no set or vocabulary at all."""

    def __init__(self, code: FileProblem) -> None:
        super().__init__(code)
        self.code: FileProblem = code


class SetNotFoundError(MetadataError):
    def __init__(self) -> None:
        super().__init__("no such metadata set")


class ExtensionNotFoundError(MetadataError):
    def __init__(self) -> None:
        super().__init__("the metadata set has no such extension")


class FieldNotFoundError(MetadataError):
    def __init__(self) -> None:
        super().__init__("the record has no such field")


class VocabularyNotFoundError(MetadataError):
    def __init__(self) -> None:
        super().__init__("no such vocabulary")


class SetChangedError(MetadataError):
    """Somebody else has saved the set in between."""

    def __init__(self) -> None:
        super().__init__("the metadata set has changed")


class VocabularyChangedError(MetadataError):
    """Somebody else has saved the vocabulary in between."""

    def __init__(self) -> None:
        super().__init__("the vocabulary has changed")


class BuiltinError(MetadataError):
    """What comes with the package is read-only; a copy is not."""

    def __init__(self) -> None:
        super().__init__("comes with the package")


class InUseError(MetadataError):
    """A source uses the set, or a set the vocabulary or one of its values; ``names`` are theirs."""

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__("in use")
        self.names = list(names)

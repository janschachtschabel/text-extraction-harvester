"""What a metadata set is: its fields, their order of origins, and extensions for types of content.

The JSON of a set leaves out what has its default, in the database and in files. So the defaults
here are a part of the format and do not change.
"""

import re
import unicodedata
from collections.abc import Collection, Iterable, Iterator
from itertools import islice
from typing import Annotated, Any, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from harvester.metadata.errors import DefinitionError, Problem, ProblemCode
from harvester.metadata.patterns import is_pattern

type FieldType = Literal[
    "text",
    "long_text",
    "number",
    "integer",
    "boolean",
    "date",
    "datetime",
    "time",
    "url",
    "vocabulary",
    "object",
]
# Where a value may come from. The fields order these; `manual`, a user's own value, always wins
# and so is not among them.
type Origin = Literal["import", "fixed", "page", "selector", "llm"]
# What a page says about itself, as a field may use it.
type PageSource = Literal[
    "title",
    "description",
    "keywords",
    "language",
    "authors",
    "site_name",
    "license",
    "license_version",
    "custom_license",  # one that is no Creative Commons licence
    "published",
    "modified",
    "image",
    "image_origin",  # "page" if the page names an image
    "url",
    "educational_level",  # these three from LRMI
    "resource_type",
    "audience",
]

MAX_FIELDS: Final = 200  # that one record can have: those of the set and of one extension
MAX_ALL_FIELDS: Final = 1000  # of a set with all extensions and sub-fields
MAX_EXTENSIONS: Final = 50
MAX_LABEL: Final = 300
MAX_INSTRUCTION: Final = 4000
MAX_EXAMPLES: Final = 10
MAX_LEVELS: Final = 2  # of sub-fields
ORIGINS: Final[tuple[Origin, ...]] = get_args(Origin.__value__)
_PROVEN: Final = ("license", "license_version", "custom_license", "authors")
# What a label or a key calls them. The law ("Urheberrecht") and an authority are something else.
_LICENSE_WORDS: Final = re.compile(
    r"lizenz|licen[cs]e|nutzungsrecht|nutzungsbeding|terms of use", re.IGNORECASE
)
_AUTHOR_WORDS: Final = re.compile(
    r"(?:autor|author)(?!i[tz])|urheber(?!recht)|verfasser|creator", re.IGNORECASE
)
_WORDY: Final = ("text", "long_text", "vocabulary")
_MAX_PATTERN: Final = 500
_MAX_PROBLEMS: Final = 50
KEY: Final = r"^[A-Za-z0-9@][A-Za-z0-9_:.@-]*$"
_CODES: Final[dict[str, ProblemCode]] = {
    "missing": "missing",
    "extra_forbidden": "unknown",
    "string_too_long": "too_long",
    "too_long": "too_many",
    "recursion_loop": "too_deep",
}

type Key = Annotated[str, StringConstraints(max_length=100, pattern=KEY)]
type Example = Annotated[str, StringConstraints(min_length=1, max_length=MAX_LABEL)]


class Strict(BaseModel):
    """The base of everything that comes from forms and files."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class _InLanguages(Strict):
    de: str = ""
    en: str = ""

    def __bool__(self) -> bool:
        return bool(self.de or self.en)

    def get(self, language: Literal["de", "en"]) -> str:
        """The text in this language, else in the other one."""
        return (self.de or self.en) if language == "de" else (self.en or self.de)


class Label(_InLanguages):
    de: str = Field(default="", max_length=MAX_LABEL)
    en: str = Field(default="", max_length=MAX_LABEL)


class Instruction(_InLanguages):
    de: str = Field(default="", max_length=MAX_INSTRUCTION)
    en: str = Field(default="", max_length=MAX_INSTRUCTION)


class Group(Strict):
    """A heading above fields."""

    id: Key
    label: Label


class FieldDef(Strict):
    key: Key
    label: Label
    type: FieldType
    multiple: bool = False
    required: bool = False
    group: str = ""  # the id of a `Group`, or none
    active: bool = True  # else it is only kept in the set
    vocabulary: str | None = None  # the key of the list, for the type of this name
    instruction: Instruction = Instruction()  # what belongs here, for people and the LLM
    examples: tuple[Example, ...] = Field(default=(), max_length=MAX_EXAMPLES)  # of good values
    origins: tuple[Origin, ...] = Field(default=ORIGINS, max_length=len(ORIGINS))
    page_sources: tuple[PageSource, ...] = Field(default=(), max_length=20)  # the first one wins
    quote: bool = False  # a value of the LLM needs a verbatim quote from the page
    pattern: str | None = Field(default=None, max_length=_MAX_PATTERN)  # for the whole text
    max_length: int | None = Field(default=None, ge=1, le=100_000)
    fields: tuple["FieldDef", ...] = Field(default=(), max_length=50)  # of an object

    @property
    def needs_quote(self) -> bool:
        """Whether an answer of the LLM counts only with a quote: also for a licence and an
        author of a set that does not ask for it, and for an object with such a sub-field."""
        is_proven = bool(self.page_sources) and self.page_sources[0] in _PROVEN
        is_proven = is_proven or self.names_license or self._names(_AUTHOR_WORDS)
        return self.quote or is_proven or any(one.needs_quote for one in self.fields)

    @property
    def names_license(self) -> bool:
        """Whether the label or the key says that a licence belongs here."""
        return self._names(_LICENSE_WORDS)

    def _names(self, words: re.Pattern[str]) -> bool:
        return self.type in _WORDY and bool(
            words.search(f"{self.key} {self.label.de} {self.label.en}")
        )


class Extension(Strict):
    """More fields for one type of content. Without ``type_value`` only a user can choose it."""

    key: Key
    label: Label
    type_value: str | None = None  # the value of ``type_field`` that it belongs to
    by_llm: bool = True  # whether the LLM may choose it
    fields: tuple[FieldDef, ...] = Field(default=(), max_length=MAX_FIELDS)


class SetDefinition(Strict):
    groups: tuple[Group, ...] = Field(default=(), max_length=MAX_FIELDS)
    fields: tuple[FieldDef, ...] = Field(default=(), max_length=MAX_FIELDS)
    extensions: tuple[Extension, ...] = Field(default=(), max_length=MAX_EXTENSIONS)
    type_field: str | None = None  # the field whose value chooses the extension

    def fields_for(self, extension: str | None) -> list[FieldDef]:
        """The active fields of a record. An extension that the set does not have adds none, as
        when it was removed after a source had chosen it."""
        more = (one.fields for one in self.extensions if one.key == extension)
        return [field for fields in (self.fields, *more) for field in fields if field.active]

    def walk(self) -> Iterator[tuple[str, FieldDef]]:
        """Every field and sub-field with its path."""
        yield from _walk("fields", self.fields)
        for number, extension in enumerate(self.extensions):
            yield from _walk(f"extensions.{number}.fields", extension.fields)

    def dump(self) -> dict[str, Any]:
        """As JSON, without what has its default."""
        return self.model_dump(mode="json", exclude_defaults=True)


def _walk(path: str, fields: Iterable[FieldDef]) -> Iterator[tuple[str, FieldDef]]:
    for number, field in enumerate(fields):
        yield f"{path}.{number}", field
        yield from _walk(f"{path}.{number}.fields", field.fields)


def parse_definition(data: object) -> SetDefinition:
    """A checked definition from JSON or from a `SetDefinition` that was put together elsewhere;
    `DefinitionError` with all that is wrong."""
    definition = validated(SetDefinition, data)
    refuse(definition_problems(definition))
    return definition


def validated[M: Strict](model: type[M], data: object) -> M:
    """``data`` as this model, with every problem as a `DefinitionError`."""
    if isinstance(data, BaseModel):  # also one from `model_copy`, which checks nothing
        data = data.model_dump()
    try:
        return model.model_validate(data)
    except RecursionError:
        raise DefinitionError([Problem("", "too_deep")]) from None
    except ValidationError as error:
        # `from None`: the errors of pydantic repeat what was entered.
        problems = [
            Problem(".".join(map(str, one["loc"])), _CODES.get(one["type"], "invalid"))
            for one in islice(error.errors(include_url=False, include_input=False), _MAX_PROBLEMS)
        ]
        raise DefinitionError(problems) from None


def refuse(problems: Iterable[Problem]) -> None:
    """Raise a `DefinitionError` if there are any."""
    found = list(islice(problems, _MAX_PROBLEMS))
    if found:
        raise DefinitionError(found)


def twice(path: str, name: str, values: Iterable[str]) -> Iterator[Problem]:
    """A problem at ``path.<number>.name`` for every value that came before."""
    seen: set[str] = set()
    for number, value in enumerate(values):
        if value in seen:
            yield Problem(f"{path}.{number}.{name}", "twice")
        seen.add(value)


def definition_problems(definition: SetDefinition) -> Iterator[Problem]:
    """What does not fit together, apart from the vocabularies, which are not here."""
    if sum(1 for _ in definition.walk()) > MAX_ALL_FIELDS:
        yield Problem("fields", "too_many")
        return
    base = [field.key for field in definition.fields]
    groups = {group.id for group in definition.groups}
    yield from twice("groups", "id", (group.id for group in definition.groups))
    for number, group in enumerate(definition.groups):
        if not group.label:
            yield Problem(f"groups.{number}.label", "missing")
    yield from _keys_twice("fields", definition.fields)
    for path, field in definition.walk():
        yield from _field_problems(path, field, groups)
    yield from twice("extensions", "key", (one.key for one in definition.extensions))
    for number, extension in enumerate(definition.extensions):
        path = f"extensions.{number}"
        if not extension.label:
            yield Problem(f"{path}.label", "missing")
        if extension.by_llm and extension.type_value is None:
            yield Problem(f"{path}.type_value", "missing")
        yield from _keys_twice(f"{path}.fields", extension.fields)
        for index, field in enumerate(extension.fields):
            if field.key in base:
                yield Problem(f"{path}.fields.{index}.key", "twice")
        if len(base) + len(extension.fields) > MAX_FIELDS:
            yield Problem(f"{path}.fields", "too_many")
    yield from _type_problems(definition)


def _keys_twice(path: str, fields: Iterable[FieldDef]) -> Iterator[Problem]:
    yield from twice(path, "key", (field.key for field in fields))


def _type_problems(definition: SetDefinition) -> Iterator[Problem]:
    chosen = [
        (number, one.type_value)
        for number, one in enumerate(definition.extensions)
        if one.type_value is not None
    ]
    seen = set()
    for number, value in chosen:
        if value in seen:
            yield Problem(f"extensions.{number}.type_value", "twice")
        seen.add(value)
    if definition.type_field is None:
        if chosen:
            yield Problem("type_field", "missing")
        return
    field = next((one for one in definition.fields if one.key == definition.type_field), None)
    if field is None:
        yield Problem("type_field", "unknown")
    elif field.type != "vocabulary" or field.multiple:
        yield Problem("type_field", "invalid")


def _field_problems(path: str, field: FieldDef, groups: Collection[str]) -> Iterator[Problem]:
    if not field.label:
        yield Problem(f"{path}.label", "missing")
    if field.group and field.group not in groups:
        yield Problem(f"{path}.group", "unknown")
    if len(set(field.origins)) < len(field.origins):
        yield Problem(f"{path}.origins", "twice")
    for name, type_ in (("vocabulary", "vocabulary"), ("fields", "object")):
        if field.type == type_ and not getattr(field, name):
            yield Problem(f"{path}.{name}", "missing")
        elif field.type != type_ and getattr(field, name):
            yield Problem(f"{path}.{name}", "not_for_type")
    if field.type == "object" and path.count(".fields.") >= MAX_LEVELS + path.startswith("ext"):
        yield Problem(f"{path}.fields", "too_deep")
    yield from _keys_twice(f"{path}.fields", field.fields)
    for name in ("pattern", "max_length"):
        if getattr(field, name) and field.type not in ("text", "long_text"):
            yield Problem(f"{path}.{name}", "not_for_type")
    if field.pattern and not is_pattern(field.pattern):
        yield Problem(f"{path}.pattern", "invalid")


def make_key(name: str, taken: Collection[str]) -> str:
    """A key for something a user has only given a name: ``Zielgruppe (Alter)`` becomes
    ``zielgruppe_alter``, and ``zielgruppe_alter_2`` if there is one already."""
    text = name.casefold()
    for umlaut, letters in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        text = text.replace(umlaut, letters)
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    first = key = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:80].strip("_") or "x"
    number = 2
    while key in taken:
        key, number = f"{first}_{number}", number + 1
    return key

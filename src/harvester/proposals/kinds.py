"""What each kind of proposal says. This is all that a proposal can change: a value that has no
place here, such as contract mode, is refused, whoever writes it."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, Field, model_validator

from harvester.exports.service import ExportFormat
from harvester.jobs.kinds import JobKind
from harvester.metadata import editing
from harvester.metadata.definition import FieldDef, SetDefinition, Strict, parse_definition
from harvester.previews.paths import PreviewMode
from harvester.sources.extent import Extent, draft_for
from harvester.sources.search import Period, SearchOrder
from harvester.sources.service import MAX_CAP, MAX_CHOICES, SETTINGS, Purpose, SourceDraft
from harvester.updates.schedule import Every, Schedule
from harvester.workers.client import MAX_URL_LENGTH, Format, Mode, Scope

type Kind = Literal[
    "selection",
    "source",
    "metadata",
    "set",
    "settings",
    "reading",
    "stop",  # or a pause
    "set_change",
    "file",
]
type Verdict = Literal["take", "leave", "mixed", "unsure"]
type ReadingKind = Literal["new", "update", "update_all"]
type LineChoice = Literal["take", "leave", "ask"]
# Why a line is as it is, where the model has said nothing about it; texts `proposal_note.<key>`.
type LineNote = Literal[
    "limit",  # the cap was reached before
    "unread",  # its pages could not be looked at
    "untried",  # its pages had no turn to be looked at, so nobody knows whether they can
    "no_answer",  # nothing usable came
    "crowded",  # so many folders lie in it that a few samples say little, and too many pages
    "new",  # it was found after the judgement
    "yours",  # a rule that a user has made in the meantime
]
type Among = Literal["all", "open", "selected"]

TAKES: Final[Mapping[LineChoice, bool | None]] = {"take": True, "leave": False, "ask": None}
MAX_WISH: Final = 4000  # signs
MAX_REASON: Final = 500
_MAX_ID: Final = 2**63 - 1  # that the database can hold

type Wish = Annotated[str, Field(max_length=MAX_WISH)]
type RowId = Annotated[int, Field(ge=1, le=_MAX_ID)]
type Reason = Annotated[str, Field(max_length=MAX_REASON)]


class SinglePage(Strict):
    """A decision about one page, which changes no rule."""

    page_id: RowId
    verdict: Literal["take", "leave", "unsure"]
    reason: Reason = ""
    take: bool | None = None  # as the user has it now; None: what the line says


class Line(Strict):
    """A folder with one verdict, or some single pages in it."""

    number: int = Field(ge=1)  # names it, also when others come or go
    node: str = ""  # as in `Choice`, with the next one
    origin: str = ""
    # False: only the ``singles`` count, and the folder merely says where they lie.
    is_rule: bool = True
    verdict: Verdict
    reason: Reason = ""
    note: LineNote | None = None
    pages: int = Field(default=0, ge=0)  # how many it is about
    samples: tuple[str, ...] = Field(default=(), max_length=8)
    folders: int = Field(default=0, ge=0)  # in it that have no line of their own
    folder_names: tuple[str, ...] = Field(default=(), max_length=8)  # of the largest of these
    choice: LineChoice  # as the user has it now
    proposed: LineChoice | None = None  # and as it was at first; None: the same
    singles: tuple[SinglePage, ...] = ()

    @model_validator(mode="after")
    def _has_a_folder(self) -> Self:
        if self.is_rule and (self.node.find("/") < 1 or not self.node.endswith("/")):
            raise ValueError("a rule needs a folder")
        return self


class Selection(Strict):
    wish: Wish = ""
    among: Among = "all"
    lines: tuple[Line, ...] = Field(max_length=MAX_CHOICES)
    # Pages that were found later are new to the verdicts. None: when it was stored.
    judged_at: datetime | None = None

    @model_validator(mode="after")
    def _nothing_is_there_twice(self) -> Self:
        if len({one.number for one in self.lines}) < len(self.lines):
            raise ValueError("two lines have the same number")
        rules = [(one.node, one.origin) for one in self.lines if one.is_rule]
        if len(set(rules)) < len(rules):
            raise ValueError("two lines are about the same folder")
        pages = [single.page_id for one in self.lines for single in one.singles]
        if len(set(pages)) < len(pages):
            raise ValueError("a page is named twice")
        return self


class Search(Strict):
    """A `SearchOrder`. Its hits are looked through before they are read, unless they are those on a
    topic in one website."""

    terms: tuple[str, ...]
    language: str | None = None
    period: Period = "any"
    allowed: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    most_new: int = 50
    take: Literal["review", "all"] = "review"


class NewSource(Strict):
    """``address`` and ``words`` belong to a website: the user can still switch between all of it,
    an area and the pages on a topic, see ``about``. ``purpose``: "once" is an order."""

    kind: Literal["website", "search"]
    purpose: Purpose = "keep"
    with_metadata: bool | None = None  # None: as is usual for the purpose
    name: str = ""
    start_url: str | None = None
    scope: Scope = "host"
    max_pages: int = 10_000
    depth: int = 5
    mode: Mode = "auto"
    format: Format = "markdown"
    languages: tuple[str, ...] = ()
    pages_per_minute: int = 60
    preview: PreviewMode = "page_or_screenshot"
    search: Search | None = None
    wish: Wish = ""
    address: str = Field(default="", max_length=MAX_URL_LENGTH)
    words: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _is_one_or_the_other(self) -> Self:
        if (self.kind == "search") != (self.search is not None):
            raise ValueError("a search order needs its terms, and only this one")
        if self.kind == "search" and self.start_url is not None:
            raise ValueError("a search order has no address")
        if self.search is not None and self.search.take == "all" and not self.address:
            raise ValueError("the hits of the whole web are looked through")
        return self

    @classmethod
    def about(cls, extent: Extent, address: str, words: Sequence[str] = (), wish: str = "") -> Self:
        """So much of the website at this cleaned address; `SourceInputError`."""
        draft = draft_for(extent, address, ",".join(words))
        order, search = draft.search, None
        if order is not None:
            search = Search(terms=tuple(order.terms), allowed=tuple(order.allowed), take="all")
        return cls(
            kind="website" if order is None else "search",
            start_url=draft.start_url,
            scope=draft.scope,
            search=search,
            wish=wish,
            address=address,
            words=tuple(words),
        )

    @property
    def website(self) -> str:
        """The address that it is about; empty: it is a search of the whole web."""
        return self.address or self.start_url or ""

    @property
    def extent(self) -> Extent | None:
        """None: it is a search of the whole web."""
        if self.kind == "search":
            return "topic" if self.address else None
        return "area" if self.scope == "path" else "whole"

    def draft(self) -> SourceDraft:
        values = self.model_dump(exclude={"wish", "search", "address", "words"})
        order = None if self.search is None else SearchOrder(**self.search.model_dump())
        return SourceDraft(**values, search=order)


class MetadataValues(Strict):
    set_id: RowId | None  # None: the template with the data of the page alone
    extension: str | None
    llm: bool
    cap: Decimal | None = Field(default=None, gt=0, le=MAX_CAP)  # USD; None: as it is


class MetadataChange(MetadataValues):
    before: MetadataValues | None = None  # set when it is stored


class NewSet(Strict):
    name: str
    description: str = ""
    definition: SetDefinition


class ScheduleValues(Strict):
    every: Every
    at: str | None = None
    day: int | None = None
    month: int | None = None

    def checked(self) -> Schedule:
        return Schedule.checked(self.every, self.at, self.day, self.month)


class SettingsValues(Strict):
    """What is None stays as it is."""

    name: str | None = None
    format: Format | None = None
    mode: Mode | None = None
    preview: PreviewMode | None = None
    languages: tuple[str, ...] | None = None
    pages_per_minute: int | None = None
    schedule: ScheduleValues | None = None
    purpose: Purpose | None = None  # "once" ends the schedule, too

    def changes(self) -> dict[str, Any]:
        """For `SourceService.change_settings`."""
        values = {name: getattr(self, name) for name in SETTINGS}
        return {name: value for name, value in values.items() if value is not None}


class SettingsChange(SettingsValues):
    before: SettingsValues | None = None  # of the same settings; set when it is stored

    @model_validator(mode="after")
    def _says_something(self) -> Self:
        if not self.changes() and self.schedule is None and self.purpose is None:
            raise ValueError("no setting is named")
        return self


class Reading(Strict):
    what: ReadingKind
    pages: int = Field(ge=0)  # as it was shown, with the next two
    minutes: int = Field(ge=0)
    cost: Decimal | None = Field(default=None, ge=0)  # USD; None: unknown, or no model is asked
    file: ExportFormat | None = None  # that the user wants to have at the end


class NamedJob(Strict):
    kind: JobKind
    id: RowId
    name: str = ""  # of its source, as it was shown


class Stop(Strict):
    jobs: tuple[NamedJob, ...] = Field(min_length=1, max_length=50)
    pauses: bool = False  # else they end for good


class FieldChange(Strict):
    key: str  # of the field as it is now, or of the new one
    place: str = editing.BASE  # the type of content that it belongs to; else it is for all
    before: FieldDef | None = None  # None: it is new. Set when it is stored
    field: FieldDef | None = None  # None: it is removed


class SetChange(Strict):
    set_id: RowId
    changes: tuple[FieldChange, ...] = Field(max_length=100)
    name: str | None = None  # another one; that of the copy, if there is one
    # Set when it is stored, as are the next ones: a template stays as it is.
    is_copy: bool = False
    old_name: str = ""
    edits: int = 0  # of the set, so that nothing gets lost that somebody else has saved

    @model_validator(mode="after")
    def _says_something(self) -> Self:
        if not self.changes and self.name is None:
            raise ValueError("nothing would change")
        return self

    def of(self, definition: SetDefinition) -> SetDefinition:
        """The set with the changes. `PlaceGoneError` if it does not have such a field."""
        for one in self.changes:
            place = (one.place, one.key)
            if one.field is None:
                definition = editing.remove_field(definition, place)
            elif one.before is None:
                definition = editing.add_field(definition, place[:1], one.field)
            else:
                definition = editing.replace_field(definition, place, one.field)
        return definition


class FileOrder(Strict):
    format: ExportFormat


type Payload = (
    Selection
    | NewSource
    | MetadataChange
    | NewSet
    | SettingsChange
    | Reading
    | Stop
    | SetChange
    | FileOrder
)

_MODELS: Final[Mapping[Kind, type[Payload]]] = {
    "selection": Selection,
    "source": NewSource,
    "metadata": MetadataChange,
    "set": NewSet,
    "settings": SettingsChange,
    "reading": Reading,
    "stop": Stop,
    "set_change": SetChange,
    "file": FileOrder,
}


def parse_payload(kind: Kind, data: Mapping[str, Any] | BaseModel) -> Payload:
    """The checked payload. `pydantic.ValidationError` for one that does not fit, and
    `DefinitionError` or `ScheduleInputError` for a set or a schedule that makes no sense."""
    if isinstance(data, BaseModel):
        data = data.model_dump()
    payload: Payload = _MODELS[kind].model_validate(data)
    if isinstance(payload, NewSet):
        parse_definition(payload.definition)
    if isinstance(payload, SettingsChange) and payload.schedule is not None:
        payload.schedule.checked()
    return payload


def as_json(payload: Payload) -> dict[str, Any]:
    """As it is stored: without what has its default, so the defaults here do not change."""
    return payload.model_dump(mode="json", exclude_defaults=True)

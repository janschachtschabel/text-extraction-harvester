"""The tools of the chat: their names, what they are for, and what they take.

Each is a pydantic model, from which the JSON schema comes. Every argument has to be there, and
null is allowed where it says so, since strict schemas know no other way to leave one out. The
list is the same in every chat, so the cache of an endpoint serves it.

There is no tool that changes anything, and none that opens an address.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from harvester.exports.service import ExportFormat
from harvester.metadata.definition import PageSource
from harvester.previews.paths import PreviewMode
from harvester.proposals.kinds import Among
from harvester.sources.extent import Extent
from harvester.sources.service import Purpose
from harvester.updates.schedule import Every
from harvester.workers.client import Format, Mode

MAX_SEARCH: Final = 200  # characters

type Show = Literal["all", "selected", "open", "left_out", "unread", "failed"]
type DraftType = Literal[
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
]


class Arguments(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class ShowSource(Arguments):
    """Everything about the source of this chat: state, numbers of pages, metadata set, format, \
schedule, last run, and why pages have failed, with what to do."""


class ListSources(Arguments):
    """The sources and orders of the harvester, 20 at most, numbered."""

    text: str | None = Field(description="Only those with this in their name or address")


class OpenSource(Arguments):
    """Make a source the subject of this chat. All other tools are about this one."""

    number: int = Field(description="As list_sources has shown it")


class ListGroups(Arguments):
    """The groups of pages of the source, by folder and by where they were found, numbered, with \
how many pages they have and three examples."""

    folder: int | None = Field(description="Those below this group; null: of the whole source")


class ListPages(Arguments):
    """Pages of the source, 50 at a time, numbered."""

    group: int | None = Field(description="Only those in this group; null: all")
    show: Show
    text: str | None = Field(description="Only those with this in their title or address")
    part: int = Field(description="1 for the first 50, 2 for the next ones", ge=1)


class ReadPage(Arguments):
    """The beginning of the text of a page. At most 5 per answer."""

    page: int = Field(description="As list_pages has shown it")


class ListSets(Arguments):
    """The metadata sets with their fields, numbered, and the vocabularies with their keys. If the \
user names a set to be used, call this first and then suggest_metadata with its number."""


class SearchWeb(Arguments):
    """Search the web, for example for the address of a website. At most 3 per answer. The user \
sees the terms word for word."""

    terms: str = Field(description=f"At most {MAX_SEARCH} characters")


class SuggestSelection(Arguments):
    """Have all pages of the source judged against a wish. This takes a while and ends in a card \
with the right pages. Also for weeding out: with "selected" the wish says what does not belong."""

    wish: str = Field(description="What the user wants, in the user's own words")
    among: Among = Field(description="Which pages are judged. Usually all")


class SuggestSource(Arguments):
    """A card for a new source or a new order. After the click the harvester looks for its pages."""

    purpose: Purpose = Field(
        description="once: an order, whose pages are read a single time, as for a collection of "
        "texts that somebody needs now. keep: a source, which is read again and again and kept "
        "up to date"
    )
    texts_only: bool = Field(
        description="true: the user wants the texts and no metadata. Usual for an order"
    )
    kind: Literal["website", "search"] = Field(
        description="search: a standing order to search engines, for pages from anywhere"
    )
    address: str | None = Field(description="Of the website, as the user has written it")
    extent: Extent | None = Field(
        description="How much of the website, and null for a search. whole: find all its pages. "
        "area: only what lies below the address, such as a.org/blog/. topic: only the pages that a "
        "search engine finds in it for the terms, selected at once; quick, and right when few "
        "pages are wanted"
    )
    terms: list[str] | None = Field(
        description="For a search and for a topic: 1 to 5 short searches, a few words each"
    )
    wish: str = Field(description="Which pages the user wants, in the user's own words")


class SuggestMetadata(Arguments):
    """A card for the metadata of the source. null leaves something as it is."""

    set: int | None = Field(description="A set, as list_sets has shown it")
    extension: str | None = Field(
        description="The key of a type of content for all pages. null: with another set as each "
        "page says"
    )
    with_ai: bool | None = Field(description="Whether an AI fills what the pages do not say")
    cap: float | None = Field(description="The most that one job of the AI may cost, in USD")


class SuggestSettings(Arguments):
    """A card for settings of the source. null leaves something as it is."""

    name: str | None
    format: Format | None = Field(description="Of the texts")
    mode: Mode | None = Field(description="How pages are read. browser: slow, for difficult ones")
    preview: PreviewMode | None = Field(description="Where preview images come from")
    languages: list[str] | None = Field(description='Of the pages, such as "de"')
    pages_per_minute: int | None = Field(description="From one website")
    purpose: Purpose | None = Field(
        description="keep: make a source of an order, so that it can be updated. once: make an "
        "order of a source, which is never updated again"
    )
    every: Every | None = Field(description="How often the source is updated by itself")
    at: str | None = Field(description='With every: the time, such as "03:00"')
    day: int | None = Field(description="weekly: 0 (Monday) to 6; monthly and yearly: 1 to 31")
    month: int | None = Field(description="yearly: 1 to 12")


class DraftField(Arguments):
    label_de: str
    label_en: str
    type: DraftType
    several: bool = Field(description="Whether it can have several values")
    required: bool
    instruction: str | None = Field(description="What belongs here, for people and the AI")
    vocabulary: str | None = Field(
        description="With the type vocabulary: the key of one that list_sets has shown"
    )
    page_source: PageSource | None = Field(
        description="What pages say about themselves and belongs here, so that nobody has to ask "
        "an AI: license for the licence of the page, authors for its authors, image for the "
        "address of a preview image, and so on. null: there is nothing like it, as for the "
        "licence of an image"
    )


class DraftSet(Arguments):
    """A card for a new metadata set. The user can change it in the editor afterwards. A list of \
values has to be there already; otherwise take the type text and name the values in the \
instruction."""

    name: str
    fields: list[DraftField] = Field(
        description="At most 15, with short instructions. The user can add more in the editor"
    )


class SuggestReading(Arguments):
    """A card that begins to read the selected pages, with how long it takes and what it costs."""

    what: Literal["new", "update", "update_all"] = Field(
        description="new: those that were not read yet; update: look for new pages first, then "
        "read new and changed ones; update_all: read all again"
    )
    file: ExportFormat | None = Field(
        description="The kind of file that the user has named, made by itself at the end. csv: "
        "a table, as for Excel; json, or jsonl with one line per page: for programs; zip: one text "
        "file per page; text: all texts in one file. null: none was named"
    )


class ListJobs(Arguments):
    """What the harvester is doing now: looking for pages, reading, updating, choosing pages, \
filling fields. Numbered, with how far it is."""

    everywhere: bool = Field(description="For all sources; false: only for that of this chat")


class SuggestStop(Arguments):
    """A card that stops what runs, or pauses it. What was read stays."""

    jobs: list[int] | None = Field(
        description="As list_jobs has shown them; null: all that runs for the source of this chat"
    )
    pause: bool = Field(
        description="Whether it is to go on later. Only reading and an AI can pause"
    )


class ChangedField(Arguments):
    """null leaves something as it is."""

    field: str = Field(description="Its name as it is now, in one of the languages, or its key")
    label_de: str | None
    label_en: str | None
    type: DraftType | None
    several: bool | None
    required: bool | None
    instruction: str | None = Field(description="What belongs here, for people and the AI")
    vocabulary: str | None = Field(description="As in draft_set")
    page_source: PageSource | None = Field(description="As in draft_set")


class SuggestSetChange(Arguments):
    """A card that adds, changes or removes fields of a metadata set that is there. A template \
stays as it is: then the card makes a copy with the changes. Name all changes at once, since a new \
card for the same set takes the place of the one before."""

    set: int = Field(description="As list_sets has shown it")
    name: str | None = Field(description="A new name for it, or for the copy of a template")
    add: list[DraftField] | None
    change: list[ChangedField] | None
    remove: list[str] | None = Field(description="Names or keys of fields")


class SuggestFile(Arguments):
    """A card that makes a file from everything that was read of the source, to be loaded down in \
this chat."""

    format: ExportFormat = Field(
        description="csv: a table, as for Excel; json, or jsonl with one line per page: for "
        "programs; zip: one text file per page; text: all texts in one file"
    )


@dataclass(frozen=True)
class Spec:
    name: str
    model: type[Arguments]

    @property
    def description(self) -> str:
        return " ".join((self.model.__doc__ or "").split())

    @property
    def parameters(self) -> dict[str, Any]:
        return _PARAMETERS[self.name]


SPECS: Final = (
    Spec("show_source", ShowSource),
    Spec("list_sources", ListSources),
    Spec("open_source", OpenSource),
    Spec("list_groups", ListGroups),
    Spec("list_pages", ListPages),
    Spec("read_page", ReadPage),
    Spec("list_sets", ListSets),
    Spec("search_web", SearchWeb),
    Spec("suggest_selection", SuggestSelection),
    Spec("suggest_source", SuggestSource),
    Spec("suggest_metadata", SuggestMetadata),
    Spec("suggest_settings", SuggestSettings),
    Spec("draft_set", DraftSet),
    Spec("suggest_reading", SuggestReading),
    Spec("list_jobs", ListJobs),
    Spec("suggest_stop", SuggestStop),
    Spec("suggest_set_change", SuggestSetChange),
    Spec("suggest_file", SuggestFile),
)
BY_NAME: Final[Mapping[str, Spec]] = {one.name: one for one in SPECS}


def _plain(node: Mapping[str, Any], names: Mapping[str, Any]) -> dict[str, Any]:
    """A schema with only what every server knows: no references, titles, defaults or limits."""
    if "$ref" in node:
        named = names[node["$ref"].rpartition("/")[2]]
        return _plain(named | {"description": node.get("description")}, names)
    found: dict[str, Any] = {}
    if "anyOf" in node:  # here always: something or null
        (one,) = (one for one in node["anyOf"] if one.get("type") != "null")
        found = _plain(one, names)
        found["type"] = [found["type"], "null"]
        if "enum" in found:
            found["enum"] = [*found["enum"], None]
    for name in ("type", "enum", "description"):
        if node.get(name) is not None:
            found[name] = node[name]
    if node.get("type") == "object":
        inner = node.get("properties", {})
        found["properties"] = {name: _plain(one, names) for name, one in inner.items()}
        found |= {"required": list(inner), "additionalProperties": False}
    if "items" in node:
        found["items"] = _plain(node["items"], names)
    return found


def _parameters(model: type[Arguments]) -> dict[str, Any]:
    schema = model.model_json_schema()
    names = schema.get("$defs", {})
    return _plain(schema | {"description": None}, names)


_PARAMETERS: Final = {one.name: _parameters(one.model) for one in SPECS}

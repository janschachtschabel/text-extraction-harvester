"""The formats of an export. Every writer takes the records one by one and keeps none of them, so
that the size of a source does not matter. It does not close the target."""

import codecs
import contextlib
import csv
import gzip
import io
import json
import re
import shutil
import unicodedata
import zipfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from operator import attrgetter
from pathlib import Path
from typing import Any, BinaryIO, Final, Literal

from harvester.metadata.definition import Label
from harvester.metadata.engine import Value
from harvester.records.service import PAGE_FIELDS, PageFields

_BETWEEN: Final = " | "  # the entries of a list in one cell
# A spreadsheet may run such a cell. Some take the full-width signs for the usual ones.
_FORMULA: Final = tuple("=+-@\t\r\uff1d\uff0b\uff0d\uff20")
# JSON allows them within a text, but some programs end a line there.
_LINE_ENDS: Final = {"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"}
_MAX_SLUG: Final = 60
_LETTERS: Final = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


@dataclass(frozen=True)
class ExportOptions:
    content: bool = True  # with the texts
    separator: Literal[";", ","] = ";"  # of a CSV file
    only: Literal["all", "selected"] = "selected"
    # What a CSV file has for a value of a vocabulary. JSON has both.
    vocabulary: Literal["labels", "values"] = "labels"
    language: Literal["de", "en"] = "de"  # of the labels
    origins: bool = True  # with where each value comes from
    # What a CSV file calls the fields: as people do, in the ``language``, or by their keys.
    headings: Literal["names", "keys"] = "names"
    origin_word: str = "Herkunft"  # in the ``language``, for the headings with names
    evidence: bool = False  # with the words of the page that prove a value of the LLM
    evidence_word: str = "Beleg"  # as ``origin_word``
    base_url: str = ""  # of this service, before the address of a preview
    since: str | None = None  # a moment in ISO 8601: only what is new, changed or gone since then
    # Also the pages that are not there any more, with this status; with ``since`` those, too, that
    # were left out ("deselected").
    gone: bool = False
    # With the URIs of what the values stand for: in JSON beside the labels, in a CSV file in a
    # column of their own. Without it a file is as it was before there were any, which the programs
    # at the older stable links count on.
    uris: bool = False
    # Without it nothing says anything about metadata: for a source of which only the texts are
    # wanted. `RecordFiles` sets it.
    metadata: bool = True
    plain: bool = False  # texts without the signs of Markdown
    # Of a CSV file for people: what its columns ("column.url") and the states in them
    # ("status.new", "origin.page") are called. Empty: all columns, as programs know them.
    words: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ExportHead:
    """What is known before the first record. ``fields``: the keys of the metadata, ``columns``:
    those of the uploaded files."""

    source: str
    run: int | None  # the newest one
    set: str | None  # the metadata set of the source, with its version; None: only the texts
    exported_at: datetime
    count: int
    fields: Sequence[str]
    columns: Sequence[str]
    names: Mapping[str, Label] = field(default_factory=dict)  # of the fields, as far as known
    quoted: Collection[str] = ()  # the fields that may have evidence
    since: datetime | None = None  # there is only what has changed since then
    has_title: bool = False  # one of the fields is the title of the page
    with_uris: Collection[str] = ()  # the fields that may have a URI beside their value


@dataclass(frozen=True)
class ExportRecord:
    """A record with the fields and the order of the JSON format; ``imported`` is ``import``
    there. The days are in UTC."""

    url: str
    final_url: str | None
    title: str | None
    status: str
    state: str
    first_seen: str
    last_checked: str
    last_changed: str
    content_format: str
    content: str
    language: str | None
    word_count: int
    metadata_set: str | None  # that the metadata were computed with, if any
    metadata: Mapping[str, Value]
    page: PageFields
    imported: Mapping[str, str]
    preview: Path | None = None  # the file of the screenshot, which only an archive has
    # Exactly, and in no format: when it was read first, and the last change of the page, of its
    # metadata, or that it went, came back, was left out or selected again.
    first_read_at: datetime | None = None
    changed_at: datetime | None = None
    uris: Mapping[str, Any] = field(default_factory=dict)  # `engine.uris_of`


_ALL: Final = tuple(ExportRecord.__dataclass_fields__)
OWN_FIELDS: Final = _ALL[: _ALL.index("metadata")]
_IN_WORDS: Final = ("status", "state")  # they have a few values, which a person need not know
type _Column = tuple[str, Callable[[ExportRecord], Any]]  # the heading, and what is below it
# For `feeds.changes`, which takes files apart that were written here.
STATUS_CELL: Final = OWN_FIELDS.index("status")
DOCUMENT_END: Final = b"\n]}\n"


def _own_fields(options: ExportOptions) -> list[str]:
    left_out = set() if options.content else {"content"}
    left_out |= set() if options.metadata else {"metadata_set"}
    return [name for name in OWN_FIELDS if name not in left_out]


def _as_dict(record: ExportRecord, fields: Iterable[str], options: ExportOptions) -> dict[str, Any]:
    entry = {name: getattr(record, name) for name in fields}
    if not options.metadata:
        return entry | ({"import": record.imported} if record.imported else {})
    values = {key: one for key, one in record.metadata.items() if one.value is not None}
    entry["metadata"] = {key: one.value for key, one in values.items()}
    if options.origins:
        entry["origins"] = {
            key: {"origin": one.origin} | ({"detail": one.detail} if one.detail else {})
            for key, one in values.items()
        }
    if options.evidence:
        quotes = {key: one.evidence for key, one in values.items() if one.evidence}
        entry["evidence"] = quotes
    entry["labels"] = {key: one.shown(options.language) for key, one in values.items() if one.label}
    if options.uris:
        entry["uris"] = {key: one for key, one in record.uris.items() if key in values}
    return entry | {"page": record.page, "import": record.imported}


def _json(value: object) -> bytes:
    text = json.dumps(value, ensure_ascii=False)
    for sign, escape in _LINE_ENDS.items():
        text = text.replace(sign, escape)
    return text.encode("utf-8", "replace")


def moment_text(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def document_start(values: Mapping[str, Any]) -> bytes:
    """The document up to its first record."""
    return _json(values)[:-1] + b', "records": ['


def _write_document(
    records: Iterable[dict[str, Any]], head: ExportHead, target: BinaryIO | gzip.GzipFile
) -> None:
    start = {"source": head.source, "run": head.run} | ({"set": head.set} if head.set else {})
    start |= {"exported_at": moment_text(head.exported_at)}
    start |= {"since": moment_text(head.since)} if head.since else {}
    target.write(document_start(start | {"count": head.count}))
    for number, record in enumerate(records):
        target.write((b",\n" if number else b"\n") + _json(record))
    target.write(DOCUMENT_END)


def write_json(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    fields = _own_fields(options)
    _write_document((_as_dict(record, fields, options) for record in records), head, target)


def write_jsonl(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    fields = _own_fields(options)
    for record in records:
        target.write(_json(_as_dict(record, fields, options)) + b"\n")


def write_csv(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    """For spreadsheets: with a BOM, else Excel reads the umlauts wrong."""
    text = codecs.getwriter("utf-8-sig")(target, "replace")
    table = csv.writer(text, delimiter=options.separator, lineterminator="\r\n")
    columns = _columns_for_people(head, options) if options.words else _columns(head, options)
    table.writerow([_cell(name) for name, _ in columns])
    for record in records:
        table.writerow([_cell(read(record)) for _, read in columns])


def _columns(head: ExportHead, options: ExportOptions) -> list[_Column]:
    fields = _own_fields(options)
    of_page = PAGE_FIELDS if options.metadata else ()
    # The fields have names of the users, so these give way: first to ours, then to each other.
    after = [f"page.{name}" for name in of_page] + [f"import.{one}" for one in head.columns]
    return [
        *((name, attrgetter(name)) for name in fields),
        *_columns_of_fields(head, options, {*fields, *after}),
        *((f"page.{name}", partial(_of_page, name)) for name in of_page),
        *((f"import.{name}", partial(_of_file, name)) for name in head.columns),
    ]


def _columns_for_people(head: ExportHead, options: ExportOptions) -> list[_Column]:
    """What the page is about, then how it was read, in the words of the user interface. What the
    page declares itself is in the fields already."""
    words = options.words
    left_out = {"title"} if head.has_title else set()
    left_out |= set() if options.content else {"content", "content_format"}
    left_out |= set() if options.metadata else {"metadata_set"}
    own: dict[str, _Column] = {
        name: (words.get(f"column.{name}", name), partial(_own_in_words, words, name))
        for name in OWN_FIELDS
        if name not in left_out
    }
    first = [own.pop(name) for name in ("url", "title") if name in own]
    taken = {name for name, _ in (*first, *own.values())}
    fields = _columns_of_fields(head, options, taken)
    of_file: list[_Column] = [
        (_free(f"{name} ({words['import']})", taken, " "), partial(_of_file, name))
        for name in head.columns
    ]
    return [*first, *fields, *of_file, *own.values()]


def _columns_of_fields(
    head: ExportHead, options: ExportOptions, taken: set[str]
) -> Iterator[_Column]:
    if options.headings == "names":
        labels = (head.names.get(key, Label()).get(options.language) or key for key in head.fields)
        names = [_free(" ".join(label.split()), taken, " ") for label in labels]
        uris = [f"{name} (URI)" for name in names]
        origins = [f"{name} ({options.origin_word})" for name in names]
        evidence = [f"{name} ({options.evidence_word})" for name in names]
        between = " "
    else:
        names = [_free(key, taken) for key in head.fields]
        uris = [f"{name}__uri" for name in names]
        origins = [f"{name}__origin" for name in names]
        evidence = [f"{name}__evidence" for name in names]
        between = "_"
    every = zip(head.fields, names, uris, origins, evidence, strict=True)
    for key, name, uri, origin, quote in every:
        yield name, partial(_value, key, options)
        if options.uris and key in head.with_uris:
            yield _free(uri, taken, between), partial(_uri, key)
        if options.origins:
            yield _free(origin, taken, between), partial(_origin, key, options)
        if _is_quoted(key, head, options):
            yield _free(quote, taken, between), partial(_evidence, key)


def _value(key: str, options: ExportOptions, record: ExportRecord) -> Any:
    one = record.metadata.get(key)
    if one is None:
        return None
    return one.shown(options.language) if options.vocabulary == "labels" else one.value


def _uri(key: str, record: ExportRecord) -> Any:
    """Those of several values in the order of the values, with nothing for one without."""
    found = record.uris.get(key)
    return [one or "" for one in found] if isinstance(found, list) else found


def _origin(key: str, options: ExportOptions, record: ExportRecord) -> str | None:
    one = record.metadata.get(key)
    return None if one is None else options.words.get(f"origin.{one.origin}", one.origin)


def _evidence(key: str, record: ExportRecord) -> str | None:
    one = record.metadata.get(key)
    return None if one is None else one.evidence


def _of_page(name: str, record: ExportRecord) -> Any:
    return record.page[name]


def _of_file(name: str, record: ExportRecord) -> str | None:
    return record.imported.get(name)


def _own_in_words(words: Mapping[str, str], name: str, record: ExportRecord) -> Any:
    value = getattr(record, name)
    return words.get(f"{name}.{value}", value) if name in _IN_WORDS else value


def _is_quoted(key: str, head: ExportHead, options: ExportOptions) -> bool:
    return options.evidence and key in head.quoted


def _free(name: str, taken: set[str], between: str = "_") -> str:
    """The name, or with a number if another column has it already."""
    first, number = name, 2
    while name in taken:
        name, number = f"{first}{between}{number}", number + 1
    taken.add(name)
    return name


def _cell(value: Any) -> str | int | float | None:
    if isinstance(value, dict) or (
        isinstance(value, list) and value and isinstance(value[0], dict)
    ):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        value = _BETWEEN.join(map(str, value))
    return (
        f"'{value}" if isinstance(value, str) and value.lstrip("\n").startswith(_FORMULA) else value
    )


def write_zip(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    """One file per page and one per screenshot, and ``metadata.json`` with everything else, or
    ``index.json`` where nobody wants metadata: which file belongs to which page. An
    archive takes one file after the other, so the metadata waits, compressed, until these are
    written."""
    waiting = io.BytesIO()
    rest = "metadata.json" if options.metadata else "index.json"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        with gzip.GzipFile(fileobj=waiting, mode="wb", compresslevel=1) as metadata:
            _write_document(_with_files(records, archive, options), head, metadata)
        waiting.seek(0)
        with (
            gzip.GzipFile(fileobj=waiting) as metadata,
            archive.open(rest, "w", force_zip64=True) as entry,
        ):
            shutil.copyfileobj(metadata, entry)


def write_text(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    """All texts one after the other, each below the address of its page."""
    is_first = True
    for record in records:
        if not record.content:
            continue
        if not is_first:
            rule = "---" if record.content_format == "markdown" else "=" * 72
            target.write(f"\n\n{rule}\n\n".encode())
        target.write(f"{record.url}\n\n{record.content.strip()}".encode("utf-8", "replace"))
        is_first = False
    target.write(b"\n")


def _with_files(
    records: Iterable[ExportRecord], archive: zipfile.ZipFile, options: ExportOptions
) -> Iterator[dict[str, Any]]:
    """The metadata of each record, once its text and its screenshot are in the archive."""
    fields = _own_fields(ExportOptions(content=False))
    images, texts = ("bilder", "texte") if options.language == "de" else ("images", "texts")
    for number, record in enumerate(records, 1):
        entry = _as_dict(record, fields, options)
        name = "-".join(filter(None, (f"{number:04d}", slug(record.title or ""))))
        if record.preview is not None:
            # One that has just been removed or replaced is no reason to give up all.
            with contextlib.suppress(FileNotFoundError):
                archive.write(record.preview, f"{images}/{name}.webp", zipfile.ZIP_STORED)
                entry = {"screenshot_file": f"{images}/{name}.webp"} | entry
        if options.content and (record.content or record.status not in ("gone", "deselected")):
            ending = "md" if record.content_format == "markdown" else "txt"
            entry = {"file": f"{texts}/{name}.{ending}"} | entry
            text = f"{record.url}\n\n{record.content}"
            archive.writestr(entry["file"], text.encode("utf-8", "replace"))
        yield entry


def slug(text: str) -> str:
    """The text as a part of a file name that every system takes; it may be empty."""
    plain = unicodedata.normalize("NFC", text).lower().translate(_LETTERS)
    ascii_only = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")[:_MAX_SLUG].rstrip("-")

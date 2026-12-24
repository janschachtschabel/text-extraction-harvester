"""The formats of an export. Every writer takes the records one by one and keeps none of them, so
that the size of a source does not matter. It does not close the target."""

import codecs
import csv
import gzip
import io
import json
import re
import shutil
import unicodedata
import zipfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, BinaryIO, Final, Literal

from harvester.records.service import PAGE_FIELDS, PageFields

_BETWEEN: Final = " | "  # the entries of a list in one cell
_FORMULA: Final = ("=", "+", "-", "@", "\t", "\r")  # a spreadsheet may run such a cell
# JSON allows them within a text, but some programs end a line there.
_LINE_ENDS: Final = {"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"}
_MAX_SLUG: Final = 60
_LETTERS: Final = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


@dataclass(frozen=True)
class ExportOptions:
    content: bool = True  # with the texts
    separator: Literal[";", ","] = ";"  # of a CSV file
    only: Literal["all", "selected"] = "selected"


@dataclass(frozen=True)
class ExportHead:
    """What is known before the first record. ``columns``: those of the uploaded files."""

    source: str
    run: int | None  # the newest one
    exported_at: datetime
    count: int
    columns: Sequence[str]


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
    page: PageFields
    imported: Mapping[str, str]


_OWN: Final = tuple(ExportRecord.__dataclass_fields__)[:-2]  # without `page` and `imported`


def _own_fields(options: ExportOptions) -> list[str]:
    return [name for name in _OWN if options.content or name != "content"]


def _as_dict(record: ExportRecord, fields: Iterable[str]) -> dict[str, Any]:
    own = {name: getattr(record, name) for name in fields}
    return own | {"page": record.page, "import": record.imported}


def _json(value: object) -> bytes:
    text = json.dumps(value, ensure_ascii=False)
    for sign, escape in _LINE_ENDS.items():
        text = text.replace(sign, escape)
    return text.encode("utf-8", "replace")


def _write_document(
    records: Iterable[dict[str, Any]], head: ExportHead, target: BinaryIO | gzip.GzipFile
) -> None:
    exported_at = f"{head.exported_at:%Y-%m-%dT%H:%M:%SZ}"
    start = {"source": head.source, "run": head.run, "exported_at": exported_at}
    target.write(_json(start | {"count": head.count})[:-1] + b', "records": [')
    for number, record in enumerate(records):
        target.write((b",\n" if number else b"\n") + _json(record))
    target.write(b"\n]}\n")


def write_json(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    fields = _own_fields(options)
    _write_document((_as_dict(record, fields) for record in records), head, target)


def write_jsonl(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    fields = _own_fields(options)
    for record in records:
        target.write(_json(_as_dict(record, fields)) + b"\n")


def write_csv(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    """For spreadsheets: with a BOM, else Excel reads the umlauts wrong."""
    text = codecs.getwriter("utf-8-sig")(target, "replace")
    table = csv.writer(text, delimiter=options.separator, lineterminator="\r\n")
    fields = _own_fields(options)
    table.writerow(
        fields
        + [f"page.{name}" for name in PAGE_FIELDS]
        + [f"import.{column}" for column in head.columns]
    )
    for record in records:
        values = [getattr(record, name) for name in fields]
        values += [record.page[name] for name in PAGE_FIELDS]
        values += [record.imported.get(column) for column in head.columns]
        table.writerow([_cell(value) for value in values])


def _cell(value: str | int | list[str] | None) -> str | int | None:
    if isinstance(value, list):
        value = _BETWEEN.join(value)
    return f"'{value}" if isinstance(value, str) and value.startswith(_FORMULA) else value


def write_zip(
    records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions
) -> None:
    """One file per page, and ``metadata.json`` with everything else. An archive takes one file
    after the other, so the metadata waits, compressed, until the texts are written."""
    waiting = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        with gzip.GzipFile(fileobj=waiting, mode="wb", compresslevel=1) as metadata:
            _write_document(_with_files(records, archive, options), head, metadata)
        waiting.seek(0)
        with (
            gzip.GzipFile(fileobj=waiting) as metadata,
            archive.open("metadata.json", "w", force_zip64=True) as entry,
        ):
            shutil.copyfileobj(metadata, entry)


def _with_files(
    records: Iterable[ExportRecord], archive: zipfile.ZipFile, options: ExportOptions
) -> Iterator[dict[str, Any]]:
    """The metadata of each record, once its text is in the archive."""
    fields = _own_fields(ExportOptions(content=False))
    for number, record in enumerate(records, 1):
        entry = _as_dict(record, fields)
        if options.content:
            name = "-".join(filter(None, (f"{number:04d}", slug(record.title or ""))))
            ending = "md" if record.content_format == "markdown" else "txt"
            entry = {"file": f"texte/{name}.{ending}"} | entry
            text = f"{record.url}\n\n{record.content}"
            archive.writestr(entry["file"], text.encode("utf-8", "replace"))
        yield entry


def slug(text: str) -> str:
    """The text as a part of a file name that every system takes; it may be empty."""
    plain = unicodedata.normalize("NFC", text).lower().translate(_LETTERS)
    ascii_only = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")[:_MAX_SLUG].rstrip("-")

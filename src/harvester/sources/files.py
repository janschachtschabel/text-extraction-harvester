"""Tables from uploaded files. Whatever a file holds is foreign: it is only read, no formula or
macro is run, and every bound has an error of its own instead of a silent cut."""

import csv
import io
import json
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from itertools import islice
from pathlib import PurePath
from typing import Any, Final, Literal

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from harvester.sources.service import FoundPage
from harvester.sources.urls import clean_url

type FileProblem = Literal[
    "too_large",
    "too_many_rows",
    "too_many_columns",
    "cell_too_long",
    "unknown_format",
    "unreadable",
    "no_rows",
]

MAX_BYTES: Final = 20_000_000
MAX_UNPACKED_BYTES: Final = 200_000_000  # of an XLSX file, which is a ZIP archive
MAX_ROWS: Final = 100_000
MAX_COLUMNS: Final = 50
MAX_CELL: Final = 2000
_EXCEL_ROWS: Final = 1_048_576  # of a sheet; a row number beyond it is made up
_SEPARATORS: Final = ",;\t|"
_SAMPLE: Final = 200  # rows that show which column has what
_URL_NAMES: Final = frozenset(
    {"url", "link", "adresse", "address", "href", "loc", "website", "webseite", "uri"}
)
_TITLE_NAMES: Final = frozenset({"title", "titel", "name", "überschrift", "headline"})


class FileError(Exception):
    """A file that cannot be taken; ``code`` says why."""

    def __init__(self, code: FileProblem) -> None:
        super().__init__(code)
        self.code: FileProblem = code


@dataclass(frozen=True)
class Table:
    columns: list[str]  # all different; in a file without a header row A, B, C
    rows: list[list[str]]  # without the header and without blank ones, all of the same length
    url_column: int | None  # what the columns seem to be
    title_column: int | None


def read_table(name: str, content: bytes) -> Table:
    """Read an uploaded file; the ending of its ``name`` tells the format."""
    if len(content) > MAX_BYTES:
        raise FileError("too_large")
    read = _READERS.get(PurePath(name).suffix.lower())
    if read is None:
        raise FileError("unknown_format")
    try:
        return read(content)
    except FileError:
        raise
    except Exception:  # whatever the parsers say about a broken file
        # `from None`: their errors repeat what is in the file.
        raise FileError("unreadable") from None


def found_pages(
    table: Table, url_column: int, title_column: int | None, keep: Sequence[int]
) -> tuple[list[FoundPage], list[int]]:
    """The pages in a table, and the numbers of the rows without a usable address: 1 is the first
    of ``table.rows``. The columns ``keep`` stay with the page."""
    pages: list[FoundPage] = []
    without: list[int] = []
    for number, row in enumerate(table.rows, 1):
        url = clean_url(row[url_column])
        if url is None:
            without.append(number)
            continue
        title = None if title_column is None else row[title_column]
        extra = {table.columns[index]: row[index] for index in keep if row[index]}
        pages.append(FoundPage(url, "file", title, extra=extra))
    return pages, without


# From rows to a table


def _filled(rows: Iterable[Sequence[str]]) -> list[list[str]]:
    """The rows that are not blank, within the bounds."""
    kept: list[list[str]] = []
    for row in rows:
        cells = [cell.strip() for cell in row]
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if len(cells) > MAX_COLUMNS:
            raise FileError("too_many_columns")
        if any(len(cell) > MAX_CELL for cell in cells):
            raise FileError("cell_too_long")
        if len(kept) > MAX_ROWS:  # one more than allowed, which may be the header
            raise FileError("too_many_rows")
        kept.append(cells)
    return kept


def _table(rows: Iterable[Sequence[str]], columns: Sequence[str] | None = None) -> Table:
    """``columns``: the names, where the format has them; else the first row may be a header."""
    kept = _filled(rows)
    width = max(map(len, [*kept, columns or []]), default=0)
    for row in kept:
        row += [""] * (width - len(row))
    if columns is None:
        columns = kept.pop(0) if _has_header(kept) else []
    if any(len(name) > MAX_CELL for name in columns):
        raise FileError("cell_too_long")
    if len(kept) > MAX_ROWS:
        raise FileError("too_many_rows")
    if not kept:
        raise FileError("no_rows")
    names = _names(columns, width)
    hints = [name.rpartition(":")[2].strip().casefold() for name in names]
    title = next((index for index, hint in enumerate(hints) if hint in _TITLE_NAMES), None)
    return Table(names, kept, _url_column(kept, hints), title)


def _has_header(rows: Sequence[Sequence[str]]) -> bool:
    """A header names the columns, so none of its cells is an address. One like ``dc.title``
    looks like a host name; it counts as one only above another."""
    if not rows:
        return False
    for index, cell in enumerate(rows[0]):
        under = rows[1][index] if len(rows) > 1 else cell
        if clean_url(cell) and ("://" in cell or ("://" not in under and clean_url(under))):
            return False
    return True


def _names(columns: Sequence[str], width: int) -> list[str]:
    names: list[str] = []
    for index in range(width):
        name = columns[index].strip() if index < len(columns) else ""
        name = first = name or get_column_letter(index + 1)
        number = 2
        while name in names:
            name, number = f"{first} ({number})", number + 1
        names.append(name)
    return names


def _url_column(rows: Sequence[Sequence[str]], hints: Sequence[str]) -> int | None:
    """The column where most cells are addresses. Whole ones count more than bare host names, and
    of two such columns the one with a fitting name wins, else the first."""
    best: tuple[int, bool, int] | None = None
    for index, hint in enumerate(hints):
        cells = [row[index] for row in rows[:_SAMPLE] if row[index]]
        good = [cell for cell in cells if clean_url(cell)]
        if not good or len(good) * 2 < len(cells):
            continue
        points = len(good) + sum("://" in cell for cell in good)
        candidate = (points, hint in _URL_NAMES, -index)
        best = candidate if best is None else max(best, candidate)
    return None if best is None else -best[2]


# The formats


def _text(content: bytes) -> str:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252")
    if "\0" in text:  # UTF-16, or no text at all
        raise FileError("unreadable")
    return text


def _csv(content: bytes) -> Table:
    text = _text(content)
    return _table(csv.reader(io.StringIO(text, newline=""), delimiter=_separator(text)))


def _separator(text: str) -> str:
    """The one that cuts most of the first rows into the same number of cells."""

    def fit(separator: str) -> tuple[float, int]:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
        try:
            widths = Counter(len(row) for row in islice(filter(None, reader), 50))
        except csv.Error:
            return 0, 0
        width, count = widths.most_common(1)[0] if widths else (0, 0)
        return (count / widths.total(), width) if width > 1 else (0, 0)

    return max(_SEPARATORS, key=fit)


def _tsv(content: bytes) -> Table:
    return _table(csv.reader(io.StringIO(_text(content), newline=""), delimiter="\t"))


def _txt(content: bytes) -> Table:
    return _table(([line] for line in _text(content).splitlines()), ["url"])


def _json(content: bytes) -> Table:
    data = json.loads(_text(content))
    if isinstance(data, dict):
        lists = [one for one in data.values() if _is_list_of_entries(one)]
        if len(lists) != 1:
            raise FileError("unreadable")
        (data,) = lists
    if not isinstance(data, list):
        raise FileError("unreadable")
    return _entries(data)


def _is_list_of_entries(value: object) -> bool:
    return (
        isinstance(value, list)
        and value != []
        and all(isinstance(one, str | dict) for one in value)
    )


def _jsonl(content: bytes) -> Table:
    # Not `splitlines`, which also cuts at characters that JSON allows within a text.
    lines = _text(content).split("\n")
    return _entries([json.loads(line) for line in lines if line.strip()])


def _entries(entries: list[Any]) -> Table:
    if len(entries) > MAX_ROWS:
        raise FileError("too_many_rows")
    if all(isinstance(entry, str) for entry in entries):
        return _table(([entry] for entry in entries), ["url"])
    columns: dict[str, None] = {}  # in the order in which they appear
    for entry in entries:
        if not isinstance(entry, dict):
            raise FileError("unreadable")
        columns |= dict.fromkeys(entry)
        if len(columns) > MAX_COLUMNS:
            raise FileError("too_many_columns")
    rows = ([_cell(entry.get(column)) for column in columns] for entry in entries)
    return _table(rows, list(columns))


def _cell(value: object) -> str:
    match value:
        case None:
            return ""
        case str():
            return value
        case bool():
            return "true" if value else "false"
        case datetime() if value.time() == time():
            return value.date().isoformat()
        case datetime():
            return value.isoformat(" ")
        case float() if value.is_integer():
            return str(int(value))
        case list() | dict():
            return json.dumps(value, ensure_ascii=False)
        case _:
            return str(value)


def _xlsx(content: bytes) -> Table:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        # The sizes that the archive names are true: `zipfile` reads no more than that.
        if sum(one.file_size for one in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise FileError("too_large")
    # openpyxl uses defusedxml. `data_only`: the results that Excel has stored for the formulas.
    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            sheet.reset_dimensions()  # some programs write wrong ones
            try:
                return _table(_sheet_rows(sheet.iter_rows(values_only=True)))
            except FileError as error:
                if error.code != "no_rows":
                    raise
    finally:
        book.close()
    raise FileError("no_rows")


def _sheet_rows(rows: Iterable[Sequence[object]]) -> Iterator[list[str]]:
    for number, row in enumerate(rows):
        if number >= _EXCEL_ROWS:
            raise FileError("unreadable")
        yield [_cell(value) for value in row]


_READERS: Final[dict[str, Callable[[bytes], Table]]] = {
    ".csv": _csv,
    ".tsv": _tsv,
    ".txt": _txt,
    ".json": _json,
    ".jsonl": _jsonl,
    ".ndjson": _jsonl,
    ".xlsx": _xlsx,
    ".xlsm": _xlsx,
}

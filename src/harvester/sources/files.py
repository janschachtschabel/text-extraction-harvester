"""Tables from uploaded files. Whatever a file holds is foreign: it is only read, no formula or
macro is run, and every bound has an error of its own instead of a silent cut."""

import csv
import io
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from itertools import islice
from pathlib import PurePath
from typing import Any, Final

from openpyxl.utils import get_column_letter

from harvester.sources import xlsx
from harvester.sources.errors import FileError
from harvester.sources.service import FoundPage
from harvester.sources.urls import clean_url

MAX_BYTES: Final = 20_000_000
MAX_ROWS: Final = 100_000
MAX_COLUMNS: Final = 50
MAX_CELL: Final = 2000
# Lists and objects in a JSON file. They take 30 times the memory that they take in the file.
MAX_NESTED: Final = 500_000
_MAX_LINE: Final = 1_000_000  # characters; a line with 50 full cells has 100,000
_SEPARATORS: Final = ",;\t|"
_SEPARATOR_LINE: Final = re.compile(r"sep=([^\"\r\n])\r?\n", re.IGNORECASE)
_SAMPLE: Final = 200  # rows that show which column has what
_URL_NAMES: Final = frozenset(
    {"url", "link", "adresse", "address", "href", "loc", "website", "webseite", "uri"}
)
_TITLE_NAMES: Final = frozenset({"title", "titel", "name", "überschrift", "headline"})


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


def read_pasted(text: str) -> Table:
    """Read what somebody has put into a text field: an address in every line, or cells that were
    copied from a spreadsheet."""
    # A tab is in no address. A semicolon may be in any of them, so it separates cells only if a
    # line with one is no address as a whole.
    is_table = "\t" in text or any(
        ";" in line and clean_url(line) is None for line in text.splitlines()
    )
    return read_table("pasted.csv" if is_table else "pasted.txt", text.encode("utf-8", "replace"))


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
    url = _url_column(kept, hints)
    titles = (index for index, hint in enumerate(hints) if hint in _TITLE_NAMES and index != url)
    return Table(names, kept, url, next(titles, None))


def _has_header(rows: Sequence[Sequence[str]]) -> bool:
    """A header names the columns, so none of its cells is an address. One like ``dc.title``
    looks like a host name; it counts as one only above another, or with ``www.`` or a path."""
    if not rows:
        return False
    for index, cell in enumerate(rows[0]):
        under = rows[1][index] if len(rows) > 1 else cell
        plain = "/" in cell or cell.lower().startswith("www.")
        if clean_url(cell) and (plain or ("://" not in under and clean_url(under))):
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


def _lines(text: str) -> Iterator[str]:
    """One by one: a list of all of them would take many times the memory of the text."""
    return iter(io.StringIO(text, newline=""))


def _text_of_table(content: bytes) -> str:
    """Without a line that would become a row of a million cells."""
    text = _text(content)
    longest = next((line for line in _lines(text) if len(line) > _MAX_LINE), None)
    if longest is not None:
        cuts = max(map(longest.count, _SEPARATORS))
        raise FileError("too_many_columns" if cuts >= MAX_COLUMNS else "cell_too_long")
    return text


def _csv(content: bytes) -> Table:
    text = _text_of_table(content)
    named = _SEPARATOR_LINE.match(text)
    if named:  # for Excel, which does not show this line
        text = text[named.end() :]
    separator = named[1] if named else _separator(text)
    return _table(csv.reader(io.StringIO(text, newline=""), delimiter=separator))


def _separator(text: str) -> str:
    """The one that cuts most of the first rows into the same number of cells; of two such ones
    that which gives a column of addresses."""
    lines = [line.strip() for line in islice(filter(str.strip, io.StringIO(text)), 50)]

    def fit(separator: str) -> tuple[float, bool, int]:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
        try:
            rows = list(islice(filter(None, reader), 50))
        except csv.Error:
            return 0, False, 0
        widths = Counter(map(len, rows))
        width, count = widths.most_common(1)[0] if widths else (0, 0)
        if width < 2 or _cuts_addresses(lines, separator):
            return 0, False, 0
        if width > MAX_COLUMNS:  # refused later; to look into a million of them takes minutes
            return count / widths.total(), False, width
        rows = [row for row in rows if len(row) == width]
        return count / widths.total(), _url_column(rows, [""] * width) is not None, width

    best = max(_SEPARATORS, key=fit)
    return best if fit(best)[0] else "\t"  # one column; a tab is in no address


def _cuts_addresses(lines: Sequence[str], separator: str) -> bool:
    """Whether this character is a part of the addresses in a file with one column. If the first
    line has it, too, no header tells: then only a comma counts, which is usual in addresses, and
    only in lines that look like nothing else."""
    having = [line for line in lines if separator in line]
    if not having or (separator in lines[0] and separator != ","):
        return False
    whole = [clean_url(line) is not None for line in having]
    if separator in lines[0]:
        whole = [
            one and "://" in line and " " not in line
            for one, line in zip(whole, having, strict=True)
        ]
    return whole[0] and sum(whole) * 2 > len(whole)


def _tsv(content: bytes) -> Table:
    return _table(csv.reader(_lines(_text_of_table(content)), delimiter="\t"))


def _txt(content: bytes) -> Table:
    # `splitlines` knows more ends of a line than files have.
    lines = (one for line in _lines(_text(content)) for one in line.splitlines())
    return _table(([line] for line in lines), ["url"])


def _json_text(content: bytes) -> str:
    text = _text(content)
    if text.count("{") + text.count("[") > MAX_NESTED:
        raise FileError("too_nested")
    return text


def _json(content: bytes) -> Table:
    data = json.loads(_json_text(content))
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
    entries: list[Any] = []
    for line in io.StringIO(_json_text(content), newline="\n"):
        if line.strip():
            entries.append(json.loads(line))
            if len(entries) > MAX_ROWS:
                raise FileError("too_many_rows")
    return _entries(entries)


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
    book = xlsx.Workbook(content, max_columns=MAX_COLUMNS, max_cell=MAX_CELL)
    for rows in book.sheets():
        try:
            return _table([_cell(value) for value in row] for row in rows)
        except FileError as error:
            if error.code != "no_rows":
                raise
    raise FileError("no_rows")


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

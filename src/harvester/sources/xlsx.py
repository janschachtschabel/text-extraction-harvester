"""The cells of an Excel file.

An XLSX file is an archive of XML parts, and a small one can unpack to hundreds of megabytes of
tags. openpyxl builds an object for every one of them, wherever it is. So this reads only the
parts that hold values, as a stream and without a tree, and bounds the bytes, cells, characters
and seconds. It takes no formulas, only the results that Excel has stored for them.
"""

import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from io import BytesIO
from posixpath import join, normpath
from typing import Final, NamedTuple
from zipfile import ZipFile

from defusedxml.ElementTree import XMLParser
from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, from_excel, from_ISO8601

from harvester.sources.errors import FileError

MAX_UNPACKED_BYTES: Final = 200_000_000  # of all parts together
MAX_STRINGS_BYTES: Final = 100_000_000  # of the texts that the cells share
MAX_PART_BYTES: Final = 10_000_000  # of the styles and the lists of parts
MAX_CELLS: Final = 2_000_000  # with a value, and as many shared texts
MAX_TEXT: Final = 50_000_000  # characters of all cells: one shared text can fill many
MAX_PIECE: Final = 5_000_000  # bytes without an end, such as one attribute; the parser keeps them
MAX_SECONDS: Final = 30  # a file with 1,000,000 cells takes some seconds
_READ: Final = 65_536
_MAX_DEPTH: Final = 100  # of elements within others; the parts that count have less than 10
_MAX_FORMAT: Final = 255  # characters of a number format, as in Excel
_LONGEST_TEXT: Final = 1_000_000  # characters that are kept of one; a cell of Excel has 32,767
_NUMBER: Final = re.compile(r"[0-9]{1,7}")
_CELL: Final = re.compile(r"[A-Z]{1,3}([0-9]{1,7})")
_ESCAPE: Final = re.compile(r"_x(00[0-9A-Fa-f]{2})_")  # how a control character is written

# The name of an element without its namespace; its attributes at the start, its text at the end.
type _Event = tuple[str, Mapping[str, str] | None, str]


class _Events:
    """The target of the parser: keeps what has happened since it was last asked."""

    def __init__(self) -> None:
        self.new: list[_Event] = []
        self.is_moving = False  # whether the parser has said anything since that was unset
        self._text: list[str] = []
        self._length = 0
        self._depth = 0

    def start(self, tag: str, attributes: Mapping[str, str]) -> None:
        self.is_moving = True
        self._depth += 1
        if self._depth > _MAX_DEPTH:  # the parser remembers every open element
            raise FileError("unreadable")
        self._text, self._length = [], 0
        self.new.append((tag.rpartition("}")[2], attributes, ""))

    def end(self, tag: str) -> None:
        self.is_moving = True
        self._depth -= 1
        self.new.append((tag.rpartition("}")[2], None, "".join(self._text)))
        self._text, self._length = [], 0

    def data(self, text: str) -> None:
        self.is_moving = True
        if self._length < _LONGEST_TEXT:  # what is left is still too long for a cell
            self._text.append(text)
            self._length += len(text)

    def close(self) -> None:
        """Nothing is left to do."""


class Sheet(NamedTuple):
    rows: Iterator[tuple[int, list[object]]]  # those with a value, and their numbers from 1
    links: Mapping[tuple[int, int], str]  # by the number of the row and the column, from 0


@dataclass
class _Sheet:
    path: str
    visible: bool


@dataclass
class _Styles:
    dates: set[int] = field(default_factory=set)  # the numbers of the styles for dates and times
    spans: set[int] = field(default_factory=set)  # and for lengths of time


class Workbook:
    """A file that is open for reading. The bounds are for all that is read of it together; what
    is broken raises any exception."""

    def __init__(self, content: bytes, *, max_columns: int, max_cell: int) -> None:
        self._archive = ZipFile(BytesIO(content))
        # The sizes that the archive names are true: `zipfile` reads no more than that.
        if sum(one.file_size for one in self._archive.infolist()) > MAX_UNPACKED_BYTES:
            raise FileError("too_large")
        self._until = time.monotonic() + MAX_SECONDS
        self._max_columns = max_columns
        self._max_cell = max_cell
        self._cells = self._characters = 0

        book = next(path for kind, path in self._related("").values() if kind == "officeDocument")
        parts = self._related(book)
        self._epoch = WINDOWS_EPOCH
        self._sheets: list[_Sheet] = []
        for name, attributes, _ in self._events(book):
            if attributes is None:
                continue
            if name == "workbookPr" and attributes.get("date1904") in ("1", "true"):
                self._epoch = MAC_EPOCH
            elif name == "sheet":
                part = next(value for key, value in attributes.items() if key.endswith("}id"))
                kind, path = parts[part]
                if kind == "worksheet":  # and not a chart
                    visible = attributes.get("state", "visible") == "visible"
                    self._sheets.append(_Sheet(path, visible))
        paths = dict(parts.values())
        self._styles = self._read_styles(paths["styles"]) if "styles" in paths else _Styles()
        self._strings = (
            self._read_strings(paths["sharedStrings"]) if "sharedStrings" in paths else []
        )

    def sheets(self) -> Iterator[Sheet]:
        """Every visible sheet. A cell without a value is None."""
        return (
            Sheet(self._rows(sheet.path), self._links(sheet.path))
            for sheet in self._sheets
            if sheet.visible
        )

    def _events(self, path: str, most: int = MAX_PART_BYTES) -> Iterator[_Event]:
        if self._archive.getinfo(path).file_size > most:
            raise FileError("too_large")
        events = _Events()
        parser = XMLParser(target=events)
        still = 0  # bytes since the parser has said something
        with self._archive.open(path) as part:
            while data := part.read(_READ):
                if time.monotonic() > self._until:
                    raise FileError("takes_too_long")
                events.is_moving = False
                parser.feed(data)
                still = 0 if events.is_moving else still + len(data)
                if still > MAX_PIECE:
                    raise FileError("unreadable")
                yield from events.new
                events.new.clear()
        parser.close()

    def _links(self, path: str) -> dict[tuple[int, int], str]:
        """Where the cells of a sheet lead to outside of the file. They stand behind the rows, so
        this goes through the sheet once more, but only if it has any."""
        folder, _, name = path.rpartition("/")
        relations = join(folder, "_rels", f"{name}.rels")
        if relations not in self._archive.namelist():
            return {}
        targets = {
            attributes["Id"]: attributes.get("Target", "")
            for _, attributes, _ in self._events(relations, MAX_STRINGS_BYTES)
            if attributes
            and attributes.get("TargetMode") == "External"
            and "Id" in attributes
            and len(attributes.get("Target", "")) <= self._max_cell
        }
        links: dict[tuple[int, int], str] = {}
        if not targets:
            return links
        for name, attributes, _ in self._events(path, MAX_UNPACKED_BYTES):
            if name != "hyperlink" or not attributes:
                continue
            part = next((value for key, value in attributes.items() if key.endswith("}id")), "")
            place = _CELL.fullmatch(attributes.get("ref", "").partition(":")[0])
            if place is not None and part in targets:
                links[int(place[1]), _column(place[0])] = targets[part]
        return links

    def _related(self, path: str) -> dict[str, tuple[str, str]]:
        """Kind and path of the parts that the one at ``path`` refers to, by their id."""
        folder, _, name = path.rpartition("/")
        related = {}
        for _, attributes, _ in self._events(join(folder, "_rels", f"{name}.rels")):
            if attributes and attributes.get("TargetMode") != "External" and "Id" in attributes:
                target = normpath(join("/", folder, attributes["Target"])).lstrip("/")
                related[attributes["Id"]] = attributes["Type"].rpartition("/")[2], target
        return related

    def _read_styles(self, path: str) -> _Styles:
        formats = dict(BUILTIN_FORMATS)
        styles, number, inside = _Styles(), 0, False
        for name, attributes, _ in self._events(path):
            if name == "cellXfs":
                inside = attributes is not None
            elif attributes is None:
                continue
            elif name == "numFmt":
                formats[int(attributes["numFmtId"])] = attributes["formatCode"][:_MAX_FORMAT]
            elif name == "xf" and inside:
                code = formats.get(int(attributes.get("numFmtId", 0)))
                if is_date_format(code):
                    styles.dates.add(number)
                if is_timedelta_format(code):
                    styles.spans.add(number)
                number += 1
        return styles

    def _read_strings(self, path: str) -> list[str]:
        strings: list[str] = []
        texts: list[str] = []
        for name, attributes, text in self._events(path, MAX_STRINGS_BYTES):
            if attributes is not None:
                continue
            if name == "t":
                texts.append(text)
            elif name == "rPh":  # how the text is pronounced
                texts.pop()
            elif name == "si":
                if len(strings) >= MAX_CELLS:
                    raise FileError("too_many_cells")
                strings.append(self._text(texts))
                texts = []
        return strings

    def _text(self, texts: list[str]) -> str:
        text = _ESCAPE.sub(lambda found: chr(int(found[1], 16)), "".join(texts)).strip()
        # One that is too long matters only if a cell has it.
        return text if len(text) <= self._max_cell else "x" * (self._max_cell + 1)

    def _rows(self, path: str) -> Iterator[tuple[int, list[object]]]:
        row: dict[int, object] = {}
        number = 0
        column = -1
        cell: Mapping[str, str] = {}
        value = ""
        texts: list[str] = []
        for name, attributes, text in self._events(path, MAX_UNPACKED_BYTES):
            if attributes is not None:
                if name == "c":
                    cell, value, texts = attributes, "", []
                    column = _column(cell["r"]) if "r" in cell else column + 1
                elif name == "row":
                    row, column = {}, -1
                    named = attributes.get("r", "")
                    number = int(named) if _NUMBER.fullmatch(named) else number + 1
            elif name == "v":
                value = text
            elif name == "t":
                texts.append(text)
            elif name == "rPh":
                texts.pop()
            elif name == "c":
                found = self._text(texts) if texts else self._value(cell, value)
                if found is None or found == "":
                    continue
                self._cells += 1
                self._characters += len(found) if isinstance(found, str) else 0
                if self._cells > MAX_CELLS:
                    raise FileError("too_many_cells")
                if self._characters > MAX_TEXT:
                    raise FileError("too_large")
                if column >= self._max_columns:
                    raise FileError("too_many_columns")
                row[column] = found
            elif name == "row" and row:
                yield number, [row.get(index) for index in range(max(row) + 1)]
                row = {}
            elif name == "sheetData":
                return

    def _value(self, cell: Mapping[str, str], value: str) -> object:
        if not value:
            return None
        match cell.get("t", "n"):
            case "s":
                return self._strings[int(value)]
            case "b":
                return value.strip() != "0"
            case "d":
                return from_ISO8601(value)  # type: ignore[no-untyped-call]
            case "n":
                return self._number(value, int(cell.get("s", 0)))
            case _:  # the result of a formula, or an error such as #N/A
                return self._text([value])

    def _number(self, value: str, style: int) -> object:
        number = float(value) if set(value) & set(".eE") else int(value)
        if style not in self._styles.dates:
            return number
        try:
            return from_excel(number, self._epoch, timedelta=style in self._styles.spans)
        except (OverflowError, ValueError):  # as Excel shows it
            return "#VALUE!"


def _column(reference: str) -> int:
    """From 0, for a reference such as ``AB12``."""
    number = 0
    for letter in reference.rstrip("0123456789")[:4]:  # Excel has at most three
        number = number * 26 + "ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(letter) + 1
    if not number:
        raise ValueError("a cell without a column")
    return number - 1

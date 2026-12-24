"""Uploaded files, good and bad ones."""

import io
import json
import time
import zipfile
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import pytest
from openpyxl import Workbook

from harvester.sources import files
from harvester.sources.files import FileError, Table, found_pages, read_table
from harvester.sources.service import FoundPage

A, B = "https://example.org/a", "https://example.org/b"
ENTRIES = [{"Titel": "Eins", "URL": A}, {"URL": B, "Titel": "Zwei"}]


def xlsx(*sheets: Sequence[Sequence[Any]], hidden: Sequence[int] = ()) -> bytes:
    book = Workbook()
    book.remove(book.worksheets[0])
    for number, rows in enumerate(sheets):
        sheet = book.create_sheet(f"S{number}")
        sheet.sheet_state = "hidden" if number in hidden else "visible"
        for row in rows:
            sheet.append(row)
    target = io.BytesIO()
    book.save(target)
    return target.getvalue()


def changed(content: bytes, part: str, new: bytes) -> bytes:
    """An XLSX file with other bytes in one of its parts."""
    target = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(target, "w") as archive:
        for name in {*old.namelist(), part}:
            archive.writestr(name, new if name == part else old.read(name))
    return target.getvalue()


def problem(name: str, content: bytes) -> str:
    with pytest.raises(FileError) as caught:
        read_table(name, content)
    return caught.value.code


# The formats


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.csv", f"Titel,URL\nEins,{A}\nZwei,{B}\n".encode()),
        ("A.CSV", f"Titel;URL\r\nEins;{A}\r\nZwei;{B}\r\n".encode("utf-8-sig")),
        ("a.csv", f"Titel\tURL\nEins\t{A}\nZwei\t{B}".encode()),
        ("a.csv", f'"Titel"|"URL"\n"Eins"|"{A}"\n\n| \n"Zwei"|"{B}"||'.encode()),
        ("a.tsv", f"Titel\tURL\nEins\t{A}\nZwei\t{B}\n".encode()),
        ("a.json", json.dumps(ENTRIES).encode()),
        ("a.json", json.dumps({"n": 2, "none": [], "m": [1], "items": ENTRIES}).encode()),
        ("a.jsonl", "\n\n".join(json.dumps(entry) for entry in ENTRIES).encode() + b"\r\n"),
        ("a.xlsx", xlsx([], [["Titel", "URL"], ["Eins", A], [], [None, " "], ["Zwei", B, None]])),
    ],
)
def test_every_format_gives_the_same_table(name: str, content: bytes) -> None:
    assert read_table(name, content) == Table(
        columns=["Titel", "URL"], rows=[["Eins", A], ["Zwei", B]], url_column=1, title_column=0
    )


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.txt", f"{A}\r\n\r\n  {B}  \n".encode("utf-8-sig")),
        ("a.json", json.dumps([A, B]).encode()),
        ("a.jsonl", f'"{A}"\n"{B}"'.encode()),
    ],
)
def test_a_list_of_addresses(name: str, content: bytes) -> None:
    assert read_table(name, content) == Table(["url"], [[A], [B]], 0, None)


def test_a_file_from_excel() -> None:
    text = (
        'Fach;Link;Überschrift\r\nPhysik;www.example.org/a;"Größe;\r\n""Maß"""\r\n'
        ";;\r\nMathe;example.org/b;\r\n"
    )
    for encoding in ("cp1252", "utf-8-sig"):
        table = read_table("Mappe1.csv", text.encode(encoding))
        assert table.columns == ["Fach", "Link", "Überschrift"]
        assert table.rows == [
            ["Physik", "www.example.org/a", 'Größe;\r\n"Maß"'],
            ["Mathe", "example.org/b", ""],
        ]
        assert (table.url_column, table.title_column) == (1, 2)


def test_a_file_without_a_header() -> None:
    table = read_table("a.csv", f"1,{A}\n2,{B}\n".encode())
    assert (table.columns, len(table.rows), table.url_column) == (["A", "B"], 2, 1)
    one = read_table("a.csv", b"example.org\n")
    assert (one.columns, one.rows) == (["A"], [["example.org"]])


def test_header_names_that_look_like_hosts() -> None:
    table = read_table("a.csv", f"dc.title,dc.identifier\nEins,{A}\nZwei,{B}\n".encode())
    assert table.columns == ["dc.title", "dc.identifier"]
    assert table.url_column == 1


def test_names_of_columns_are_different() -> None:
    table = read_table("a.csv", b"x,x,,x (2)\n1,2,3,4\n1,2,3,4,5\n")
    assert table.columns == ["x", "x (2)", "C", "x (2) (2)", "E"]
    assert table.rows[0] == ["1", "2", "3", "4", ""]
    assert table.url_column is None


@pytest.mark.parametrize(
    ("rows", "column"),
    [
        (["name,url", f"example.org,{A}", f"example.com,{B}"], 1),  # whole addresses first
        (["bild,url", f"{A}.png,{A}", f"{B}.png,{B}"], 1),  # then the name
        (["eins,zwei", f"{A},{A}", f"{B},{B}"], 0),
        (["quelle,url", f"{A},", f"{B},siehe links", ",x"], 0),
        (["text,zahl", f"{A},1", "nichts,2", "gar nichts,3"], None),
    ],
)
def test_the_column_with_the_addresses(rows: list[str], column: int | None) -> None:
    assert read_table("a.csv", "\n".join(rows).encode()).url_column == column


def test_addresses_with_commas_in_one_column() -> None:
    table = read_table("a.csv", f"url\n{A}\n{B}\n{A},1\n".encode())
    assert table.columns[0] == "url"
    assert table.rows[1][0] == B


def test_values_of_other_kinds() -> None:
    entry = {"url": A, "n": 5, "f": 1.5, "b": True, "x": None, "l": ["ä", 1]}
    table = read_table("a.json", json.dumps([entry]).encode())
    assert table.rows == [[A, "5", "1.5", "true", "", '["ä", 1]']]

    row = [A, 5, 5.0, 1.5, True, datetime(2026, 12, 24), datetime(2026, 12, 24, 8, 30), "=1+1"]
    table = read_table("a.xlsx", xlsx([row, [B]]))
    # openpyxl has written no result for the formula, and nobody works it out.
    assert table.rows[0] == [A, "5", "5", "1.5", "true", "2026-12-24", "2026-12-24 08:30:00"]


# Bounds


def lines(count: int) -> bytes:
    return b"url\n" + b"a.de\n" * count


def test_the_number_of_rows() -> None:
    assert len(read_table("a.csv", lines(100_000)).rows) == 100_000
    assert problem("a.csv", lines(100_001)) == "too_many_rows"
    assert problem("a.csv", b"a.de\n" * 100_001) == "too_many_rows"
    assert len(read_table("a.txt", b"a.de\n" * 100_000).rows) == 100_000
    assert problem("a.txt", b"a.de\n" * 100_001) == "too_many_rows"
    assert problem("a.json", json.dumps(["a.de"] * 100_001).encode()) == "too_many_rows"
    assert problem("a.jsonl", b'"a.de"\n' * 100_001) == "too_many_rows"


def test_the_size_of_everything_else(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(read_table("a.csv", b",".join([b"x"] * 50) + b",,,\n" + b"1," * 50).columns) == 50
    assert problem("a.csv", b",".join([b"x"] * 51)) == "too_many_columns"
    wide = [{f"k{n}": 1} for n in range(51)]
    assert problem("a.json", json.dumps(wide).encode()) == "too_many_columns"
    assert problem("a.xlsx", xlsx([["x"] * 51])) == "too_many_columns"
    assert read_table("a.txt", b"x" * 2000).rows == [["x" * 2000]]
    assert problem("a.txt", b"x" * 2001) == "cell_too_long"
    assert problem("a.json", json.dumps([{"x" * 2001: "1"}]).encode()) == "cell_too_long"
    assert problem("a.txt", b" " * 20_000_001) == "too_large"
    content = xlsx([[A]])
    monkeypatch.setattr(files, "MAX_UNPACKED_BYTES", 1000)
    assert problem("a.xlsx", content) == "too_large"


def test_a_zip_bomb() -> None:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for number in range(3):
            archive.writestr(f"xl/{number}.xml", b" " * 70_000_000)
    assert len(target.getvalue()) < 1_000_000
    began = time.perf_counter()
    assert problem("a.xlsx", target.getvalue()) == "too_large"
    assert time.perf_counter() - began < 1


# Broken and hostile files


@pytest.mark.parametrize("name", ["a", "a.xls", "a.pdf", "a.csv.exe", "", ".csv"])
def test_unknown_formats(name: str) -> None:
    assert problem(name, A.encode()) == "unknown_format"


@pytest.mark.parametrize("name", ["a.csv", "a.tsv", "a.txt", "a.jsonl"])
@pytest.mark.parametrize("content", [b"", b"\n \n\n"])
def test_empty_files(name: str, content: bytes) -> None:
    assert problem(name, content) == "no_rows"


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("a.csv", b"title,url\n", "no_rows"),
        ("a.json", b"[]", "no_rows"),
        ("a.json", b"[{}, {}]", "no_rows"),
        ("a.json", b"", "unreadable"),
        ("a.json", b'"text"', "unreadable"),
        ("a.json", b"[1, 2]", "unreadable"),
        ("a.json", b'["a.de", {"url": "a.de"}]', "unreadable"),
        ("a.json", b'{"a": ["x"], "b": ["y"]}', "unreadable"),
        ("a.json", b"[" * 10_000 + b"]" * 10_000, "unreadable"),
        ("a.json", b'{"a":' * 10_000 + b"1" + b"}" * 10_000, "unreadable"),
        ("a.jsonl", b'{"url": "a.de"}\n{"url": ', "unreadable"),
        ("a.csv", A.encode("utf-16"), "unreadable"),
        ("a.csv", b"PK\x03\x04\x00\x00", "unreadable"),
        ("a.csv", b"\x81\x8d", "unreadable"),
        ("a.csv", b'url\n"' + b"x\n" * 200_000, "unreadable"),  # a quote that never ends
        ("a.xlsx", b"", "unreadable"),
        ("a.xlsx", b"PK\x03\x04 and nothing else", "unreadable"),
        ("a.xlsx", xlsx([[A]])[:-200], "unreadable"),
        ("a.xlsx", changed(xlsx([[A]]), "xl/worksheets/sheet1.xml", b"<worksheet"), "unreadable"),
        ("a.xlsx", xlsx([], []), "no_rows"),
    ],
)
def test_broken_files(name: str, content: bytes, code: str) -> None:
    assert problem(name, content) == code


def test_a_hidden_sheet_is_left_out() -> None:
    assert read_table("a.xlsx", xlsx([[A]], [[B]], hidden=[0])).rows == [[B]]


SHEET = (
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{}</worksheet>'
)
CELL = '<c r="A{row}" t="inlineStr"><is><t>{text}</t></is></c>'


def with_sheet(xml: str) -> bytes:
    return changed(xlsx([[A]]), "xl/worksheets/sheet1.xml", xml.encode())


def test_a_sheet_that_lies_about_its_size() -> None:
    row = f'<row r="1">{CELL.format(row=1, text=A)}</row>'
    data = f'<dimension ref="A1:XFD1048576"/><sheetData>{row}</sheetData>'
    assert read_table("a.xlsx", with_sheet(SHEET.format(data))).rows == [[A]]

    far = f'<sheetData><row r="99999999999">{CELL.format(row=1, text=A)}</row></sheetData>'
    began = time.perf_counter()
    assert problem("a.xlsx", with_sheet(SHEET.format(far))) == "unreadable"
    assert time.perf_counter() - began < 5


def test_xml_that_grows_or_reads_other_files() -> None:
    row = f'<sheetData><row r="1">{CELL.format(row=1, text="&x;")}</row></sheetData>'
    for entity in ('"a"', 'SYSTEM "file:///etc/passwd"'):
        xml = f"<!DOCTYPE worksheet [<!ENTITY x {entity}>]>" + SHEET.format(row)
        assert problem("a.xlsx", with_sheet(xml)) == "unreadable"


def test_the_macros_of_a_file_are_ignored() -> None:
    content = changed(xlsx([["url"], [A]]), "xl/vbaProject.bin", b"Sub AutoOpen()")
    for name in ("a.xlsm", "a.xlsx"):
        assert read_table(name, content).rows == [[A]]


# From a table to pages


def test_found_pages() -> None:
    table = Table(
        ["Titel", "URL", "Fach"],
        [["Eins", "example.org/a", "Mathe"], ["Zwei", "keine", ""], ["", B, ""], ["", "", "x"]],
        1,
        0,
    )
    assert found_pages(table, 1, 0, [2]) == (
        [FoundPage(A, "file", "Eins", extra={"Fach": "Mathe"}), FoundPage(B, "file", "", extra={})],
        [2, 4],
    )
    assert found_pages(table, 1, None, [])[0][0] == FoundPage(A, "file", extra={})

"""Uploaded files, good and bad ones."""

import io
import json
import time
import tracemalloc
import zipfile
from codecs import BOM_UTF16_BE
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any

import pytest
from openpyxl import Workbook

from harvester.sources import xlsx as xlsx_module
from harvester.sources.errors import FileError
from harvester.sources.files import Table, found_pages, read_pasted, read_table
from harvester.sources.service import FoundPage
from speed import cost_of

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
        ("a.txt", f"Titel\tURL\r\nEins\t{A}\r\nZwei\t{B}\r\n".encode("utf-16")),  # as Excel does
        ("a.csv", BOM_UTF16_BE + f"Titel;URL\nEins;{A}\nZwei;{B}\n".encode("utf-16-be")),
        ("a.json", json.dumps(ENTRIES).encode("utf-16")),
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


@pytest.mark.parametrize("first", ["www.example.org/a", "example.org/a", "www.example.org"])
@pytest.mark.parametrize("second", [A, "keine", "example.org/b"])
def test_an_address_without_a_scheme_is_no_header(first: str, second: str) -> None:
    table = read_table("a.csv", f"{first}\n{second}\n".encode())
    assert table.rows == [[first], [second]]


def test_the_column_with_the_addresses_is_not_the_title() -> None:
    table = read_table("a.csv", f"Name,Fach\n{A},x\n{B},y\n".encode())
    assert (table.url_column, table.title_column) == (0, None)
    table = read_table("a.csv", f"Name,Titel\n{A},x\n{B},y\n".encode())
    assert (table.url_column, table.title_column) == (0, 1)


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


@pytest.mark.parametrize("header", ["url\n", "Adressen\n", ""])
@pytest.mark.parametrize("commas", [1, 2, 3])
def test_addresses_with_commas_in_one_column(header: str, commas: int) -> None:
    faz = [f"https://www.example.org/a{n},{n}.html" for n in range(commas)]
    table = read_table("a.csv", (header + "\n".join([*faz, A, B][:3])).encode())
    assert table.columns == [header.strip() or "A"]
    assert [row[0] for row in table.rows] == [*faz, A, B][:3]
    assert table.url_column == 0


@pytest.mark.parametrize(
    ("text", "columns", "row"),
    [
        (f"Name, Vorname;URL\nMaier, Eva;{A}\nMüller, Jan;{B}", ["Name, Vorname", "URL"], 0),
        (f"Titel;URL\nEins;{A},1\nZwei;{B},2", ["Titel", "URL"], 0),
        (f"url,fach\n{A},Mathe\n{B},Physik", ["url", "fach"], 0),
        (f"{A};Mathe\n{B};Physik", ["A", "B"], 0),
        (f'"{A}","Mathe"\n"{B}","Physik"', ["A", "B"], 0),
        (f"{A},Bruch rechnen\n{B},Mathe zwei", ["A", "B"], 0),
        (f"Liste vom Mai\nURL;Fach\n{A};Mathe\n{B};Physik", ["Liste vom Mai", "B"], 1),
        (f"sep=;\nName, Vorname;URL\nMaier, Eva;{A}", ["Name, Vorname", "URL"], 0),
        (f"sep=#\r\nTitel#URL\r\nEins#{A}\r\n", ["Titel", "URL"], 0),
    ],
)
def test_the_separator(text: str, columns: list[str], row: int) -> None:
    table = read_table("a.csv", text.encode())
    assert table.columns == columns
    assert table.url_column is not None
    assert table.rows[row][table.url_column].startswith(A)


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
    # It does not look at what comes after the row that is one too many.
    assert problem("a.jsonl", b'{"a":[]}\n' * 100_001 + b"broken") == "too_many_rows"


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
    monkeypatch.setattr(xlsx_module, "MAX_UNPACKED_BYTES", 1000)
    assert problem("a.xlsx", content) == "too_large"


@pytest.mark.xdist_group("measured")
def test_a_zip_bomb() -> None:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for number in range(3):
            archive.writestr(f"xl/{number}.xml", b" " * 70_000_000)
    assert len(target.getvalue()) < 1_000_000
    assert problem("a.xlsx", target.getvalue()) == "too_large"
    cost = cost_of(lambda: problem("a.xlsx", target.getvalue()), 1)
    print(f"{cost:.2f} s")
    assert cost < 1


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
        ("a.json", b'{"a": ["x"], "b": ["y"]}', "list_misplaced"),
        ("a.json", b'{"a": ["a.de"], "b": [{"url": "https://b.de/"}]}', "list_misplaced"),
        ("a.json", b'{"data": {"items": [{"url": "a.de"}]}}', "list_misplaced"),
        ("a.json", b'{"items": []}', "no_rows"),
        ("a.json", b"[" * 10_000 + b"]" * 10_000, "unreadable"),
        ("a.json", b'{"a":' * 10_000 + b"1" + b"}" * 10_000, "unreadable"),
        ("a.jsonl", b'{"url": "a.de"}\n{"url": ', "unreadable"),
        ("a.csv", A.encode("utf-16-le"), "unreadable"),  # without a mark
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


def sheet_of(xml: str) -> bytes:
    """A workbook whose only sheet is this text."""
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    parts = {
        "_rels/.rels": f'<R><Relationship Id="a" Type="{kind}/officeDocument" Target="b.xml"/></R>',
        "b.xml": f'<b xmlns:r="{kind}"><sheet name="a" r:id="s"/></b>',
        "_rels/b.xml.rels": f'<R><Relationship Id="s" Type="{kind}/worksheet" Target="s.xml"/></R>',
        "s.xml": xml,
    }
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return content.getvalue()


CELL = '<c r="A{row}" t="inlineStr"><is><t>{text}</t></is></c>'


@pytest.mark.parametrize(
    ("name", "make", "code"),
    [
        ("a.json", lambda: b"[" + b'{"a":{}},' * 600_000 + b"1]", "too_nested"),
        ("a.jsonl", lambda: b'{"a":[' + b"{}," * 1_800_000 + b"1]}", "too_nested"),
        ("a.csv", lambda: b"ab," * 1_800_000, "too_many_columns"),
        ("a.tsv", lambda: b"ab\t" * 1_800_000, "too_many_columns"),
        ("a.csv", lambda: b"a" * 5_000_000, "cell_too_long"),
        ("a.txt", lambda: b"ab\n" * 1_800_000, "too_many_rows"),
        ("a.xlsx", lambda: sheet_of(ONE_CELL % ("a" * 60_000_000)), "cell_too_long"),
        ("a.xlsx", lambda: sheet_of(f'<w a="{"b" * 60_000_000}"/>'), "unreadable"),
        ("a.xlsx", lambda: sheet_of(f"<w><!--{'b' * 60_000_000}--></w>"), "unreadable"),
    ],
)
def test_a_file_that_would_fill_the_memory(name: str, make: Any, code: str) -> None:
    """A file of 20 MB took up to 560 MB more, and one of 1 MB from Excel 430 MB."""
    content = make()
    tracemalloc.start()
    try:
        with pytest.raises(FileError) as caught:
            read_table(name, content)
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (caught.value.code, most < 60_000_000) == (code, True), most


def test_a_row_of_a_million_cells_takes_no_minutes() -> None:
    def read() -> None:
        with pytest.raises(FileError, match="too_many_columns"):
            read_table("a.csv", b"ab," * 300_000)  # shorter than the longest line

    assert cost_of(read, 3) < 3


def test_a_hidden_sheet_is_left_out() -> None:
    assert read_table("a.xlsx", xlsx([[A]], [[B]], hidden=[0])).rows == [[B]]


SHEET = (
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{}</worksheet>'
)
ONE_CELL = '<w><row><c r="A1" t="str"><v>%s</v></c></row></w>'


def with_sheet(xml: str) -> bytes:
    return changed(xlsx([[A]]), "xl/worksheets/sheet1.xml", xml.encode())


@pytest.mark.xdist_group("measured")
def test_a_sheet_that_lies_about_its_size() -> None:
    row = f'<row r="1">{CELL.format(row=1, text=A)}</row>'
    data = f'<dimension ref="A1:XFD1048576"/><sheetData>{row}</sheetData>'
    assert read_table("a.xlsx", with_sheet(SHEET.format(data))).rows == [[A]]

    far = f'<sheetData><row r="99999999999">{CELL.format(row=1, text=A)}</row></sheetData>'
    assert read_table("a.xlsx", with_sheet(SHEET.format(far))).rows == [[A]]
    assert cost_of(lambda: read_table("a.xlsx", with_sheet(SHEET.format(far))), 1) < 1


def test_xml_that_grows_or_reads_other_files() -> None:
    row = f'<sheetData><row r="1">{CELL.format(row=1, text="&x;")}</row></sheetData>'
    for entity in ('"a"', 'SYSTEM "file:///etc/passwd"'):
        xml = f"<!DOCTYPE worksheet [<!ENTITY x {entity}>]>" + SHEET.format(row)
        assert problem("a.xlsx", with_sheet(xml)) == "unreadable"


def test_the_macros_of_a_file_are_ignored() -> None:
    content = changed(xlsx([["url"], [A]]), "xl/vbaProject.bin", b"Sub AutoOpen()")
    for name in ("a.xlsm", "a.xlsx"):
        assert read_table(name, content).rows == [[A]]


def with_strings(strings: str, cells: str) -> bytes:
    content = with_sheet(SHEET.format(f"<sheetData><row>{cells}</row></sheetData>"))
    content = changed(
        content,
        "xl/sharedStrings.xml",
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{strings}</sst>'.encode(),
    )
    rels = "xl/_rels/workbook.xml.rels"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        old = archive.read(rels)
    if b"sharedStrings" in old:
        return content
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings"
    new = f'<Relationship Id="s" Type="{kind}" Target="sharedStrings.xml"/></Relationships>'
    return changed(content, rels, old.replace(b"</Relationships>", new.encode()))


def test_the_kinds_of_cells() -> None:
    strings = (
        "<si><t>Eins</t></si><si><r><t>Zwei</t></r><r><t xml:space='preserve'> drei</t></r>"
        "<rPh sb='0' eb='1'><t>phonetic</t></rPh></si><si><t>a_x000D_b _x005F_x000D_</t></si><si/>"
    )
    cells = (
        '<c t="s"><v>0</v></c><c t="s"><v>1</v></c><c t="s"><v>2</v></c><c t="s"><v>3</v></c>'
        '<c t="str"><f>"a"&amp;"b"</f><v>ab</v></c><c t="b"><v>0</v></c><c t="e"><v>#N/A</v></c>'
        '<c t="d"><v>2026-12-24T08:30:00</v></c><c r="J1"><v>1.5E2</v></c><c r="K1"/>'
        f'<c t="inlineStr"><is><t>{A}</t></is></c>'
    )
    table = read_table("a.xlsx", with_strings(strings, cells))
    assert table.rows == [
        [
            *("Eins", "Zwei drei", "a\rb _x000D_", "", "ab", "false", "#N/A"),
            *("2026-12-24 08:30:00", "", "150", "", A),
        ]
    ]


def test_dates_and_times_in_a_sheet() -> None:
    row = [A, date(2026, 12, 24), dt_time(8, 30), timedelta(hours=30), 0.5]
    assert read_table("a.xlsx", xlsx([row])).rows == [
        [A, "2026-12-24", "08:30:00", "1 day, 6:00:00", "0.5"]
    ]


def test_a_value_far_to_the_right() -> None:
    far = '<row r="1"><c r="{}1" t="str"><v>{}</v></c></row>' * 2
    for column, text, code in (
        ("AX", "x", None),  # the 50th
        ("AY", "x", "too_many_columns"),
        ("ZZZZZZZZZZ", "x", "too_many_columns"),
        ("AY", " ", "no_rows"),
    ):
        content = with_sheet(
            SHEET.format(f"<sheetData>{far.format(*(column, text) * 2)}</sheetData>")
        )
        if code is None:
            assert len(read_table("a.xlsx", content).columns) == 50
        else:
            assert problem("a.xlsx", content) == code


def test_a_long_shared_string() -> None:
    cell = f'<c t="s"><v>0</v></c><c t="str"><v>{A}</v></c>'
    long = "x" * 1500 + " " * 1000 + "y"
    assert problem("a.xlsx", with_strings(f"<si><t>{long}</t></si>", cell)) == "cell_too_long"
    # Where no visible cell uses it, it does no harm.
    unused = f"<si><t>a</t></si><si><t>{long}</t></si>"
    assert read_table("a.xlsx", with_strings(unused, cell)).rows == [["a", A]]


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize(
    ("strings", "cells"),
    [
        ("<si/>" * 3_000_000, ""),
        ("<si><t>a</t></si>" * 3_000_000, ""),
        ("", '</row><row><c r="XFD1"/>' * 1_050_000),
        ("", "<c><v>1</v></c>" * 3_000_000),
        ("", "<x>" * 3_000_000),
        ("", "</row></sheetData><mergeCells>" + "<mergeCell/>" * 3_000_000 + "</mergeCells><!--"),
        (f"<si><t>{'x' * 2000}</t></si>", '</row><row><c t="s"><v>0</v></c>' * 150_000),
    ],
)
def test_small_files_that_unpack_to_much_work(strings: str, cells: str) -> None:
    """Each took minutes, or more memory than a small server has."""
    content = with_strings(strings, cells)
    small = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(content)) as old,
        zipfile.ZipFile(small, "w", zipfile.ZIP_DEFLATED) as new,
    ):
        for name in old.namelist():
            new.writestr(name, old.read(name))
    assert len(small.getvalue()) < 1_000_000
    began = time.perf_counter()
    with pytest.raises(FileError):
        read_table("a.xlsx", small.getvalue())
    assert time.perf_counter() - began < xlsx_module.MAX_SECONDS + 30


def test_the_bounds_of_an_excel_file(monkeypatch: pytest.MonkeyPatch) -> None:
    content = xlsx([[A, "x"]] * 10, hidden=())
    monkeypatch.setattr(xlsx_module, "MAX_CELLS", 19)
    assert problem("a.xlsx", content) == "too_many_cells"
    monkeypatch.setattr(xlsx_module, "MAX_CELLS", 20)
    assert len(read_table("a.xlsx", content).rows) == 10
    monkeypatch.setattr(xlsx_module, "MAX_TEXT", 10 * len(A))
    assert problem("a.xlsx", content) == "too_large"
    monkeypatch.setattr(xlsx_module, "MAX_SECONDS", -1)
    assert problem("a.xlsx", content) == "takes_too_long"
    monkeypatch.undo()
    monkeypatch.setattr(xlsx_module, "MAX_STRINGS_BYTES", 10)
    assert problem("a.xlsx", with_strings("<si/>", "")) == "too_large"


@pytest.mark.xdist_group("measured")
def test_a_large_normal_excel_file() -> None:
    """100,000 rows and 10 columns."""
    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    for n in range(100_000):
        sheet.append([f"{A}/{n}", f"Titel {n}", "Mathe", n, n / 7, "CC BY", "de", "x", "y", "z"])
    target = io.BytesIO()
    book.save(target)
    table = read_table("a.xlsx", target.getvalue())
    assert (len(table.rows), len(table.columns)) == (100_000, 10)
    assert table.rows[-1][:4] == [f"{A}/99999", "Titel 99999", "Mathe", "99999"]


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


@pytest.mark.parametrize(
    ("text", "columns", "addresses"),
    [
        (f"{A}\n\n{B}\n", 1, [A, B]),
        (f"Eins\t{A}\nZwei\t{B}", 2, [A, B]),  # cells from Excel
        (f"Titel;Adresse\nEins;{A}\nZwei;{B}", 2, [A, B]),
        (f"Eins;{A}", 2, [A]),
        (f"{A};x=1\n{B}", 1, [f"{A};x=1", B]),  # an address may have a semicolon
        (f"{A};x=1\n{B};x=2", 1, [f"{A};x=1", f"{B};x=2"]),  # and so may all of them
        (f"{A};x=1", 1, [f"{A};x=1"]),
        (f"{A};Eins und mehr\n{B};Zwei", 1, [f"{A};Eins%20und%20mehr", f"{B};Zwei"]),
        (f"URL;Titel\n{A};Eins\n{B};Zwei", 2, [A, B]),
        (f"{A},b\n{B}", 1, [f"{A},b", B]),
    ],
)
def test_what_is_pasted(text: str, columns: int, addresses: list[str]) -> None:
    table = read_pasted(text)
    assert len(table.columns) == columns
    assert table.url_column is not None
    pages, _ = found_pages(table, table.url_column, None, [])
    assert [page.url for page in pages] == addresses


HALF = "\\ud83d"  # half an emoji, as JSON can carry it


@pytest.mark.parametrize("name", ["a.json", "a.jsonl"])
def test_half_a_character_in_json(name: str) -> None:
    """Neither the database nor a page takes it."""
    entry = f'{{"url": "{A}", "Titel {HALF}": "Eins {HALF}", "Tags": ["{HALF}"]}}'
    table = read_table(name, (f"[{entry}]" if name == "a.json" else entry).encode())
    assert table.columns == ["url", "Titel ?", "Tags"]
    assert table.rows == [[A, "Eins ?", '["?"]']]


@pytest.mark.parametrize(
    ("name", "content", "numbers"),
    [
        ("a.csv", f'Titel;URL\n\nx;-\n"y\nz";{A}\nx;-\n'.encode(), [3, 5]),
        ("a.csv", f"sep=;\nTitel;URL\nx;-\ny;{A}\n".encode(), [2]),
        ("a.txt", f"{A}\n\nkeine\n".encode(), [3]),
        ("a.json", json.dumps([{"url": "-"}, {"url": A}, {"url": "-"}]).encode(), [1, 3]),
        ("a.xlsx", xlsx([[], ["Titel", "URL"], ["x", A], [], ["x", "-"]]), [5]),
    ],
)
def test_the_rows_without_an_address_are_named_as_in_the_file(
    name: str, content: bytes, numbers: list[int]
) -> None:
    table = read_table(name, content)
    assert found_pages(table, len(table.columns) - 1, None, [])[1] == numbers


@pytest.mark.parametrize(
    "text",
    [
        f"Links\n{A}\n\t{B}\n\t{A}2\n{B}2\n",  # as a program for outlines writes it
        f'"Notiz\n{A}\n{B}\t\n{A}2\n{B}2\n',
        f'"Notiz\toffen\n{A}\n{B}\n{A}2\n{B}2\n',
    ],
)
def test_a_list_with_a_tab_is_still_a_list(text: str) -> None:
    table = read_table("a.txt", text.encode())
    assert {page.url for page in found_pages(table, 0, None, [])[0]} == {A, B, f"{A}2", f"{B}2"}


def linked(rows: Sequence[list[Any]], links: dict[str, str]) -> bytes:
    book = Workbook()
    for row in rows:
        book.worksheets[0].append(row)
    for cell, target in links.items():
        book.worksheets[0][cell].hyperlink = target
    file = io.BytesIO()
    book.save(file)
    return file.getvalue()


def test_a_cell_that_leads_to_the_address() -> None:
    rows: list[list[Any]] = [
        ["Titel", "Link"],
        ["Eins", "Klick"],
        ["Zwei", B],
        ["Drei", "ohne"],
        ["Vier", "Post"],
    ]
    links = {"B2": A, "B3": "https://other.example/", "B5": "mailto:a@example.org"}
    table = read_table("a.xlsx", linked(rows, links))
    assert (table.columns, table.url_column) == (["Titel", "Link"], 1)
    pages, without = found_pages(table, 1, 0, [])
    # What the cell says counts, if it is an address.
    assert [(page.url, page.title) for page in pages] == [(A, "Eins"), (B, "Zwei")]
    assert without == [4, 5]


def test_a_header_that_leads_somewhere_is_still_one() -> None:
    """Such as one of a website, to sort its table."""
    rows = [["Titel", "URL"], ["Eins", A], ["Zwei", B]]
    table = read_table("a.xlsx", linked(rows, {"B1": "https://x.example/?sort=url", "B2": A}))
    assert (table.columns, table.url_column, table.title_column) == (["Titel", "URL"], 1, 0)
    assert [page.url for page in found_pages(table, 1, 0, [])[0]] == [A, B]


def test_only_links_to_pages_make_a_column_of_addresses() -> None:
    rows = [["Mail", "Seite"], ["Anna", "Klick"], ["Ben", "Klick"]]
    links = {"A2": "mailto:a@example.org", "A3": "mailto:b@example.org", "B2": A, "B3": B}
    assert read_table("a.xlsx", linked(rows, links)).url_column == 1
    beside = read_table("a.xlsx", linked([["Titel"], ["Eins"], ["Zwei"]], {"D2": A}))
    assert (beside.columns, beside.url_column) == (["Titel", "B", "C", "D"], 3)


def test_linked_cells_alone() -> None:
    """The text of the cell is the title, and the first one is no name of the column."""
    table = read_table("a.xlsx", linked([["Eins"], ["Zwei"]], {"A1": A, "A2": B}))
    assert (table.columns, table.url_column) == (["A"], 0)
    pages, without = found_pages(table, 0, 0, [])
    assert [(page.url, page.title) for page in pages] == [(A, "Eins"), (B, "Zwei")]
    assert without == []


def test_the_only_list_with_addresses_beside_others() -> None:
    data = {"tags": ["x", "y"], "items": [{"url": A, "n": 1}, {"url": B}], "authors": [{"n": "z"}]}
    table = read_table("a.json", json.dumps(data).encode())
    assert table.columns == ["url", "n"]
    assert [row[0] for row in table.rows] == [A, B]

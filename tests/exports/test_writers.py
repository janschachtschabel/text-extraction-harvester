"""The files, written and read back."""

import csv
import io
import json
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Final

import pytest

from harvester.exports.writers import (
    ExportHead,
    ExportOptions,
    ExportRecord,
    slug,
    write_csv,
    write_json,
    write_jsonl,
    write_zip,
)
from harvester.metadata.definition import Label
from harvester.metadata.engine import Value
from harvester.records.service import page_fields

HEAD: Final = ExportHead(
    source="Beispiel",
    run=7,
    exported_at=datetime(2026, 12, 24, 10, 30, tzinfo=UTC),
    set="Meins v2",
    count=1,
    fields=("t", "l", "o"),
    columns=("Fach", "Stufe"),
    names={"t": Label(de="Titel", en="Title"), "l": Label(de="Fach", en="Subject")},
)
RECORD: Final = ExportRecord(
    url="https://example.org/a",
    final_url="https://example.org/a/",
    title="Brüche",
    status="new",
    state="success",
    first_seen="2026-12-01",
    last_checked="2026-12-24",
    last_changed="2026-12-24",
    content_format="markdown",
    content='# Brüche\n\nEin "Text"; mit, allem\r\nund 😀',
    language="de",
    word_count=5,
    metadata_set="Meins v1",
    metadata={
        "t": Value("Mine", None, "manual", None, Value("Page", None, "page", "title")),
        "l": Value(["u:1", "x"], [{"de": "Eins", "en": "One"}, None], "page", "keywords"),
        "e": Value(None, None, "manual", None),
    },
    page=page_fields({"title": "Seite", "keywords": ["a", "b"], "license": {"id": "CC-BY-4.0"}}),
    imported={"Fach": "Mathe"},
)
JSON_KEYS: Final = [
    *("url", "final_url", "title", "status", "state", "first_seen", "last_checked"),
    *("last_changed", "content_format", "content", "language", "word_count", "metadata_set"),
    *("metadata", "origins", "labels", "page", "import"),
]

type Writer = Callable[[Iterable[ExportRecord], ExportHead, BinaryIO, ExportOptions], None]


def written(write: Writer, records: list[ExportRecord], **options: Any) -> bytes:
    target = io.BytesIO()
    head = replace(HEAD, count=len(records))
    write(iter(records), head, target, ExportOptions(**options))
    return target.getvalue()  # which fails if the writer has closed it


def rows(content: bytes, separator: str = ";") -> list[dict[str, str]]:
    assert content.startswith(b"\xef\xbb\xbf")
    file = io.StringIO(content.decode("utf-8-sig"), newline="")
    return list(csv.DictReader(file, delimiter=separator, strict=True))


def files(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert len(set(names)) == len(names)
        return {name: archive.read(name) for name in names}


# JSON


def test_json() -> None:
    content = written(write_json, [RECORD, replace(RECORD, title=None)])
    document = json.loads(content)

    records = document.pop("records")
    assert document == {
        "source": "Beispiel",
        "run": 7,
        "set": "Meins v2",
        "exported_at": "2026-12-24T10:30:00Z",
        "count": 2,
    }
    first, second = records
    assert list(first) == JSON_KEYS
    assert first["content"] == RECORD.content
    assert first["page"]["keywords"] == ["a", "b"]
    assert first["page"]["license"] == "CC-BY-4.0"
    assert first["import"] == {"Fach": "Mathe"}
    assert second["title"] is None
    assert "Brüche".encode() in content  # not \\u00fc


def test_the_metadata_in_json() -> None:
    (one,) = json.loads(written(write_json, [RECORD]))["records"]
    assert one["metadata"] == {"t": "Mine", "l": ["u:1", "x"]}  # an empty one says nothing
    assert one["origins"] == {
        "t": {"origin": "manual"},
        "l": {"origin": "page", "detail": "keywords"},
    }
    assert one["labels"] == {"l": ["Eins", "x"]}
    options = {"origins": False, "language": "en", "vocabulary": "values"}
    (one,) = json.loads(written(write_json, [RECORD], **options))["records"]
    assert "origins" not in one
    assert (one["metadata"]["l"], one["labels"]["l"]) == (["u:1", "x"], ["One", "x"])


def test_the_evidence_of_the_llm() -> None:
    of_llm = Value("CC BY", None, "llm", "gpt-6-luna", evidence="It is CC BY.")
    record = replace(RECORD, metadata={**RECORD.metadata, "o": of_llm})
    (one,) = json.loads(written(write_json, [record]))["records"]
    assert one["origins"]["o"] == {"origin": "llm", "detail": "gpt-6-luna"}
    assert "evidence" not in one
    (one,) = json.loads(written(write_json, [record], evidence=True))["records"]
    assert one["evidence"] == {"o": "It is CC BY."}

    head = replace(HEAD, quoted={"o"})
    target = io.BytesIO()
    write_csv([record], head, target, ExportOptions(evidence=True))
    (row,) = rows(target.getvalue())
    assert (row["o"], row["o (Herkunft)"], row["o (Beleg)"]) == ("CC BY", "llm", "It is CC BY.")
    assert "Titel (Beleg)" not in row  # no page has any
    target = io.BytesIO()
    write_csv([record], head, target, ExportOptions(evidence=True, headings="keys", origins=False))
    (row,) = rows(target.getvalue())
    assert row["o__evidence"] == "It is CC BY."
    assert "o__origin" not in row
    (row,) = rows(written(write_csv, [record]))
    assert "o (Beleg)" not in row


def test_json_without_records() -> None:
    assert json.loads(written(write_json, []))["records"] == []


def test_jsonl() -> None:
    lines = written(write_jsonl, [RECORD, RECORD]).splitlines()

    assert len(lines) == 2
    assert [list(json.loads(line)) for line in lines] == [JSON_KEYS, JSON_KEYS]
    assert written(write_jsonl, []) == b""


def test_a_line_of_jsonl_is_one_for_every_reader() -> None:
    """Some also cut at characters that JSON allows within a text."""
    text = "a\u2028b\u2029c\x85d"
    (line,) = written(write_jsonl, [replace(RECORD, content=text)]).decode().splitlines()

    assert json.loads(line)["content"] == text


@pytest.mark.parametrize("write", [write_json, write_jsonl])
def test_json_without_the_text(write: Writer) -> None:
    content = written(write, [RECORD], content=False)

    assert b'"content"' not in content
    assert b'"content_format"' in content


def test_the_records_are_written_as_they_come() -> None:
    """Else a large export needs the memory for all of them."""
    for write in (write_json, write_jsonl, write_csv):
        target = io.BytesIO()
        sizes: list[int] = []

        def records(
            target: io.BytesIO = target, sizes: list[int] = sizes
        ) -> Iterable[ExportRecord]:
            for _ in range(3):
                sizes.append(target.tell())
                yield RECORD

        write(records(), replace(HEAD, count=3), target, ExportOptions())
        assert sizes[0] < sizes[1] < sizes[2]


# CSV


@pytest.mark.parametrize("separator", [";", ","])
def test_csv(separator: str) -> None:
    content = written(write_csv, [RECORD, replace(RECORD, imported={})], separator=separator)

    first, second = rows(content, separator)
    assert list(first) == [
        *JSON_KEYS[:-5],
        *("Titel", "Titel (Herkunft)", "Fach", "Fach (Herkunft)", "o", "o (Herkunft)"),
        *(f"page.{name}" for name in RECORD.page),
        *("import.Fach", "import.Stufe"),
    ]
    assert first["content"] == RECORD.content
    assert first["word_count"] == "5"
    assert (first["page.keywords"], first["page.authors"]) == ("a | b", "")
    assert (first["import.Fach"], first["import.Stufe"]) == ("Mathe", "")
    assert second["import.Fach"] == ""
    assert content.splitlines(keepends=True)[0].endswith(b"\r\n")
    assert content.endswith(b"\r\n")


def test_the_metadata_in_csv() -> None:
    (row,) = rows(written(write_csv, [RECORD], headings="keys"))
    assert (row["metadata_set"], row["t"], row["t__origin"]) == ("Meins v1", "Mine", "manual")
    assert (row["l"], row["l__origin"]) == ("Eins | x", "page")
    assert (row["o"], row["o__origin"]) == ("", "")
    (row,) = rows(written(write_csv, [RECORD], language="en", origins=False))
    assert row["Subject"] == "One | x"
    assert not any(name.endswith(")") for name in row)
    (row,) = rows(written(write_csv, [RECORD], language="en", origin_word="origin"))
    assert (row["Title"], row["Title (origin)"]) == ("Mine", "manual")
    (row,) = rows(written(write_csv, [RECORD], headings="keys", vocabulary="values"))
    assert row["l"] == "u:1 | x"


@pytest.mark.parametrize(
    ("value", "cell"),
    [
        (True, "true"),
        (1.5, "1.5"),
        ([1, 2], "1 | 2"),
        ({"ä": [1]}, '{"ä": [1]}'),
        ([{"a": "x"}, {"a": "y"}], '[{"a": "x"}, {"a": "y"}]'),
        ("=1", "'=1"),
        ([], ""),
    ],
)
def test_the_values_in_cells(value: Any, cell: str) -> None:
    record = replace(RECORD, metadata={"t": Value(value, None, "fixed", None)})
    (row,) = rows(written(write_csv, [record]))
    assert row["Titel"] == cell


WORDS: Final = {
    **{f"column.{name}": name.upper() for name in JSON_KEYS[:-5]},
    **{"import": "Liste", "status.new": "Neu", "state.success": "Ganz", "origin.manual": "Hand"},
}


def test_a_table_for_people() -> None:
    """No columns for programs, and no values either."""
    content = written(write_csv, [RECORD], words=WORDS, content=False, origins=False)
    (row,) = rows(content)
    assert list(row) == [
        *("URL", "TITLE", "Titel", "Fach", "o", "Fach (Liste)", "Stufe (Liste)"),
        *("FINAL_URL", "STATUS", "STATE", "FIRST_SEEN", "LAST_CHECKED", "LAST_CHANGED"),
        *("LANGUAGE", "WORD_COUNT", "METADATA_SET"),
    ]
    assert (row["STATUS"], row["STATE"], row["Fach (Liste)"]) == ("Neu", "Ganz", "Mathe")
    (row,) = rows(written(write_csv, [RECORD], words=WORDS))
    assert (row["CONTENT"], row["CONTENT_FORMAT"]) == (RECORD.content, "markdown")
    assert (row["Titel (Herkunft)"], row["Fach (Herkunft)"]) == ("Hand", "page")
    target = io.BytesIO()
    write_csv([RECORD], replace(HEAD, has_title=True), target, ExportOptions(words=WORDS))
    assert "TITLE" not in rows(target.getvalue())[0]  # a field says it


def test_fields_of_the_same_name() -> None:
    keys = ("a", "b", "c", "d", "e")
    texts = ("Fach", "Fach", "Fach (Herkunft)", "title", "=1\n+1")
    names = {key: Label(de=text) for key, text in zip(keys, texts, strict=True)}
    target = io.BytesIO()
    head = replace(HEAD, fields=keys, names=names)
    record = replace(RECORD, metadata={key: Value(key, None, "fixed", None) for key in keys})
    write_csv(iter([record]), head, target, ExportOptions(content=False))
    text = io.StringIO(target.getvalue().decode("utf-8-sig"), newline="")
    header, cells = csv.reader(text, delimiter=";")
    assert len(set(header)) == len(header) == len(cells)
    row = dict(zip(header, cells, strict=True))
    assert (row["Fach"], row["Fach 2"], row["title"], row["title 2"]) == ("a", "b", "Brüche", "d")
    assert (row["Fach 2 (Herkunft)"], row["Fach (Herkunft)"], row["'=1 +1"]) == ("fixed", "c", "e")
    assert row["Fach (Herkunft) 2"] == "fixed"


def test_columns_of_the_same_name() -> None:
    """The names of the fields are those of the users."""
    keys = ("title", "a", "a__origin", "import.Fach", "page.title", "a__origin_2")
    metadata = {key: Value(f"value of {key}", None, "fixed", None) for key in keys}
    target = io.BytesIO()
    record = replace(RECORD, metadata=metadata)
    options = ExportOptions(content=False, headings="keys")
    write_csv(iter([record]), replace(HEAD, fields=keys), target, options)
    text = io.StringIO(target.getvalue().decode("utf-8-sig"), newline="")
    header, cells = csv.reader(text, delimiter=";")
    assert len(set(header)) == len(header) == len(cells)
    row = dict(zip(header, cells, strict=True))
    assert (row["title"], row["import.Fach"], row["page.title"]) == ("Brüche", "Mathe", "Seite")
    assert row["title_2"] == "value of title"
    assert row["import.Fach_2"] == "value of import.Fach"
    assert row["page.title_2"] == "value of page.title"
    assert (row["a"], row["a__origin"]) == ("value of a", "value of a__origin")
    assert row["a__origin_2"] == "value of a__origin_2"
    assert row["a__origin_3"] == "fixed"


def test_csv_without_the_text() -> None:
    (row,) = rows(written(write_csv, [RECORD], content=False))

    assert "content" not in row
    assert "content_format" in row


@pytest.mark.parametrize(
    "text",
    [
        "=1+1",
        "+49",
        "-1",
        "@x",
        "\tx",
        "\rx",
        "\n=1",
        "\uff1d1",
        "\uff0b1",
        "\uff0d1",
        "\uff20x",
        '=HYPERLINK("https://x.example")',
        "= a;b\r\n",
    ],
)
def test_csv_runs_no_formula(text: str) -> None:
    page = page_fields({"title": text, "keywords": [text, "b"]})
    record = replace(RECORD, title=text, content=text, page=page, imported={"Fach": text})
    (row,) = rows(written(write_csv, [replace(record, word_count=-1)]))

    for name in ("title", "content", "page.title", "import.Fach"):
        assert row[name] == "'" + text
    assert row["page.keywords"] == f"'{text} | b"
    assert row["word_count"] == "-1"  # a number of our own


@pytest.mark.parametrize(
    "text",
    ["", " =1", "a=b", "'x", '"', '""', ";", "a\rb", "\na\n", "a\r\nb", "\0", "ü\u2028x", "1,5"],
)
def test_csv_gives_every_other_text_back(text: str) -> None:
    (row,) = rows(written(write_csv, [replace(RECORD, content=text, title=text)]))

    assert (row["content"], row["title"]) == (text, text)


# ZIP


def test_zip() -> None:
    plain = replace(RECORD, title="Zweite", content_format="text", content="Text")
    found = files(written(write_zip, [RECORD, plain]))

    assert list(found) == ["texte/0001-brueche.md", "texte/0002-zweite.txt", "metadata.json"]
    text = found["texte/0001-brueche.md"].decode()
    assert text.splitlines()[0] == RECORD.url
    assert text.endswith(f"\n\n{RECORD.content}")
    document = json.loads(found["metadata.json"])
    assert (document["source"], document["count"]) == ("Beispiel", 2)
    assert [one["file"] for one in document["records"]] == list(found)[:2]
    assert "content" not in document["records"][0]
    assert document["records"][0]["page"]["title"] == "Seite"


def test_the_folders_of_an_english_archive(tmp_path: Path) -> None:
    picture = tmp_path / "x.webp"
    picture.write_bytes(b"a picture")
    found = files(written(write_zip, [replace(RECORD, preview=picture)], language="en"))
    assert list(found) == ["images/0001-brueche.webp", "texts/0001-brueche.md", "metadata.json"]
    (one,) = json.loads(found["metadata.json"])["records"]
    assert [one["file"], one["screenshot_file"]] == [*reversed(list(found)[:2])]


def test_zip_without_the_texts() -> None:
    found = files(written(write_zip, [RECORD], content=False))

    assert list(found) == ["metadata.json"]
    assert "file" not in json.loads(found["metadata.json"])["records"][0]


def test_zip_names_are_safe_and_unique() -> None:
    titles = [
        "..",
        "../../etc/passwd",
        "x" * 300,
        "x" * 300,
        "Öl\\a:b\0\n",
        "漢字",
        None,
        "CON",
        "/",
    ]
    records = [replace(RECORD, title=title) for title in titles]

    *names, _ = files(written(write_zip, records))

    assert names == [
        "texte/0001.md",
        "texte/0002-etc-passwd.md",
        f"texte/0003-{'x' * 60}.md",
        f"texte/0004-{'x' * 60}.md",
        "texte/0005-oel-a-b.md",
        "texte/0006.md",
        "texte/0007.md",
        "texte/0008-con.md",
        "texte/0009.md",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Größe & Maß", "groesse-mass"),
        ("Café Ænder", "cafe-nder"),
        ("a" * 59 + " bc", "a" * 59),
        ("U\u0308bung", "uebung"),  # an umlaut of two characters
        ("", ""),
    ],
)
def test_slug(text: str, expected: str) -> None:
    assert slug(text) == expected


def test_an_archive_has_the_screenshots(tmp_path: Path) -> None:
    picture = tmp_path / "x.webp"
    picture.write_bytes(b"a picture")
    records = [
        replace(RECORD, preview=picture),
        replace(RECORD, preview=tmp_path / "gone.webp"),
        RECORD,
    ]
    with zipfile.ZipFile(io.BytesIO(written(write_zip, records, content=False))) as archive:
        assert archive.namelist() == ["bilder/0001-brueche.webp", "metadata.json"]
        assert archive.read("bilder/0001-brueche.webp") == b"a picture"
        found = json.loads(archive.read("metadata.json"))["records"]
    assert [one.get("screenshot_file") for one in found] == ["bilder/0001-brueche.webp", None, None]
    assert list(json.loads(written(write_jsonl, records[:1]))) == JSON_KEYS


# URIs

SUBJECT: Final = "http://w3id.org/openeduhub/vocabs/discipline/380"
WITH_URIS: Final = replace(RECORD, uris={"l": [SUBJECT, None]})


def table(record: ExportRecord, **options: Any) -> dict[str, str]:
    target = io.BytesIO()
    head = replace(HEAD, with_uris={"l"})
    write_csv([record], head, target, ExportOptions(content=False, **options))
    (row,) = rows(target.getvalue())
    return row


def test_a_uri_stands_right_after_its_value() -> None:
    row = table(WITH_URIS, uris=True, words=WORDS)
    assert list(row)[2:7] == ["Titel", "Titel (Herkunft)", "Fach", "Fach (URI)", "Fach (Herkunft)"]
    # In the order of the values, so that both can be split alike.
    assert (row["Fach"], row["Fach (URI)"]) == ("Eins | x", f"{SUBJECT} | ")
    row = table(WITH_URIS, uris=True, headings="keys")
    at = list(row).index("l")
    assert list(row)[at : at + 3] == ["l", "l__uri", "l__origin"]
    assert table(RECORD, uris=True)["Fach (URI)"] == ""
    assert "Fach (URI)" not in table(WITH_URIS)


@pytest.mark.parametrize("write", [write_json, write_jsonl, write_zip])
def test_the_uris_beside_the_labels(write: Writer) -> None:
    def record_of(**options: Any) -> dict[str, Any]:
        content = written(write, [WITH_URIS], **options)
        content = files(content)["metadata.json"] if write is write_zip else content
        data = json.loads(content)
        return dict(data["records"][0] if "records" in data else data)

    one = record_of(uris=True)
    assert one["uris"] == {"l": [SUBJECT, None]}
    assert list(one)[-4:] == ["labels", "uris", "page", "import"]
    assert "uris" not in record_of()  # as an older stable link has it

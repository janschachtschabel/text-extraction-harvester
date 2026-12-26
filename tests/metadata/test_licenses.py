"""The one reader for licences, wherever they stand."""

import pytest

from harvester.metadata.licenses import (
    License,
    is_statement,
    license_address,
    license_in,
    read_license,
    read_version,
)
from speed import cost_of


@pytest.mark.parametrize(
    ("text", "key", "version"),
    [
        *((one, "CC_BY_SA", None) for one in ("CC BY-SA", "cc-by-sa", "CC_BY_SA", "(CC BY-SA)")),
        ("Lizenz: CC BY-SA", "CC_BY_SA", None),
        *((one, "CC_BY_SA", None) for one in ("CC BY\u2011SA", "CC\u00a0BY-SA")),
        ("CC BY-SA 4.0", "CC_BY_SA", "4.0"),
        ("CC-BY-SA-4.0", "CC_BY_SA", "4.0"),
        ("CC BY 4.0 International", "CC_BY", "4.0"),
        ("CC BY-NC-ND v3.0", "CC_BY_NC_ND", "3.0"),
        ("CC BY-ND-NC 1.0", "CC_BY_NC_ND", "1.0"),
        ("CC BY (Version 4.0)", "CC_BY", "4.0"),
        ("CC0", "CC_0", None),
        ("CC_0", "CC_0", None),
        ("CC Zero", "CC_0", None),
        ("CC0 1.0", "CC_0", "1.0"),
        ("CC0 1.0 Universal (CC0 1.0) Public Domain Dedication", "CC_0", "1.0"),
        ("https://creativecommons.org/licenses/by-sa/4.0/", "CC_BY_SA", "4.0"),
        ("http://www.creativecommons.org/licenses/by/3.0", "CC_BY", "3.0"),
        ("https://creativecommons.org/licenses/by/4.0/?ref=chooser-v1", "CC_BY", "4.0"),
        ("https://creativecommons.org/licenses/by-sa/deed.de", "CC_BY_SA", None),
        ("https://creativecommons.org/licenses/by-sa/4.0/deed.de", "CC_BY_SA", "4.0"),
        ("https://creativecommons.org/licenses/by/4.0/legalcode.txt", "CC_BY", "4.0"),
        ("https://creativecommons.org/publicdomain/zero/1.0/", "CC_0", "1.0"),
        ("CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)", "CC_BY", "4.0"),
        ("Creative Commons Namensnennung", "CC_BY", None),
        ("Creative Commons BY-SA 4.0", "CC_BY_SA", "4.0"),
        ("Creative Commons Attribution-ShareAlike 4.0 International", "CC_BY_SA", "4.0"),
        (
            "Namensnennung - Weitergabe unter gleichen Bedingungen 4.0 International"
            " (CC BY-SA 4.0)",
            "CC_BY_SA",
            "4.0",
        ),
        ("Attribution-NonCommercial-NoDerivatives 4.0 International", "CC_BY_NC_ND", "4.0"),
        (
            "This work is licensed under a Creative Commons Attribution 4.0 International License.",
            "CC_BY",
            "4.0",
        ),
        ("Dieses Werk steht unter der Lizenz CC BY 4.0.", "CC_BY", "4.0"),
    ],
)  # fmt: skip
def test_the_ways_to_write_a_licence(text: str, key: str, version: str | None) -> None:
    assert read_license(text) == License(key, version)


@pytest.mark.parametrize(
    "text",
    [
        "CC BY-SA 3.0 DE",
        "CC BY-SA 3.0 Deutschland",
        "https://creativecommons.org/licenses/by-sa/3.0/de/",
        "https://creativecommons.org/licenses/by-sa/3.0/de/deed.en",
        "https://creativecommons.org/licenses/by-sa/3.0/igo/",
    ],
)
def test_a_licence_for_one_country_says_so(text: str) -> None:
    assert read_license(text) == License("CC_BY_SA", "3.0", is_port=True)


@pytest.mark.parametrize(
    "text",
    [
        *("", "CC", "Creative Commons", "Namensnennung", "Alle Rechte vorbehalten"),
        *("not CC BY", "nicht CC BY 4.0", "CC BY-SA-ND", "CC BY-ND-SA 4.0", "CC BY 5.0"),
        *("CC BY 4.0, Bilder ausgenommen", "CC BY 4.0, CC BY-SA 4.0", "CC BY 3.0 / CC BY 4.0"),
        *("CC BY sandra", "CC0 2.0", "CC BY 4.05", "Public Domain", "CC BY Max Muster"),
        "https://a.example/cc-by",
        "https://creativecommons.org/licenses/by/5.0/",
        "https://creativecommons.org/publicdomain/mark/1.0/",
        "https://notcreativecommons.org/licenses/by/4.0/",
        "CC BY " * 200,
    ],
)  # fmt: skip
def test_what_is_no_single_licence_is_not_guessed(text: str) -> None:
    assert read_license(text) is None


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Dieses Arbeitsblatt steht unter CC BY 4.0", "CC BY 4.0"),
        ("Text: CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/)", "CC BY-SA 4.0"),
        ("Namensnennung erforderlich: CC BY 4.0", "CC BY 4.0"),
        ("CC BY-SA (Namensnennung - Weitergabe unter gleichen Bedingungen)", "CC BY-SA"),
        ("Das Material ist gemeinfrei (CC0 1.0)", "CC0 1.0"),
        ("Bild: CC BY 4.0. Text: CC BY-SA 4.0", None),
        ("CC BY 3.0 und CC BY 4.0", None),
        ("Dieses Werk steht unter CC BY-SA-ND", None),
        ("CC BY 4.0, keine kommerzielle Nutzung", None),
        ("Siehe https://a.example/cc-by", None),
        ("CC BY 4.0, siehe https://creativecommons.org/publicdomain/mark/1.0/", None),
        ("Alle Rechte vorbehalten", None),
    ],
)
def test_the_licence_in_a_sentence(text: str, name: str | None) -> None:
    found = license_in(text)
    assert (found and found.name) == name


def test_the_version_alone() -> None:
    assert [read_version(one) for one in ("4.0", "4", "v3.0", "Version 2.5", "CC BY 4.0")] == [
        *("4.0", "4.0", "3.0", "2.5", "4.0")
    ]
    assert [read_version(one) for one in ("5.0", "x", "", "CC BY")] == [None] * 4


def test_a_cell_that_says_nothing_is_no_licence() -> None:
    assert is_statement("Alle Rechte vorbehalten")
    assert not any(map(is_statement, ("", "-", "?", "n/a", "k. A.", "Unbekannt", "keine Angabe")))


def test_a_long_text_takes_no_time() -> None:
    for text in ("cc by" + "-nc" * 100_000, "namensnennung " * 50_000, " -" * 200_000):
        assert read_license(text) is None
        assert cost_of(lambda text=text: read_license(text), 1) < 1  # type: ignore[misc]


@pytest.mark.parametrize(
    ("text", "version", "path"),
    [
        ("CC_BY_SA", "4.0", "licenses/by-sa/4.0/"),
        ("CC BY-NC-ND", "3.0", "licenses/by-nc-nd/3.0/"),
        ("CC BY 2.0", None, "licenses/by/2.0/"),
        ("CC BY 2.0", "4.0", "licenses/by/2.0/"),  # what it says itself counts more
        ("CC_0", "1.0", "publicdomain/zero/1.0/"),
        ("PDM", "1.0", "publicdomain/mark/1.0/"),
        ("Public Domain Mark 1.0", None, "publicdomain/mark/1.0/"),
        ("CC_BY_SA", None, None),
        ("CC_0", None, None),
        ("PDM", None, None),
        ("CC_0", "4.0", None),
        ("CC_BY", "4", None),
        ("CC_BY", "2.1", None),  # only for single countries
        ("CC BY 3.0 DE", None, None),
        ("COPYRIGHT_FREE", "1.0", None),
        ("", "4.0", None),
    ],
)
def test_the_address_of_a_licence(text: str, version: str | None, path: str | None) -> None:
    expected = path and f"https://creativecommons.org/{path}"
    assert license_address(text, version) == expected

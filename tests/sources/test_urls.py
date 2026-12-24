import random

import pytest

from harvester.sources.urls import clean_url, node_of, url_key, without_tracking, words_of


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("https://example.org/a", "https://example.org/a"),
        ("  HTTP://Example.ORG/A  ", "http://example.org/A"),
        ("https://example.org", "https://example.org/"),
        ("example.org", "https://example.org/"),
        ("www.example.org/a?b=c", "https://www.example.org/a?b=c"),
        ("//example.org/a", "https://example.org/a"),
        ("example.org:8080/a", "https://example.org:8080/a"),
        ("example.org/?to=https://b.example/", "https://example.org/?to=https://b.example/"),
        ("192.0.2.1/a", "https://192.0.2.1/a"),
        ("http://localhost/a", "http://localhost/a"),
        ("http://[2001:DB8::1]:8080/a", "http://[2001:db8::1]:8080/a"),
        ("https://example.org:443/a", "https://example.org/a"),
        ("https://Bücher.example/Übung/a b", "https://xn--bcher-kva.example/%C3%9Cbung/a%20b"),
        ("https://example.org/a/../b/./c", "https://example.org/b/c"),
        ("https://example.org/a#part", "https://example.org/a"),
        ("https://example.org/a#", "https://example.org/a"),
        ("https://example.org/#/kurs/1", "https://example.org/#/kurs/1"),
        ("https://example.org/#!/kurs", "https://example.org/#!/kurs"),
        ("https://example.org/" + "a" * 2028, "https://example.org/" + "a" * 2028),
        ("https://example.org/" + "a" * 2029, None),
        ("https://example.org/" + "ä" * 1000, None),  # too long once it is escaped
        ("", None),
        ("   ", None),
        ("Titel", None),
        ("3.14", None),
        ("24.12.2026", None),
        ("Hallo Welt.", None),
        ("info@example.org", None),
        ("mailto:info@example.org", None),
        ("javascript:alert(1)", None),
        ("ftp://example.org/a", None),
        ("https://", None),
        ("https:///a", None),
        ("https://user:secret@example.org/", None),
        ("https://exa mple.org/", None),
        ("https://example.org:99999/", None),
        ("https://example.org:x/", None),
        ("https://[::1/", None),
        ("http://[::1%25a]]/", None),
        ("http://[::1%25ü]/", None),
        ("http://[fe80::1%25eth0]/", None),
        ("http://[v1.a:b]/", None),
        ("http://[::ffff:192.0.2.1]/a", "http://[::ffff:192.0.2.1]/a"),
        ("https://example.org/a\nb", None),
        ("https://example.org/\ud800", None),
    ],
)
def test_clean_url(raw: str, clean: str | None) -> None:
    assert clean_url(raw) == clean
    if clean is not None:
        assert clean_url(clean) == clean


def test_a_cleaned_address_has_a_key_and_a_node() -> None:
    """Links are foreign: none of them may break the portion it came with."""
    dice = random.Random(5)  # noqa: S311 - no secret
    parts = ["http://", "https://", "[", "]", "::1", "%25", "%", ":", "/", "?", "#", "@", "//"]
    parts += ["a", "1", "ü", ".", "example.org", "www.", "192.0.2.1", "\u200d", "ß", "xn--", "\\"]
    good = 0
    for _ in range(20_000):
        raw = dice.choice(("http://[::1", "http://", "")) + "".join(dice.choices(parts, k=5))
        url = clean_url(raw)
        if url is not None:
            good += 1
            assert (url_key(url) + node_of(url) + words_of(url)).isprintable(), raw
    assert good > 1000


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://www.example.org/a/", "example.org/a"),
        ("http://example.org/a", "example.org/a"),
        ("https://example.org/", "example.org"),
        ("https://example.org:8080/a", "example.org:8080/a"),
        ("http://example.org:443/a", "example.org:443/a"),
        ("https://www.de/", "www.de"),
        ("https://example.org/index.html", "example.org/index.html"),
        ("https://example.org/A", "example.org/A"),
        ("https://example.org/%c3%bc", "example.org/%C3%BC"),
        ("https://example.org/a?b=2&a=1", "example.org/a?b=2&a=1"),
        ("https://example.org/a/?utm_source=x&id=5&UTM_Medium=y&fbclid=z", "example.org/a?id=5"),
        ("https://example.org/a?gclid=1&mc_cid=2&mc_eid=3", "example.org/a"),
        ("https://example.org/a?", "example.org/a"),
        ("https://example.org/#/kurs/1", "example.org#/kurs/1"),
        ("https://xn--bcher-kva.example/", "xn--bcher-kva.example"),
    ],
)
def test_url_key(url: str, key: str) -> None:
    assert url_key(url) == key


@pytest.mark.parametrize(
    ("url", "node"),
    [
        ("https://www.example.org/artikel/x", "example.org/artikel/"),
        ("https://example.org/artikel/", "example.org/"),
        ("https://example.org/artikel/x/", "example.org/artikel/"),
        ("https://example.org/artikel", "example.org/"),
        ("https://example.org/", "example.org/"),
        ("https://example.org:8080/a/b", "example.org:8080/a/"),
        ("https://example.org/a//b/c", "example.org/a/b/"),
        ("https://example.org/%c3%bc/x", "example.org/%C3%BC/"),
        ("https://example.org/a/?next=/b/c/", "example.org/"),
        ("https://example.org/1/2/3/4/5/6/7/8/x", "example.org/1/2/3/4/5/6/7/8/"),
        ("https://example.org/1/2/3/4/5/6/7/8/9/10/x", "example.org/1/2/3/4/5/6/7/8/"),
    ],
)
def test_node_of(url: str, node: str) -> None:
    assert node_of(url) == node


@pytest.mark.parametrize(
    ("url", "words"),
    [
        ("https://example.org/artikel/bruch-rechnen_1.html", "bruch rechnen 1"),
        ("https://example.org/artikel/%C3%9Cbung/", "Übung"),
        ("https://example.org/index.php?id=5", "index id 5"),
        ("https://example.org/", "example.org"),
    ],
)
def test_words_of(url: str, words: str) -> None:
    assert words_of(url) == words


@pytest.mark.parametrize(
    ("url", "clean"),
    [
        ("https://a.example/x", "https://a.example/x"),
        ("https://a.example/x?utm_source=a&UTM_medium=b", "https://a.example/x"),
        ("https://a.example/x?b=2&gclid=1&a=1#/r", "https://a.example/x?b=2&a=1#/r"),
        ("https://a.example/x?mc_any=1&fbclid#top", "https://a.example/x#top"),
        ("no address", "no address"),
    ],
)
def test_without_tracking(url: str, clean: str) -> None:
    assert without_tracking(url) == clean

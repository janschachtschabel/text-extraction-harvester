"""Places on the pages of a website that could hold a value of a field. Pure.

    seen = Names([found of page 1, found of page 2, ...])      # answers to `NAME_RULES`
    places = places_in(seen)                                    # what to ask the pages for next
    candidates = ranked(places, [values on page 1, values on page 2, ...])

A worker answers CSS selectors and nothing else, so no page has to be looked at as HTML. The first
question asks for names: classes, ids, names of meta tags, and labels such as "Fach:" in a table.
From these come selectors, and the second question asks for what stands there.

A key without admin rights may use ``:has()`` once in a selector and no backslash, so names that
would need one are left out, and a label is found by ``:-soup-contains()``. Inside of ``:has()``
the worker takes only one step, such as ``> a:nth-of-type(2)``.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from itertools import zip_longest
from typing import Any, Final, Literal, Self

from harvester.metadata.vocabulary import fold

# From what a place got its selector, the most telling first.
type Kind = Literal[
    "own", "itemprop", "label", "rel", "heading", "time", "class", "meta", "id", "hashed"
]
type Found = Mapping[str, Sequence[str]]  # what a page has at each selector, by its name

MOST_PLACES: Final = 100  # that are looked at; a worker takes 50 in one question
MOST_CANDIDATES: Final = 80
MOST_VALUES: Final = 6  # of a place on one page that are kept
LONGEST_VALUE: Final = 300  # characters that are kept
_LONGEST_NAME: Final = 60
_LONGEST_LABEL: Final = 40
_A_TEXT: Final = 1000  # characters; so long is an article and no value
_A_MENU: Final = 30  # values on one page


@dataclass(frozen=True)
class Place:
    """Where to look: a CSS selector, and the attribute if the value is not the text there."""

    css: str
    attr: str = ""

    def dump(self) -> list[str]:
        return [self.css, self.attr]


@dataclass(frozen=True)
class Candidate:
    """A place with what it holds. ``values`` by the numbers of the pages; ``name``: the class,
    the property or the label that it was found by."""

    place: Place
    kind: Kind
    name: str
    values: tuple[tuple[str, ...], ...] = ()

    def dump(self) -> dict[str, Any]:
        return {
            "place": self.place.dump(),
            "kind": self.kind,
            "name": self.name,
            "values": [list(one) for one in self.values],
        }

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> Self:
        values = tuple(tuple(one) for one in data["values"])
        return cls(Place(*data["place"]), data["kind"], data["name"], values)


# The first question


@dataclass(frozen=True)
class _Label:
    """A way to write "name: value". ``{}`` in ``value`` is the condition for the label."""

    labels: str
    value: str
    needs_colon: bool = False


_LABELS: Final[Mapping[str, _Label]] = {
    "dt": _Label("dt", "dt{} + dd"),
    "th": _Label("tr > th:not(:last-child)", "th{} + td"),
    "td": _Label("tr > td:first-child:nth-last-child(2)", "td:first-child{} + td"),
    "strong": _Label("strong, b", ":is(strong, b){} + *", needs_colon=True),
    "marked": _Label('[class*="label"]:not(label)', '[class*="label"]{} + *'),
    "above": _Label(":is(h2, h3, h4):has(+ ul)", ":is(h2, h3, h4){} + ul > li"),
}
# Several links or entries of a list in one value: each is a value of its own.
_PARTS: Final = ("a", "li")
_CLASSES: Final = ("class", "main", "class_a", "class_li")
NAME_RULES: Final[Mapping[str, Place]] = {
    "class": Place("body [class]", "class"),
    # A large head with menus could use up all that a worker gives.
    "main": Place(':is(main, article, [role="main"]) [class]', "class"),
    "class_a": Place("body [class]:has(> a:nth-of-type(2))", "class"),
    "class_li": Place("body [class]:has(> li:nth-of-type(2))", "class"),
    "id": Place("[id]", "id"),
    "itemprop": Place("[itemprop]", "itemprop"),
    "itemprop_content": Place("[itemprop][content]", "itemprop"),
    "itemprop_time": Place("[itemprop][datetime]", "itemprop"),
    "property": Place("[property]:not(meta)", "property"),
    "meta_name": Place("meta[name]", "name"),
    "meta_property": Place("meta[property]", "property"),
    "rel": Place("a[rel]", "rel"),
    "testid": Place("[data-testid]", "data-testid"),
    **{name: Place(one.labels) for name, one in _LABELS.items()},
    # Whether a value behind such a label has several links or entries anywhere on the page.
    **{f"dt_{part}": Place(f"dt + dd {part} ~ {part}") for part in _PARTS},
    **{f"th_{part}": Place(f"th + td {part} ~ {part}") for part in _PARTS},
    **{f"td_{part}": Place(f"td:first-child + td:last-child {part} ~ {part}") for part in _PARTS},
}
# There on most pages, and found without a name.
_ALWAYS: Final = (
    Candidate(Place("h1"), "heading", "h1"),
    Candidate(Place("time", "datetime"), "time", "time"),
    Candidate(Place("time"), "time", "time"),
)

# What looks like a name but is only about the layout or for scripts.
_LAYOUT: Final = re.compile(
    r"(?:js|wp|has|is|no|col|row|m[trblxy]?|p[trblxy]?|w|h|d|z|g|gap|text|bg|flex|grid|btn|button"
    r"|icon|fa|fas|svg|img|image|nav|menu|sidebar|container|wrapper|wrap|inner|outer|clearfix"
    r"|hidden|active|visible|sr|align|justify|items|float|rounded|border|shadow|font|leading"
    r"|cookie|consent|modal|overlay|search|share|social|footer|site-footer|site-header)"
    r"(?:[-_].*)?|.*(?:wrapper|container|clearfix|menu-item).*",
    re.IGNORECASE,
)
_TELLING: Final = re.compile(
    r"aut(?:h)?or|byline|verfass|creator|dat(?:e|um)|publi|veroeff|tag(?:s|\b|_|-)|categor|kategor"
    r"|schlag|keyword|stichw|subject|fach|level|stufe|klasse|grade|licen[cs]e|lizenz|title|titel"
    r"|headline|lead|teaser|intro|summary|excerpt|abstract|descr|beschr|typ|format|dauer|duration"
    r"|time|zeit|price|preis|lang|sprach|source|quelle|audience|ziel|topic|thema|meta|info",
    re.IGNORECASE,
)
_PLAIN: Final = re.compile(r"[^\W\d][\w-]*|-[^\W\d][\w-]*")  # needs no backslash in CSS
_BUILD: Final = re.compile(r"(?:css|sc|jsx|jss|emotion|svelte|astro|styled)-[0-9A-Za-z-]{4,}")
_MODULE: Final = re.compile(r"([A-Za-z][\w-]*?[A-Za-z]{3,}(?:__|--|_|-))([A-Za-z0-9+]{5,8})")
_READABLE: Final = re.compile(r"[a-z]+\d{0,2}|[A-Z][a-z]+|[A-Z]+|\d+")
_NO_VALUE: Final = re.compile(
    r"viewport|generator|robots|googlebot|theme-color|referrer|format-detection|msapplication.*"
    r"|.*(?:csrf|token|nonce|verif|validat|app-id|app_id).*|twitter:.*|og:(?:url|type|image.*"
    r"|locale.*)|fb:.*|apple-.*|mobile-web-.*|next-.*|charset",
    re.IGNORECASE,
)
_RELS: Final = frozenset({"tag", "category", "author", "license", "directory", "bookmark"})


def is_hashed(name: str) -> bool:
    """Whether a tool has made the class: it is another one after the next change of the site."""
    if _BUILD.fullmatch(name):
        return True
    if _READABLE.fullmatch(name) or "-" in name or "_" in name:
        return False
    letters = re.sub(r"[^A-Za-z]", "", name)
    is_mixed = letters not in (letters.lower(), letters.upper(), letters.capitalize())
    has_inner_number = re.search(r"\d[A-Za-z]", name) is not None
    return 5 <= len(name) <= 12 and (has_inner_number or (is_mixed and len(name) <= 7))


def _stem(name: str) -> str:
    """The part of a class like ``Article_author__3xYz1`` that stays; empty for another one."""
    found = _MODULE.fullmatch(name)
    return found[1] if found and not _READABLE.fullmatch(found[2]) else ""


def _of_class(name: str) -> Candidate | None:
    if len(name) > _LONGEST_NAME or _LAYOUT.fullmatch(name):
        return None
    if stem := _stem(name):
        return Candidate(Place(f'[class*="{stem}"]'), "class", stem.rstrip("_-"))
    if _PLAIN.fullmatch(name) is None:
        return None
    return Candidate(Place(f".{name}"), "hashed" if is_hashed(name) else "class", name)


def _of_name(kind: str, name: str) -> Candidate | None:
    """The place for a name that the first question has brought; None: it is of no use."""
    if not name or len(name) > _LONGEST_NAME or set(name) & set('"\\\n'):
        return None
    if kind in _CLASSES:
        found = _of_class(name)
        part = kind.removeprefix("class_")
        if found is None or kind == part:  # not one of the two about parts
            return found
        return replace(found, place=Place(f"{found.place.css} > {part}"))
    match kind:
        case "id":
            is_usual = _PLAIN.fullmatch(name) and not _LAYOUT.fullmatch(name)
            return Candidate(Place(f"#{name}"), "id", name) if is_usual else None
        case "itemprop" | "property":
            css = f'[{kind}="{name}"]' if kind == "itemprop" else f'[property="{name}"]:not(meta)'
            return Candidate(Place(css), "itemprop", name)
        case "itemprop_content" | "itemprop_time":
            attr = "content" if kind == "itemprop_content" else "datetime"
            return Candidate(Place(f'[itemprop="{name}"]', attr), "itemprop", name)
        case "meta_name" | "meta_property":
            if _NO_VALUE.fullmatch(name):
                return None
            css = f'meta[{kind.removeprefix("meta_")}="{name}"]'
            return Candidate(Place(css, "content"), "meta", name)
        case "rel":
            return Candidate(Place(f'a[rel~="{name}"]'), "rel", name) if name in _RELS else None
        case "testid":
            return Candidate(Place(f'[data-testid="{name}"]'), "class", name)
    return None


def _of_label(kind: str, label: str, others: Iterable[str], part: str = "") -> Candidate | None:
    """The place behind a label. ``others``: all labels of this kind, since "Fach" is in
    "Fachbereich", too."""
    form = _LABELS[kind]
    text = label.strip()
    if form.needs_colon and not text.endswith(":"):
        return None
    text = text.rstrip(" :")
    is_usual = 1 < len(text) <= _LONGEST_LABEL and not set(text) & set('"\\')
    if not is_usual or not any(map(str.isalpha, text)):
        return None
    longer = {one.strip().rstrip(" :") for one in others}
    longer = {one for one in longer if text in one and one != text and '"' not in one}
    condition = f':-soup-contains("{text}")'
    for one in sorted(longer)[:3]:
        if "\\" not in one and len(one) <= _LONGEST_LABEL:
            condition += f':not(:-soup-contains("{one}"))'
    css = form.value.format(condition) + (f" {part}" if part else "")
    return Candidate(Place(css), "label", text)


def _names(found: Found, kind: str) -> list[str]:
    """Each name once, in the order of the page."""
    texts = found.get(kind) or ()
    if kind in (*_CLASSES, "rel", "itemprop", "itemprop_content", "itemprop_time", "property"):
        texts = [word for text in texts for word in text.split()]
    return list(dict.fromkeys(texts))


def _on_page(found: Found, several: Mapping[str, Set[str]]) -> dict[Place, Candidate]:
    """The places that one page has. ``several``: by kind, what has several values on any page of
    the website, since most pages may have one alone."""
    places: dict[Place, Candidate] = {}
    for kind in NAME_RULES:
        base, _, part = kind.partition("_")
        if base in _LABELS and part:
            names = _names(found, base) if several[kind] else []
        elif kind in several:
            names = [name for name in _names(found, base) if name in several[kind]]
        else:
            names = _names(found, kind)
        for name in names:
            one = _of_label(base, name, names, part) if base in _LABELS else _of_name(kind, name)
            if one is not None:
                places.setdefault(one.place, one)
    return places


_ORDER: Final[tuple[Kind, ...]] = (
    *("own", "itemprop", "label", "rel", "heading", "time", "class", "meta", "id", "hashed"),
)
# Of each kind so many at most, so that one with many names does not take the place of others.
_SHARES: Final[Mapping[Kind, int]] = {
    **{"itemprop": 20, "label": 36, "rel": 6, "class": 60, "meta": 14, "id": 10, "hashed": 12},
}


def places_in(pages: Sequence[Found]) -> list[Candidate]:
    """The places to look at next, the most promising first, `MOST_PLACES` at most. ``pages``:
    what each has answered to `NAME_RULES`. A name that only one of several pages has says
    nothing about the website."""
    several = {
        kind: {name for one in pages for name in _names(one, kind)}
        for kind in NAME_RULES
        if kind.endswith(tuple(f"_{part}" for part in _PARTS))
    }
    found = [_on_page(one, several) for one in pages]
    counts = Counter(place for one in found for place in one)
    least = 2 if len(pages) > 1 else 1
    known: dict[Place, Candidate] = {}
    for one in found:
        known |= {place: candidate for place, candidate in one.items() if place not in known}
    every = [one for place, one in known.items() if counts[place] >= least]
    chosen = list(_ALWAYS)
    for kind, most in _SHARES.items():
        mine = [one for one in every if one.kind == kind]
        mine.sort(key=lambda one: (not _TELLING.search(one.name), -counts[one.place]))
        chosen += mine[:most]
    # The first ones of each kind before the last ones of another.
    by_kind = [[one for one in chosen if one.kind == kind] for kind in _ORDER]
    mixed = [one for row in zip_longest(*by_kind) for one in row if one is not None]
    return mixed[:MOST_PLACES]


# What stands there

_DECLARED: Final[tuple[Kind, ...]] = ("own", "itemprop", "label", "meta")


def _kept(values: Sequence[str]) -> tuple[str, ...]:
    texts = [" ".join(one.split()) for one in values if isinstance(one, str)]
    cut = (f"{one[:LONGEST_VALUE]}…" if len(one) > LONGEST_VALUE else one for one in texts if one)
    return tuple(cut)[:MOST_VALUES]


def with_values(candidate: Candidate, pages: Sequence[Sequence[str]]) -> Candidate:
    return replace(candidate, values=tuple(map(_kept, pages)))


def ranked(
    places: Sequence[Candidate], pages: Sequence[Mapping[Place, Sequence[str]]]
) -> list[Candidate]:
    """The places that have something to say, the best first. ``pages``: what each has at them.

    What is the same everywhere belongs to the website and not to the page, a very long text is
    the article, and many values are a menu. Where a website names what it says, as with "Lizenz:
    CC BY", the same may well be true of all pages, so such a place only goes to the end."""
    rated: dict[tuple[tuple[str, ...], ...], tuple[tuple[int, ...], Candidate]] = {}
    several = len(pages) > 1
    for position, place in enumerate(places):
        raw = [list(one.get(place.place) or ()) for one in pages]
        filled = [one for one in raw if any(text.strip() for text in one)]
        if not filled:
            continue
        lengths = sorted(max(map(len, one)) for one in filled)
        is_article = lengths[len(lengths) // 2] > _A_TEXT
        is_menu = sorted(map(len, filled))[len(filled) // 2] > _A_MENU
        if is_article or is_menu:
            continue
        kept = with_values(place, raw)
        is_poor = several and (len(filled) == 1 or all(one == raw[0] for one in raw))
        if is_poor and place.kind not in _DECLARED:
            continue
        rate = (
            int(is_poor),
            int(place.kind == "hashed"),
            _ORDER.index(place.kind),
            int(not _TELLING.search(place.name)),
            position,
        )
        known = rated.get(kept.values)  # the same in another way: the better one stays
        if known is None or rate < known[0]:
            rated[kept.values] = rate, kept
    order = sorted(rated.values(), key=lambda one: one[0])
    return [one for _, one in order][:MOST_CANDIDATES]


def same_word(first: str, second: str) -> bool:
    """Whether two labels are the same: neither case nor a colon counts."""
    return fold(first).rstrip(" :") == fold(second).rstrip(" :")

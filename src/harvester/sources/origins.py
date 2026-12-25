"""What a website calls its pages, from the place where they were found.

The entries of a sitemap or of an interface say what kind of page they are, but in the words of
programs: ``portal-sitemap2.xml``, ``wp-sitemap-taxonomies-category-1.xml``, ``wordpress:posts``.
Files that differ only by a number hold one kind, and so do a sitemap and an interface of the same
name. A kind has a key that begins with ``~``, which no origin does; the tree has one row for it.
No database.
"""

import re
from typing import Final

LISTS: Final = "~/lists"  # all kinds of pages that only list others
_LISTED: Final = ("category", "tag", "author", "archive")
# How websites call the kinds that have a text of their own.
_NAMES: Final = {
    "post": ("post", "posts", "blog", "beitrag", "beitraege", "blog-post", "blog-posts"),
    "page": ("page", "pages", "seite", "seiten"),
    "article": ("article", "articles", "artikel"),
    "news": ("news", "aktuelles", "nachrichten"),
    "event": ("event", "events", "tribe-events", "termine", "veranstaltung", "veranstaltungen"),
    "product": ("product", "products", "produkt", "produkte"),
    "course": ("course", "courses", "kurs", "kurse", "sfwd-courses"),
    "project": ("project", "projects", "projekt", "projekte"),
    "source": ("source", "sources", "quelle", "quellen"),
    "tool": ("tool", "tools", "werkzeug", "werkzeuge"),
    "media": ("media", "attachment", "attachments", "image", "images"),
    "video": ("video", "videos"),
    "category": ("category", "categories", "cat", "kategorie", "kategorien", "post-category"),
    "tag": ("tag", "tags", "post-tag", "post-tags", "schlagwort", "schlagworte"),
    "author": ("author", "authors", "user", "users"),
    "archive": ("archive", "archives", "post-archive", "post-format"),
    "other": ("", "other", "misc", "node", "main", "default", "additional", "externals", "root"),
}
KNOWN: Final = frozenset(_NAMES)  # texts `origin_kind.<key>`
_KIND_OF: Final = {name: kind for kind, names in _NAMES.items() for name in names}
_ENDING: Final = re.compile(r"(\.(xml|gz|txt|php|html?|aspx?|rss))+$")
_FAMILIES: Final = (  # of WordPress itself, and of a widespread plugin
    (re.compile(r"wp-sitemap-posts-(.+?)-\d+"), ""),
    (re.compile(r"wp-sitemap-taxonomies-(.+?)-\d+"), "list/"),
    (re.compile(r"wp-sitemap-(users)-\d+"), ""),
    (re.compile(r"sitemap-pt-(.+?)(?:-\d+)*"), ""),
    (re.compile(r"sitemap-tax-(.+?)(?:-\d+)*"), "list/"),
)
_WORD: Final = re.compile(r"(?:^|-)(?:sitemaps?-?index|sitemaps?)(?:-?\d+)*(?=-|$)")
_COUNTED: Final = re.compile(r"(-?\d+)+$")
_PART: Final = re.compile(r"(.+)-(category|categories|cat|kategorie|kategorien|tag|tags)")


def kind_of(origin: str) -> str:
    """The key of the kind; of an origin that says nothing about it, the origin itself."""
    source, _, name = origin.partition(":")
    if source not in ("sitemap", "wordpress", "drupal"):
        return origin
    name = name.casefold()
    short = _ENDING.sub("", name)
    if source == "sitemap":
        if short == name and "." in name:
            return "~other"  # the address of a website, for want of a file name
        short = re.sub(r"[\s_.+-]+", "-", short).strip("-")
        for pattern, prefix in _FAMILIES:
            if found := pattern.fullmatch(short):
                return f"~{_known(found[1], prefix)}"
        without = _WORD.sub("", short)
        if short.endswith(without) and without:  # "sitemap-portal-2"; not "klasse-5-sitemap"
            without = _COUNTED.sub("", without)
        short = without
    return f"~{_known(re.sub(r'[\s_.+-]+', '-', short).strip('-'))}"


def _known(name: str, prefix: str = "") -> str:
    if name in _KIND_OF:
        return _KIND_OF[name]
    if part := _PART.fullmatch(name):
        return f"{_KIND_OF[part[2]]}/{_KIND_OF.get(part[1], part[1])}"
    return prefix + name


def is_listing(kind: str) -> bool:
    """Whether pages of this kind only list others, such as those of a category."""
    return kind.startswith("~") and kind[1:].partition("/")[0] in (*_LISTED, "list")


def is_of(key: str, origin: str) -> bool:
    """Whether the row with ``key``, an origin or a kind, holds the pages of ``origin``."""
    if key == LISTS:
        return is_listing(kind_of(origin))
    return kind_of(origin) == key if key.startswith("~") else origin == key

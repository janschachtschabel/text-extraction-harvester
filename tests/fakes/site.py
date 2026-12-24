"""Websites for the fake worker, and the items that the service makes of one.

``crawl`` does at once what ``text_extraction.site`` does item by item: the start page appends
robots.txt, the feeds and APIs of the site and then its links; robots.txt appends the sitemaps it
lists or, without any, the first guessed address; an index appends its children, a list of an API
its next page. Limits on files and entries are left out.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import urlencode, urlsplit

type Entry = str | dict[str, Any]  # an address, or a `SitemapEntry` as JSON

_FILE: Final = re.compile(r"\.(pdf|docx?|zip|mp3|xml|jpe?g)$", re.IGNORECASE)
_GUESSES: Final = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")
_MAX_NESTING: Final = 3


@dataclass(frozen=True)
class FakePage:
    title: str | None = None
    links: Sequence[tuple[str, str]] = ()  # absolute address and text
    error: str | None = None  # the page fails with this code
    final_url: str | None = None  # after a redirect, also when the page there fails
    status: int | None = None  # what the website answers when the page fails; None: nothing


@dataclass(frozen=True)
class FakeSite:
    """A website. All addresses are absolute; a page that is not in ``pages`` answers 404."""

    pages: Mapping[str, FakePage] = field(default_factory=dict)
    listed: Sequence[str] = ()  # the sitemaps in robots.txt
    sitemaps: Mapping[str, Sequence[Entry]] = field(default_factory=dict)
    indexes: Mapping[str, Sequence[str]] = field(default_factory=dict)
    feeds: Mapping[str, Sequence[Entry]] = field(default_factory=dict)
    wordpress: Mapping[str, Sequence[Entry]] = field(default_factory=dict)  # by post type
    drupal: Mapping[str, Sequence[Entry]] = field(default_factory=dict)  # by node type
    blocked: Collection[str] = ()  # by robots.txt
    part_size: int = 1000  # entries in one part of a sitemap


@dataclass(frozen=True)
class SiteItem:
    """An item of a ``site`` job: its address, the item that found it and its result."""

    url: str
    parent: int | None
    data: dict[str, Any]
    error: str | None = None


@dataclass
class _Todo:
    url: str
    role: str
    parent: int | None
    depth: int = 0
    source: str | None = None
    api: str | None = None
    guess: int | None = None
    part: int = 1


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _key(url: str) -> str:
    return url.split("://", 1)[1].removeprefix("www.")


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


class _Crawl:
    def __init__(self, site: FakeSite, body: Mapping[str, Any]) -> None:
        self.site = site
        self.body = body
        self.enforce = body.get("compliance") != "ignore"
        self.todo = [_Todo(body["url"], "page", None)]
        self.seen: dict[tuple[bool, str], int] = {(True, _key(body["url"])): 0}
        self.pages = 1
        final = self._page(body["url"]).final_url or body["url"]
        self.host = _host(final)
        path = urlsplit(final).path or "/"
        self.prefix = path[: path.rfind("/") + 1] if body.get("scope") == "path" else "/"

    def run(self) -> list[SiteItem]:
        items: list[SiteItem] = []
        while len(items) < len(self.todo):
            index = len(items)
            one = self.todo[index]
            if one.role == "page":
                items.append(self._read_page(index, one))
            elif one.role == "robots":
                items.append(self._read_robots(index, one))
            else:
                items.append(self._read_sitemap(index, one))
        return items

    def _page(self, url: str) -> FakePage:
        if self.enforce and url in self.site.blocked:
            return FakePage(error="blocked_by_robots")
        return self.site.pages.get(url, FakePage(error="target_http_error", status=404))

    def _append(self, one: _Todo) -> tuple[int, bool]:
        """The index of the item, and whether it is a new one."""
        key = (one.role == "page", _key(one.url))
        if one.role != "sitemap_part":
            if key in self.seen:
                return self.seen[key], False
            self.seen[key] = len(self.todo)
        self.todo.append(one)
        return len(self.todo) - 1, True

    def _item(
        self,
        one: _Todo,
        *,
        title: str | None = None,
        error: str | None = None,
        final_url: str | None = None,
        warnings: Collection[str] = (),
        **site: Any,
    ) -> SiteItem:
        info = {
            "role": one.role,
            "depth": one.depth,
            "parent": one.parent,
            "links": None,
            "nofollow": False,
            "sitemaps": None,
            "sitemap": None,
            "apis": None,
        }
        data = {
            "final_url": final_url if error else final_url or one.url,
            "title": title,
            "word_count": 0,
            "format": "text",
            "content": None,
            "language": None,
            "warnings": sorted(warnings),
            "site": info | site,
        }
        return SiteItem(one.url, one.parent, data, error)

    def _read_page(self, index: int, one: _Todo) -> SiteItem:
        page = self._page(one.url)
        apis = None
        if index == 0:
            origin = _origin(page.final_url or one.url)
            self._append(_Todo(f"{origin}/robots.txt", "robots", 0))
            if self.body["apis"] and not page.error:
                apis = self._append_apis(origin)
        if page.error:
            item = self._item(one, error=page.error, final_url=page.final_url, apis=apis)
            item.data["upstream_status"] = page.status
            return item
        links = [self._link(url, text, index, one.depth + 1) for url, text in page.links]
        reached = any(link["crawl"] == "max_pages" for link in links)
        return self._item(
            one,
            title=page.title,
            final_url=page.final_url,
            links=links,
            apis=apis,
            warnings=["max_pages_reached"] if reached else [],
        )

    def _append_apis(self, origin: str) -> dict[str, Any]:
        for feed in self.site.feeds:
            self._append(_Todo(feed, "sitemap", 0, source="feed", api="rss"))
        wordpress, drupal = f"{origin}/wp-json/", f"{origin}/jsonapi"
        if self.site.wordpress:
            url = f"{wordpress}wp/v2/types"
            self._append(_Todo(url, "sitemap", 0, source="wordpress", api="wordpress_types"))
        if self.site.drupal:
            self._append(_Todo(drupal, "sitemap", 0, source="drupal", api="drupal_index"))
        return {
            "feeds": list(self.site.feeds),
            "wordpress": wordpress if self.site.wordpress else None,
            "drupal": drupal if self.site.drupal else None,
        }

    def _link(self, url: str, text: str, parent: int, depth: int) -> dict[str, Any]:
        kind = "internal" if _host(url) == self.host else "external"
        if _FILE.search(urlsplit(url).path):
            kind = "file"
        crawl, target = self._follow(url, kind, parent, depth)
        return {
            "url": url,
            "text": text,
            "kind": kind,
            "source": "a",
            "rel": [],
            "hreflang": None,
            "region": None,
            "crawl": crawl,
            "target": target,
            "category": None,
        }

    def _follow(self, url: str, kind: str, parent: int, depth: int) -> tuple[str, int | None]:
        if kind == "file":
            return "file", None
        if _host(url) != self.host or not urlsplit(url).path.startswith(self.prefix):
            return "out_of_scope", None
        if self.enforce and url in self.site.blocked:
            return "blocked", None
        known = self.seen.get((True, _key(url)))
        if known is not None:
            return "seen", known
        if depth > self.body["depth"]:
            return "depth", None
        if self.body["discovery"] == "sitemap_first" and self._has_sitemap():
            return "sitemap_first", None
        if self.pages >= self.body["max_pages"]:
            return "max_pages", None
        self.pages += 1
        return "queued", self._append(_Todo(url, "page", parent, depth))[0]

    def _has_sitemap(self) -> bool:
        start = self.body["url"]
        origin = _origin(self._page(start).final_url or start)
        tried = self.site.listed[:1] or [origin + path for path in _GUESSES]
        return any(url in self.site.sitemaps or url in self.site.indexes for url in tried)

    def _read_robots(self, index: int, one: _Todo) -> SiteItem:
        urls = list(self.site.listed) or [_origin(one.url) + _GUESSES[0]]
        for url in urls:
            todo = _Todo(url, "sitemap", index, source="robots")
            if not self.site.listed:
                todo.source, todo.guess = "guess", 0
            self._append(todo)
        return self._item(one, sitemaps=urls)

    def _read_sitemap(self, index: int, one: _Todo) -> SiteItem:
        site = self.site
        children: list[str] = []
        entries: list[Entry] = []
        form, child_api = one.api or "urlset", None
        origin = _origin(one.url)
        if one.api == "wordpress_types":
            query = urlencode({"per_page": 100, "_fields": "link,title,modified_gmt"}, safe="/,")
            children = [f"{origin}/wp-json/wp/v2/{name}?{query}" for name in site.wordpress]
            child_api = "wordpress_posts"
        elif one.api == "wordpress_posts":
            entries = list(site.wordpress[urlsplit(one.url).path.rsplit("/", 1)[1]])
        elif one.api == "drupal_index":
            children = [
                f"{origin}/jsonapi/node/{name}?"
                + urlencode({"page[limit]": 50, f"fields[node--{name}]": "title,path"})
                for name in site.drupal
            ]
            child_api = "drupal_nodes"
        elif one.api == "drupal_nodes":
            entries = list(site.drupal[urlsplit(one.url).path.rsplit("/", 1)[1]])
        elif one.api == "rss":
            entries = list(site.feeds[one.url])
        elif one.url in site.indexes:
            form, children = "index", list(site.indexes[one.url])
        elif one.url in site.sitemaps:
            entries = list(site.sitemaps[one.url])
        elif one.guess is not None:
            if one.guess + 1 < len(_GUESSES):
                following = _Todo(origin + _GUESSES[one.guess + 1], "sitemap", index)
                following.source, following.guess = "guess", one.guess + 1
                self._append(following)
            info = self._sitemap(one, "absent", [], [], 0)
            return self._item(one, sitemap=info, warnings=["sitemap_not_found"])
        else:
            return self._item(one, error="target_http_error")

        parts = [
            entries[start : start + site.part_size]
            for start in range(0, len(entries), site.part_size)
        ] or [[]]
        if one.role == "sitemap_part":
            info = self._sitemap(one, form, parts[one.part - 1], [], len(entries), len(parts))
            return self._item(one, sitemap=info)
        for number in range(2, len(parts) + 1):
            self._append(
                _Todo(
                    *(one.url, "sitemap_part", index, one.depth, one.source, one.api, None),
                    part=number,
                )
            )
        listed = []
        for url in children:
            target: int | None = None
            if _host(url) not in (self.host, _host(one.url)):
                crawl = "out_of_scope"
            elif one.depth + 1 > _MAX_NESTING:
                crawl = "depth"
            else:
                child = _Todo(url, "sitemap", index, one.depth + 1, one.source, child_api)
                target, new = self._append(child)
                crawl = "queued" if new else "seen"
            listed.append({"url": url, "lastmod": None, "crawl": crawl, "target": target})
        info = self._sitemap(one, form, parts[0], listed, len(entries), len(parts))
        return self._item(one, sitemap=info)

    def _sitemap(
        self,
        one: _Todo,
        form: str,
        entries: Sequence[Entry],
        children: list[dict[str, Any]],
        count: int,
        parts: int = 1,
    ) -> dict[str, Any]:
        return {
            "format": form,
            "source": one.source,
            "guessed": one.guess is not None,
            "type_hint": None,
            "entries": [{"loc": entry} if isinstance(entry, str) else entry for entry in entries],
            "children": children,
            "entry_count": count,
            "part": one.part,
            "parts": parts,
        }


def crawl(site: FakeSite, body: Mapping[str, Any]) -> list[SiteItem]:
    """All items of ``body``, a ``SiteStructureRequest`` with every field, in their order."""
    return _Crawl(site, body).run()

"""From the items of a site structure to the pages of a website. No calls, no database.

The worker names the same address many times: in the navigation of every page, in a sitemap, in a
feed. A page is handed on when it is new, and again when a later item knows more about it.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Final
from urllib.parse import parse_qsl, unquote, urlsplit

from harvester.sources.service import LINK, FoundPage, better_origin
from harvester.sources.urls import clean_url, url_key
from harvester.workers.client import JobItem, PageData, Scope, SitemapPart

# What the worker did with a link that leads to a page of the website.
_PAGE_LINKS: Final = frozenset({"queued", "seen", "depth", "max_pages", "sitemap_first", "file"})
_ROBOTS: Final = frozenset({"blocked_by_robots", "tdm_reserved"})
# The warnings of the worker that tell a user why pages may be missing.
_WARNINGS: Final = frozenset(
    {
        "max_pages_reached",
        "links_truncated",
        "sitemap_truncated",
        "sitemap_urls_truncated",
        "sitemap_files_truncated",
        "site_memory_guard",
        "site_api_not_found",
    }
)
# A page, or the answer about one, was not there, so the links in it are missing, too.
PAGE_UNREAD: Final = "page_unread"
_SITEMAP: Final = re.compile(r"\.xml(\.gz)?$", re.IGNORECASE)
_DRUPAL_TYPE: Final = re.compile(r"node--([^/?#&=\]]+)|/node/([^/?#]+)")
# How much a title is worth: that of an API or a feed, the page's own, the text of a link.
_FROM_LIST, _FROM_PAGE, _FROM_LINK = 3, 2, 1


def crawl_start(start_url: str) -> str:
    """Where the worker begins: for the address of a sitemap at the root of its host, since the
    worker reads only the sitemaps that a website lists."""
    return f"{_origin(start_url)}/" if _is_sitemap(start_url) else start_url


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _is_sitemap(url: str) -> bool:
    return _SITEMAP.search(urlsplit(url).path) is not None


@dataclass(frozen=True)
class _Address:
    url: str
    key: str
    host: str
    path: str


@lru_cache(maxsize=20_000)  # the navigation of a website names the same ones on every page
def _address(raw: str) -> _Address | None:
    url = clean_url(raw)
    if url is None:
        return None
    parts = urlsplit(url)
    return _Address(url, url_key(url), (parts.hostname or "").removeprefix("www."), parts.path)


@dataclass(frozen=True)
class _Known:
    page: FoundPage
    worth: tuple[int, int]  # of its title


@dataclass(frozen=True)
class _Sitemap:
    """What an item says about a sitemap, a list or a part of one."""

    url: str
    part: SitemapPart | None
    error: str | None


class Collector:
    """Takes the items of one job, each once and in their order. ``start_url`` has been cleaned
    and may be the address of a sitemap: then only the entries of this one and its children
    count."""

    def __init__(self, start_url: str, scope: Scope) -> None:
        self._sitemap_key = url_key(start_url) if _is_sitemap(start_url) else None
        self._scope: Scope = scope if self._sitemap_key is None else "host"
        self._start_at(start_url)
        self._known: dict[str, _Known] = {}
        self._fresh: dict[str, FoundPage] = {}  # what the present call hands on
        self._outside: set[int] = set()  # hashes of keys: a site can link to very many others
        self._blocked: set[int] = set()
        # For the address of a sitemap as the start: the items that belong to it, though they may
        # not have come yet, and those of which this is not known, also by their parent.
        self._sitemap_items: set[int] = set()
        self._waiting: dict[int, _Sitemap] = {}
        self._waiting_below: defaultdict[int | None, list[int]] = defaultdict(list)
        self._redirected: dict[str, _Address] = {}  # the start page, by the key of its address
        self._start_error: str | None = None
        self._sitemap_error: str | None = None  # of the start sitemap
        self._warnings: dict[str, None] = {}

    def _start_at(self, url: str) -> None:
        parts = urlsplit(url)
        self._host = (parts.hostname or "").removeprefix("www.")
        self._folder = parts.path[: parts.path.rfind("/") + 1] if self._scope == "path" else ""

    # What came out

    @property
    def found(self) -> int:
        return len(self._known)

    @property
    def outside(self) -> int:
        """The addresses that were left out because they are not on this website."""
        return len(self._outside)

    @property
    def blocked(self) -> int:
        """The addresses that were left out because of robots.txt or a reservation of rights."""
        return len(self._blocked)

    @property
    def problem(self) -> str | None:
        """Why the discovery has failed, once all is taken: a code of the worker,
        ``sitemap_not_listed`` or ``nothing_found``."""
        if self._sitemap_key is not None and not self._sitemap_items:
            return self._start_error or "sitemap_not_listed"
        if not self._known:
            return self._sitemap_error or self._start_error or "nothing_found"
        return None

    @property
    def warnings(self) -> list[str]:
        """Codes. They have the error of the start page, too, which ``problem`` may leave out."""
        return list(self._warnings)

    def warn(self, code: str) -> None:
        self._warnings[code] = None

    # What goes in

    def take(self, items: Iterable[JobItem]) -> list[FoundPage]:
        """The pages that are new or better known now, each once."""
        self._fresh = {}
        for item in items:
            result = item.result
            if result is None or result.data is None or result.data.site is None:
                if item.index == 0 and result is not None and result.error is not None:
                    self._start_failed(result.error_code or "internal_error")
                else:
                    self.warn(PAGE_UNREAD)
                continue
            data, site = result.data, result.data.site
            for warning in _WARNINGS.intersection(data.warnings):
                self.warn(warning)
            error = None
            if result.status == "failed":
                error = result.error_code or "internal_error"
            if site.role == "page":
                self._take_page(item, data, error)
            elif site.role in ("sitemap", "sitemap_part"):
                self._take_sitemap(item, site.parent, site.sitemap, error)
            elif error is not None:  # robots.txt, which would name the sitemaps
                self.warn("sitemap_unread")
        return list(self._fresh.values())

    def take_overview(self, links: Iterable[Mapping[str, Any]]) -> list[FoundPage]:
        """The same for the links of an overview page."""
        self._fresh = {}
        for link in links:
            url, text = link.get("url"), link.get("text")
            if isinstance(url, str):
                title = text if isinstance(text, str) else None
                self._add(FoundPage(url, "overview", title), _FROM_LINK)
        return list(self._fresh.values())

    def _start_failed(self, code: str) -> None:
        self._start_error = code
        self.warn(code)

    def _take_page(self, item: JobItem, data: PageData, error: str | None) -> None:
        url = item.url or data.final_url or ""
        if item.index == 0:
            if error is not None:
                self._start_failed(error)
            final_url = clean_url(data.final_url or "")
            if final_url is not None and self._sitemap_key is None:
                self._start_at(final_url)  # as the worker does it, also after an error
                start, target = _address(url), _address(final_url)
                if error is None and start and target and start.key != target.key:
                    # A sitemap names the target, and links name both: it is one page.
                    self._redirected[start.key] = target
                url = final_url
        if self._sitemap_key is not None:
            return
        if error is None:
            self._add(FoundPage(url, LINK, data.title), _FROM_PAGE)
        elif error in _ROBOTS:
            self._leave_out(url, self._blocked)
        elif item.index and (data.upstream_status not in (404, 410) or error == "bot_protection"):
            self.warn(PAGE_UNREAD)
        assert data.site is not None  # noqa: S101 - `take` has looked
        for link in data.site.links or ():
            if link.crawl in _PAGE_LINKS:
                self._add(FoundPage(link.url, LINK, link.text), _FROM_LINK)
            elif link.crawl == "out_of_scope":
                self._leave_out(link.url, self._outside)
            elif link.crawl == "blocked":
                self._leave_out(link.url, self._blocked)

    def _take_sitemap(
        self, item: JobItem, parent: int | None, part: SitemapPart | None, error: str | None
    ) -> None:
        sitemap = _Sitemap(item.url or "", part, error)
        if self._sitemap_key is None:
            self._take_entries(sitemap)
            return
        address = _address(sitemap.url)
        if address is not None and address.key == self._sitemap_key:
            self._sitemap_error = error
        elif item.index not in self._sitemap_items and parent not in self._sitemap_items:
            self._waiting[item.index] = sitemap
            self._waiting_below[parent].append(item.index)
            return
        self._take_with_children(item.index, sitemap)

    def _take_with_children(self, index: int, sitemap: _Sitemap) -> None:
        """Take in a sitemap that belongs to the start, and what waits below it. The parent of a
        child is what found it first, which may be robots.txt, so an index names them, too."""
        todo = [(index, sitemap)]
        while todo:
            index, sitemap = todo.pop()
            self._sitemap_items.add(index)
            self._take_entries(sitemap)
            children = () if sitemap.part is None else sitemap.part.children
            targets = [child.target for child in children if child.target is not None]
            self._sitemap_items.update(targets)
            for one in (*targets, *self._waiting_below.pop(index, ())):
                if one in self._waiting:
                    todo.append((one, self._waiting.pop(one)))

    def _take_entries(self, sitemap: _Sitemap) -> None:
        if sitemap.error is not None:
            self.warn("sitemap_unread")
        if sitemap.part is None:
            return
        origin = _origin_of(sitemap.url, sitemap.part.source)
        for entry in sitemap.part.entries:
            page = FoundPage(entry.loc, origin, entry.title, entry.type_guess, entry.lastmod)
            self._add(page, _FROM_LIST)

    # One address

    def _has(self, address: _Address) -> bool:
        if self._folder:
            return address.host == self._host and address.path.startswith(self._folder)
        return address.host == self._host or address.host.endswith(f".{self._host}")

    def _leave_out(self, raw: str, where: set[int]) -> None:
        address = _address(raw)
        if address is not None and address.key not in self._known:
            where.add(hash(address.key))

    def _add(self, page: FoundPage, source: int) -> None:
        """Take in the page, unless it lies outside. ``source`` tells the worth of its title."""
        address = _address(page.url)
        if address is None:
            return
        address = self._redirected.get(address.key, address)
        if not self._has(address):
            self._outside.add(hash(address.key))
            return
        title = " ".join((page.title or "").split())
        worth = (source, len(title)) if title else (0, 0)
        known = self._known.get(address.key)
        if known is None:
            page = replace(page, url=address.url, title=title or None)
            self._known[address.key] = _Known(page, worth)
            self._blocked.discard(hash(address.key))
            self._fresh[address.key] = page
            return
        before = known.page
        after = replace(
            before,
            origin=better_origin(before.origin, page.origin),
            title=title if worth > known.worth else before.title,
            type_guess=before.type_guess or page.type_guess,
            lastmod=before.lastmod or page.lastmod,
        )
        # Also when only the worth is new: a link may have had the same text as the page's title.
        self._known[address.key] = _Known(after, max(worth, known.worth))
        if after != before:
            self._fresh[address.key] = after


def _origin_of(url: str, source: str | None) -> str:
    """Where the entries of a sitemap or a list come from, see ``FoundPage``."""
    parts = urlsplit(url)
    if source == "feed":
        return "feed"
    if source == "wordpress":
        route = dict(parse_qsl(parts.query)).get("rest_route", parts.path)
        return f"wordpress:{route.rstrip('/').rpartition('/')[2]}"
    if source == "drupal":
        kind = _DRUPAL_TYPE.search(unquote(url))
        return f"drupal:{(kind[1] or kind[2]) if kind else 'node'}"
    return f"sitemap:{unquote(parts.path.rpartition('/')[2]) or parts.netloc}"

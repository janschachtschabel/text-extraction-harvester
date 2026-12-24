"""From the answers to a search order to the pages that it adds. No calls, no database."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from itertools import zip_longest
from typing import Final
from urllib.parse import urlsplit

from harvester.sources.search import Period, SearchOrder, covers
from harvester.sources.service import FoundPage
from harvester.sources.urls import clean_url, url_key, without_tracking
from harvester.workers.client import SearchHit, TimeRange

MAX_TITLE: Final = 300  # signs, as the next one
MAX_SNIPPET: Final = 500  # a library of papers sends whole abstracts
# A search engine may ignore the period, and the worker knows no week. One day more than the name
# says, since many websites name only the day.
_AGE: Final[dict[Period, timedelta]] = {
    "day": timedelta(days=2),
    "week": timedelta(days=8),
    "month": timedelta(days=32),
    "year": timedelta(days=367),
}
_INSIDE: Final = frozenset({"localhost", "local", "internal", "intranet", "lan", "home", "corp"})
_RANGE: Final[dict[Period, TimeRange]] = {
    "day": "day",
    "week": "month",
    "month": "month",
    "year": "year",
}


def range_of(period: Period) -> TimeRange | None:
    """What to ask a worker for. It may be more than ``period``; `Hits` leaves out the rest."""
    return _RANGE.get(period)


class Hits:
    """The hits of one search, page after page of results."""

    def __init__(self, order: SearchOrder, now: datetime) -> None:
        self._order = order
        age = _AGE.get(order.period)
        self._since = None if age is None else now - age
        self._seen: set[str] = set()
        self.found = 0  # that fit
        self.outside = 0  # of another domain, too old, or not of the web
        self.first_seen: dict[str, set[str]] = {}  # by term: the keys that ``take`` had not seen

    def take(self, answers: Sequence[tuple[str, Sequence[SearchHit]]]) -> list[FoundPage]:
        """What fits of one page of results for every term: the first hit of each, then the
        second ones. An address that was there before is left out."""
        self.first_seen = {term: set() for term, _ in answers}
        pages = []
        for row in zip_longest(*([(term, hit) for hit in hits] for term, hits in answers)):
            for one in row:
                if one is None:
                    continue
                page = self._page(*one)
                if page is not None:
                    pages.append(page)
        self.found += len(pages)
        return pages

    def _page(self, term: str, hit: SearchHit) -> FoundPage | None:
        url = clean_url(without_tracking(hit.url))
        if url is None:
            return None
        key = url_key(url)
        if key in self._seen:
            return None
        self._seen.add(key)
        self.first_seen[term].add(key)
        if not is_public(urlsplit(url).hostname or "") or not self._fits(
            urlsplit(url).netloc, hit.published
        ):
            self.outside += 1
            return None
        return FoundPage(
            url,
            f"search:{term}",
            None if hit.title.strip() == hit.url.strip() else _short(hit.title, MAX_TITLE),
            lastmod=hit.published,
            snippet=_short(hit.snippet or "", MAX_SNIPPET),
        )

    def _fits(self, host: str, published: str | None) -> bool:
        order = self._order
        if covers(order.blocked, host) or (order.allowed and not covers(order.allowed, host)):
            return False
        moment = _moment(published)
        return self._since is None or moment is None or moment >= self._since


def _short(text: str, most: int) -> str | None:
    """On one line; None if there is nothing."""
    text = " ".join(text[: 10 * most].split())
    return (text if len(text) <= most else f"{text[: most - 1].rstrip()}…") or None


def is_public(host: str) -> bool:
    """Whether a host can be one of the web, by its name alone: no search engine should name a
    printer or a server beside a worker."""
    host = host.rstrip(".")
    try:
        return ip_address(host).is_global
    except ValueError:
        pass
    last = host.rpartition(".")[2]
    # A last part with a number makes it an address in an old form, such as 127.1.
    is_number = last.isdigit() or last.startswith("0x")
    return "." in host and not is_number and last not in _INSIDE


def _moment(text: str | None) -> datetime | None:
    """None: nothing, or no date that can be compared. Such a hit stays: most have none."""
    try:
        moment = datetime.fromisoformat((text or "").strip())
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment

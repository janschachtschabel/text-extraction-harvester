"""What sample pages of a source have at which place, asked from a worker."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from harvester.records.models import Record
from harvester.rules.candidates import (
    NAME_RULES,
    Candidate,
    Place,
    places_in,
    ranked,
    with_values,
)
from harvester.rules.drafts import Places, SamplePage
from harvester.selection.reading import PageReader, Patience, RefusedError
from harvester.sources.models import Page
from harvester.sources.service import SourceView
from harvester.workers.client import MAX_SELECTORS, Selector

SAMPLES: Final = 4  # pages that are looked at
_AREAS: Final = 2  # that the pages are from
_MOST_TRIES: Final = 24  # requests to find the selectors that a worker refuses
_TIMED_OUT: Final = "selectors_timed_out"


class Reading:
    """The questions to the pages of one job."""

    def __init__(self, reader: PageReader, source: SourceView, patience: Patience) -> None:
        self._reader = reader
        self._source = source
        self._patience = patience

    async def look(
        self,
        urls: Sequence[str],
        own: Sequence[Place],
        one_done: Callable[[], Awaitable[None]],
        *,
        names: bool,
    ) -> Places:
        """``names``: look for places, too, and not only at the ``own`` ones. `RefusedError` if the
        worker does not even take our selectors."""
        seen: dict[str, dict[str, list[str]]] = {}
        titles: dict[str, str] = {}
        refused: list[Place] = []
        if names:
            for url in urls:
                if (page := await self._values(url, NAME_RULES)) is not None:
                    titles[url], seen[url] = page
        places = await asyncio.to_thread(places_in, list(seen.values())) if seen else []
        good = list(own)
        asked = [*good, *(one.place for one in places if one.place not in good)]
        found: list[dict[Place, list[str]]] = []
        read: list[SamplePage] = []
        for url in urls:
            values: dict[Place, list[str]] | None = None
            if not names or url in seen:
                try:
                    values = await self._at(url, asked, titles)
                except RefusedError:  # one takes all others with it
                    if not (wrong := await self._refused(url, good)):
                        raise
                    refused += wrong
                    good, asked = _without(good, wrong), _without(asked, wrong)
                    values = await self._at(url, asked, titles)
            read.append(SamplePage(url, titles.get(url, ""), values is not None))
            if values is not None:
                found.append(values)
            await one_done()
        candidates = [
            with_values(Candidate(one, "own", ""), [page.get(one, []) for page in found])
            for one in good
        ]
        candidates += await asyncio.to_thread(ranked, places, found)
        unique = {one.place: one for one in reversed(candidates)}
        ordered = [one for one in candidates if unique.pop(one.place, None) is not None]
        return Places(tuple(read), tuple(ordered) if found else (), refused=tuple(refused))

    async def _refused(self, url: str, places: Sequence[Place]) -> list[Place]:
        """Those that the worker does not understand, by halves. Each try with good ones visits the
        page, so their number has an end; what is not cleared up by then counts as refused, for one
        wrong selector would break the reading of every page."""
        waiting = deque(_portions(places))
        wrong: list[Place] = []
        for _ in range(_MOST_TRIES):
            if not waiting:
                break
            some = waiting.popleft()
            try:
                await self._values(url, _named(some), halvings=0)
            except RefusedError:
                half = len(some) // 2
                if half:
                    waiting += (some[:half], some[half:])
                else:
                    wrong += some
        return [*wrong, *(one for some in waiting for one in some)]

    async def _at(
        self, url: str, places: Sequence[Place], titles: dict[str, str]
    ) -> dict[Place, list[str]] | None:
        values: dict[Place, list[str]] = {}
        for some in _portions(places) or [[]]:
            named = _named(some)
            page = await self._values(url, named)
            if page is None:
                return None
            titles[url] = page[0]
            values |= {named[name]: one for name, one in page[1].items()}
        return values

    async def _values(
        self, url: str, places: Mapping[str, Place], halvings: int = 2
    ) -> tuple[str, dict[str, list[str]]] | None:
        """The title of the page and what it has at each place. None: it cannot be read."""
        selectors = {
            name: Selector(css=one.css, attr=one.attr or None, all=True)
            for name, one in places.items()
        }
        result = await self._reader.fetch(url, self._source, self._patience, selectors)
        if result is None or result.status == "failed" or result.data is None:
            return None
        data = result.data
        if _TIMED_OUT in data.warnings and halvings and len(places) > 1:
            names = list(places)
            half = len(names) // 2
            values: dict[str, list[str]] = {}
            for some in (names[:half], names[half:]):
                part = await self._values(url, {one: places[one] for one in some}, halvings - 1)
                if part is not None:
                    values |= part[1]
            return data.title or "", values
        got = data.structured.values if data.structured else {}
        return data.title or "", {name: _as_texts(got.get(name)) for name in places}


def _portions(places: Sequence[Place]) -> list[Sequence[Place]]:
    """As many as a worker takes at once."""
    return [places[start : start + MAX_SELECTORS] for start in range(0, len(places), MAX_SELECTORS)]


def _named(places: Sequence[Place]) -> dict[str, Place]:
    return {f"p{number}": one for number, one in enumerate(places)}


def _without(places: Sequence[Place], wrong: Sequence[Place]) -> list[Place]:
    return [one for one in places if one not in wrong]


def _as_texts(raw: Any) -> list[str]:
    return [str(one) for one in (raw if isinstance(raw, list) else [raw]) if one is not None]


def samples_of(session: Session, source_id: int) -> list[str]:
    """Pages of the largest areas, so that a place which only one kind of page has is seen as
    such. First those that were read already: they are there, and HTML."""
    live = [Page.source_id == source_id, Page.gone_at.is_(None)]
    chosen = [*live, Page.decision == "selected"]
    if session.scalar(select(Page.id).where(*chosen).limit(1)) is None:
        chosen = [*live, Page.decision != "rejected"]
    count = func.count()
    nodes = select(Page.node, count).where(*chosen).group_by(Page.node)
    rows = [(node, pages) for node, pages in session.execute(nodes.order_by(count.desc()).limit(8))]
    # A page alone in its folder is mostly the start page or a list, not one of the many.
    areas = [node for node, pages in rows if pages > 1][:_AREAS] or [node for node, _ in rows]
    found: list[str] = []
    for node in areas:
        found += _some(session, [*chosen, Page.node == node], -(-SAMPLES // len(areas)))
    if len(found) < SAMPLES:
        found += [one for one in _some(session, chosen, 2 * SAMPLES) if one not in found]
    return found[:SAMPLES]


def _some(session: Session, where: Sequence[Any], most: int) -> list[str]:
    """Spread over the pages that can be used best."""
    kind = Record.content_type
    is_html = kind.like("text/html%") | kind.like("application/xhtml%")
    query = select(Page.url).outerjoin(Record, Record.page_id == Page.id).where(*where)
    order = [(Page.read_state == "failed").is_(True), Page.id]
    urls = session.scalars(query.where(is_html).order_by(*order).limit(200)).all()
    if len(urls) < most:
        more = session.scalars(query.where(Record.id.is_(None)).order_by(*order).limit(200))
        urls = [*urls, *more]
    if len(urls) <= most:
        return list(urls)
    return [urls[number * (len(urls) - 1) // (most - 1 or 1)] for number in range(most)]

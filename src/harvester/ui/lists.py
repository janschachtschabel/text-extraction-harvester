"""What all long lists have in common: how many rows a page has, and the pager.

The number of rows is the reader's choice for all lists, kept in a cookie. A link of the pager may
bring another one as ``rows``; then the page number still counts in the old one.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol
from urllib.parse import parse_qsl

from starlette.requests import Request
from starlette.responses import Response

from harvester.ui.forms import whole_number
from harvester.ui.session import see_other

ROW_CHOICES: Final = (25, 50, 100)
_ROWS_COOKIE: Final = "list_rows"
_COOKIE_SECONDS: Final = 365 * 86400


def _choice(text: str) -> int | None:
    number = whole_number(text)
    return number if number in ROW_CHOICES else None


def _kept_rows(request: Request, usual: int) -> int:
    return _choice(request.cookies.get(_ROWS_COOKIE, "")) or usual


@dataclass(frozen=True)
class Place:
    """Where a reader is in a list."""

    page: int = 1  # it may be beyond the last one
    rows: int = ROW_CHOICES[0]


def place_of(request: Request, values: Mapping[str, str], usual: int = ROW_CHOICES[0]) -> Place:
    """The place that an address or a form names. With another number of rows its first row stays
    in sight. ``usual``: how many rows there are for a reader who has not chosen."""
    page = max(whole_number(values.get("page", "")) or 1, 1)
    kept = _kept_rows(request, usual)
    rows = _choice(values.get("rows", "")) or kept
    return Place((page - 1) * kept // rows + 1, rows)


def keep_rows(
    request: Request, response: Response, place: Place, usual: int = ROW_CHOICES[0]
) -> Response:
    """Remember the rows if they are others than before."""
    if place.rows != _kept_rows(request, usual):
        response.set_cookie(
            _ROWS_COOKIE,
            str(place.rows),
            max_age=_COOKIE_SECONDS,
            httponly=True,
            samesite="lax",
        )
    return response


def other_rows(
    request: Request, place: Place, address: str, usual: int = ROW_CHOICES[0]
) -> Response | None:
    """The way to ``address`` when this one brings a number of rows, which would mean something
    else the next time."""
    if _choice(request.query_params.get("rows", "")) is None:
        return None
    return keep_rows(request, see_other(address), place, usual)


class Found(Protocol):
    """One page of a list."""

    @property
    def total(self) -> int: ...
    @property
    def page(self) -> int: ...
    @property
    def pages(self) -> int: ...


@dataclass(frozen=True)
class Sheet:
    """One page of a list that is in memory as a whole."""

    items: Any
    total: int
    page: int
    pages: int


def sheet_of(items: Any, place: Place) -> Sheet:
    """A page beyond the last one is the last."""
    pages = max(-(-len(items) // place.rows), 1)
    page = min(place.page, pages)
    return Sheet(items[(page - 1) * place.rows : page * place.rows], len(items), page, pages)


@dataclass(frozen=True)
class Pager:
    """What `_pager.html` shows."""

    page: int
    pages: int
    rows: int
    is_shown: bool  # not for a list that fits on one page whatever the reader chooses
    address: Callable[[int], str]  # of a page of the list
    card: str  # the id of the element that the reader comes back to
    post: str  # empty, or where htmx gets another page of a live part

    choices = ROW_CHOICES

    def link(self, page: int, rows: int | None = None) -> str:
        address = self.address(page)
        if rows is None:
            return address
        return f"{address}{'&' if '?' in address else '?'}rows={rows}"

    @property
    def action(self) -> str:
        return self.address(1).partition("?")[0]

    @property
    def fields(self) -> list[tuple[str, str]]:
        """What the address says beside the page: a form drops the query of its address."""
        return parse_qsl(self.address(1).partition("?")[2])


def pager_of(
    found: Found, rows: int, address: Callable[[int], str], card: str, post: str = ""
) -> Pager:
    is_shown = found.total > ROW_CHOICES[0]
    return Pager(found.page, found.pages, rows, is_shown, address, card, post)

"""How much of a website a new source is about: all of it, an area, or the pages on a topic."""

import re
from typing import Final, Literal
from urllib.parse import urlsplit

from harvester.sources.errors import SourceInputError
from harvester.sources.search import SearchOrder, domain_of
from harvester.sources.service import SourceDraft
from harvester.sources.urls import clean_url

type Extent = Literal["whole", "area", "topic"]

_BETWEEN: Final = re.compile(r"[,;\n]")


def root_of(address: str) -> str:
    """The start page of the website of a cleaned address."""
    parts = urlsplit(address)
    return f"{parts.scheme}://{parts.netloc}/"


def area_of(address: str) -> str | None:
    """The folder that a cleaned address means, with a slash at its end; None: the whole website.
    People leave this slash out, and without it the folder above would count."""
    parts = urlsplit(address)
    folder, _, last = parts.path.rpartition("/")
    path = f"{folder}/" if not last or "." in last else f"{parts.path}/"
    return None if path == "/" else f"{parts.scheme}://{parts.netloc}{path}"


def terms_in(text: str) -> tuple[str, ...]:
    """The searches that a user has written into one field."""
    return tuple(one.strip() for one in _BETWEEN.split(text) if one.strip())


def draft_for(extent: Extent, address: str, words: str) -> SourceDraft:
    """The new source; `SourceInputError`. Pages on a topic are the hits of a search in this
    website alone, so that nobody has to go through all of it. They are what the user has asked for,
    so they are selected as soon as they are found; a search of the whole web is looked through."""
    address = address.strip()
    if extent == "whole":
        return SourceDraft("website", start_url=address)
    if not address:
        raise SourceInputError("start_url_missing")
    clean = clean_url(address)
    if clean is None:
        raise SourceInputError("start_url_invalid")
    if extent == "area":
        area = area_of(clean)
        if area is None:
            raise SourceInputError("area_missing")
        return SourceDraft("website", start_url=area, scope="path")
    domain = domain_of(clean)
    if domain is None:
        raise SourceInputError("start_url_invalid")
    terms = terms_in(words)
    if not terms:
        raise SourceInputError("terms_missing")
    return SourceDraft("search", search=SearchOrder(terms, allowed=(domain,), take="all"))

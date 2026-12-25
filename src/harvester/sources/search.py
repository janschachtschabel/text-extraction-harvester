"""What a search order asks for: checked, stored and compared. No calls, no database."""

import dataclasses
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal, Self, get_args
from urllib.parse import urlsplit

from harvester.sources.errors import InputProblem, SourceInputError
from harvester.sources.urls import clean_url
from harvester.workers.client import SEARCH_LANGUAGE

type Period = Literal["any", "day", "week", "month", "year"]
type Take = Literal["review", "all", "fitting"]

MAX_TERMS: Final = 20
MAX_TERM: Final = 200  # signs
MAX_DOMAINS: Final = 1000  # in each of the two lists
MOST_ASKED: Final = 3  # domains that are asked for one by one
MOST_NEW: Final = 500
MOST_PAGES: Final = 5  # of results for a term in one search; the last ones rarely fit


@dataclass(frozen=True)
class SearchOrder:
    """Pages from anywhere in the web. A domain stands for those below it, too."""

    terms: Sequence[str]
    language: str | None = None  # of the hits; None: any
    period: Period = "any"  # in which they were published
    allowed: Sequence[str] = ()  # domains; empty: all
    blocked: Sequence[str] = ()  # which wins over ``allowed``
    most_new: int = 50  # hits that one search adds
    # What becomes of new hits. "all": they are selected at once; "fitting": those that the language
    # model finds to fit, see `selection.service`.
    take: Take = "review"

    @classmethod
    def of(cls, stored: Mapping[str, Any]) -> Self:
        values: dict[str, Any] = {
            key: tuple(one) if isinstance(one, list) else one for key, one in stored.items()
        }
        return cls(**values)

    def stored(self) -> dict[str, Any]:
        """As the database has it."""
        values = dataclasses.asdict(self)
        return {key: list(one) if isinstance(one, tuple) else one for key, one in values.items()}

    def questions(self) -> list[tuple[str, str]]:
        """Each term with what to ask a search engine for it. With a few allowed domains it is
        asked for each of them alone, or most hits would be from elsewhere and dropped."""
        if not 0 < len(self.allowed) <= MOST_ASKED:
            return [(term, term) for term in self.terms]
        return [(term, f"{term} site:{domain}") for term in self.terms for domain in self.allowed]


def checked(order: SearchOrder) -> SearchOrder:
    """The order with clean values, or `SourceInputError`."""
    terms: dict[str, str] = {}
    for one in order.terms:
        term = one.strip() if not one.strip().isprintable() else " ".join(one.split())
        if term:
            terms.setdefault(term.casefold(), term)
    language = (order.language or "").strip() or None
    problems: tuple[tuple[bool, InputProblem], ...] = (
        (not terms, "terms_missing"),
        (
            len(terms) > MAX_TERMS
            or any(len(one) > MAX_TERM or not one.isprintable() for one in terms.values()),
            "terms_invalid",
        ),
        (
            language is not None and not SEARCH_LANGUAGE.fullmatch(language),
            "search_language_invalid",
        ),
        (
            order.period not in get_args(Period.__value__)
            or order.take not in get_args(Take.__value__),
            "search_choice_invalid",
        ),
        (not 1 <= order.most_new <= MOST_NEW, "most_new_range"),
    )
    for is_wrong, problem in problems:
        if is_wrong:
            raise SourceInputError(problem)
    return replace(
        order,
        terms=tuple(terms.values()),
        language=language,
        allowed=_domains(order.allowed, "allowed_invalid"),
        blocked=_domains(order.blocked, "blocked_invalid"),
    )


def _domains(texts: Sequence[str], problem: InputProblem) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for text in texts:
        if not text.strip():
            continue
        domain = domain_of(text)
        if domain is None:
            raise SourceInputError(problem)
        found[domain] = None
    if len(found) > MAX_DOMAINS:
        raise SourceInputError(problem)
    return tuple(found)


def domain_of(text: str) -> str | None:
    """The domain that a user means: a name or an address of it, without ``www.``."""
    url = clean_url(text.strip().removeprefix("*."))
    host = None if url is None else urlsplit(url).hostname
    return None if host is None or "." not in host else _bare(host)


def _bare(host: str) -> str:
    """Without ``www.``, unless that is the name itself: of www.de only "de" is left."""
    short = host.removeprefix("www.")
    return short if "." in short else host


def covers(domains: Collection[str], host: str) -> bool:
    """Whether ``host``, which may have a port, is one of the domains or lies below one."""
    name = host.rpartition(":")[0] if host.rpartition(":")[2].isdigit() else host
    parts = _bare(name).split(".")
    return any(".".join(parts[start:]) in domains for start in range(len(parts)))

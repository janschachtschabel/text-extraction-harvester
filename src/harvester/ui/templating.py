"""The Jinja templates and what each of them can use.

Every template gets ``t`` and ``tn`` (texts), ``when`` (a moment), ``num``, ``size`` (of a file),
``at`` (a moment as a day and a time of the clock: "today 6:00"),
``usd`` (an amount of money), ``about`` (an estimated one),
``error`` (what a page failed with), ``warning`` (of a worker),
``wait`` (why something waits), ``address`` (a foreign address as it
can be shown), ``uri`` (a small link to what a value stands for),
``is_picture`` (whether a text is the address of a screenshot here), ``lang``,
``user`` (None before the login), ``version`` (of this service),
``guide`` (the address of a page of the user guide),
``navigation``, ``open_chat`` (the chat beside the page, or None) and ``has_chat`` (functions, since
only whole pages need them),
``here`` (the page to come back to), ``is_answer`` (whether a form was sent),
``job_over`` (whether a button for a job came too late, see
routes_jobs.py) and ``problem`` (what is wrong with the form that was sent, or None). A page
may set ``return_to`` when ``here`` is not enough, since it lacks the query.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from math import floor
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from harvester.accounts.service import Language, UserView
from harvester.chat.service import ChatService
from harvester.llm.caller import Caller
from harvester.previews.paths import is_path
from harvester.sources.search import MOST_ASKED, SearchOrder
from harvester.sources.tree import host_name
from harvester.ui.chat_column import open_chat, settle
from harvester.ui.forms import Problem
from harvester.ui.i18n import CATALOGUES, LANGUAGES, format_number, translate, translate_count
from harvester.ui.session import language_of, page_path, settings_of, visitor
from harvester.version import build


@dataclass(frozen=True)
class NavigationItem:
    """An entry of the navigation; its text is ``nav.<key>``. ``is_apart``: a line stands before
    it."""

    key: str
    path: str
    admin_only: bool = False
    is_apart: bool = False


NAVIGATION: Final = (
    NavigationItem("start", "/"),
    NavigationItem("chats", "/chats"),
    NavigationItem("orders", "/orders"),
    NavigationItem("sources", "/sources"),
    NavigationItem("jobs", "/jobs"),
    NavigationItem("metadata", "/metadata"),
    NavigationItem("workers", "/workers", admin_only=True, is_apart=True),
    NavigationItem("llm", "/llm", admin_only=True),
    NavigationItem("users", "/users", admin_only=True),
)

_GUIDE: Final = (
    "https://github.com/janschachtschabel/text-extraction-harvester/blob/main/docs/user-guide"
)
_LONGEST_SHOWN: Final = 90  # letters of an address
_LONGEST_URI: Final = 38  # beside a word; one line on a phone
_HOST: Final = re.compile(r"https?://[^/?#]*", re.IGNORECASE)
_ENCODED: Final = re.compile(r"(?:%[89a-f][0-9a-f])+", re.IGNORECASE)  # without any ASCII
# Letters that nobody sees, or that look like a sign of an address.
_TRICKY: Final = re.compile(r"^COMBINING|^MODIFIER LETTER|FILLER|VARIATION|INHERENT|CLICK")

# StrictUndefined: a misspelt name in a template is an error, not an empty text.
_ENVIRONMENT: Final = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def has_chat(request: Request, user: UserView) -> bool:
    """Whether the user sees anything of the chat: there is a model, or there are old chats.
    Asked once for each request, also for the page of an error of the database."""
    found: bool | None = getattr(request.state, "has_chat", None)
    if found is None:
        caller: Caller = request.app.state.llm_caller
        chats: ChatService = request.app.state.chats
        try:
            found = caller.state().ready or chats.list(user.id).total > 0
        except SQLAlchemyError:
            found = False
        request.state.has_chat = found
    return found


def _navigation(request: Request, user: UserView | None) -> list[NavigationItem]:
    """What ``user`` can open now; with a start password that is only the own account."""
    if user is None or user.must_change_password:
        return []
    return [
        item
        for item in NAVIGATION
        if (user.role == "admin" or not item.admin_only)
        and (item.key != "chats" or has_chat(request, user))
    ]


type Relation = Literal["ago", "ahead", "since"]


def time_words(language: Language, relation: Relation, seconds: float) -> str:
    """A span in the reader's words: "2 minutes ago", "in 2 minutes" or "for 2 minutes"."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return translate(language, f"time.{relation}.now")
    if minutes < 60:
        return translate_count(language, f"time.{relation}.minutes", minutes)
    if minutes < 24 * 60:
        return translate_count(language, f"time.{relation}.hours", minutes // 60)
    return translate_count(language, f"time.{relation}.days", minutes // (24 * 60))


def moment_element(
    language: Language,
    zone: ZoneInfo,
    now: datetime,
    moment: datetime,
    *,
    since: bool = False,
    up: bool = False,
) -> Markup:
    """``moment`` in words, with the exact time behind it. That is in the time zone of the
    settings, since the server does not know that of the reader; `ui.js` does. ``up``: a day that
    has begun counts, as for a time that something is kept for."""
    seconds = (now - moment).total_seconds()
    if since:
        words = time_words(language, "since", seconds)
    elif seconds < 0:
        if up and -seconds > _DAY:
            seconds = _DAY * floor(seconds / _DAY)
        words = time_words(language, "ahead", -seconds)
    else:
        words = time_words(language, "ago", seconds)
    return _time_element(language, zone, moment, words)


def _time_element(language: Language, zone: ZoneInfo, moment: datetime, words: str) -> Markup:
    there = moment.astimezone(zone)
    exact = translate(
        language,
        "time.exact",
        day=f"{there:%d}",
        month=f"{there:%m}",
        year=there.year,
        time=f"{there:%H:%M}",
        zone=zone.key,
    )
    element = Markup('<time datetime="{}" title="{}">{}</time>')
    return element.format(moment.isoformat(timespec="seconds"), exact, words)


_DAY: Final = 86400
_NEAR_DAYS: Final = {-1: "yesterday", 0: "today", 1: "tomorrow"}


def day_time(language: Language, zone: ZoneInfo, now: datetime, moment: datetime) -> str:
    """A moment on the clocks of the settings, as in "today 6:00"."""
    there = moment.astimezone(zone)
    time = f"{there.hour}:{there.minute:02}"
    near = _NEAR_DAYS.get((there.date() - now.astimezone(zone).date()).days)
    if near is not None:
        return translate(language, f"time.near.{near}", time=time)
    day, month = f"{there:%d}", f"{there:%m}"
    return translate(language, "time.far", day=day, month=month, year=there.year, time=time)


def clock_element(
    language: Language, zone: ZoneInfo, now: datetime, moment: datetime, *, first: bool = False
) -> Markup:
    """`day_time`; ``first``: it begins a sentence."""
    words = day_time(language, zone, now, moment)
    return _time_element(language, zone, moment, words.capitalize() if first else words)


def day_text(request: Request, moment: date) -> str:
    """A day. That of a moment is in UTC, as the days in the files are."""
    return translate(
        language_of(request),
        "time.day",
        day=f"{moment:%d}",
        month=f"{moment:%m}",
        year=moment.year,
    )


def error_text(language: Language, code: str, part: Literal["what", "do"]) -> str:
    """What happened to a page, or what to do about it. A newer worker may send a ``code`` that
    has no text yet."""
    key = f"error.{code}.{part}"
    return translate(language, key if key in CATALOGUES[language] else f"error.unknown.{part}")


@dataclass(frozen=True)
class Address:
    """An address of a page, which may be any text, as it can be shown."""

    text: str  # readable, and shortened in the middle
    link: str | None  # None: nothing that a browser should open
    shortened: bool


def _is_plain(char: str, before: str) -> bool:
    """Whether a letter, a digit or an emoji can stand in an address and be read as what it is.
    No to blanks, controls and whatever is invisible, to what looks like another sign or like a
    letter with an accent that is one sign usually, and to writing from right to left, which would
    change the order of the parts around it."""
    if char == "\ufe0f":  # it only gives the sign before it its colours
        return unicodedata.category(before or " ") == "So"
    kind = unicodedata.category(char)
    if kind == "So":
        return 0x2600 <= ord(char) <= 0x27BF or 0x1F300 <= ord(char) <= 0x1FAFF
    return (
        (kind[0] == "L" or kind == "Nd" or (kind in ("Mn", "Mc") and before.isalpha()))
        and unicodedata.bidirectional(char) in ("L", "NSM", "ON")
        and unicodedata.is_normalized("NFKC", before + char)
        and not _TRICKY.search(unicodedata.name(char, ""))
    )


def _decoded(run: re.Match[str]) -> str:
    raw, shown, at = run[0], "", 0
    for char in bytes.fromhex(raw.replace("%", "")).decode("utf-8", "surrogateescape"):
        end = at + 3 * len(char.encode("utf-8", "surrogateescape"))
        shown += char if _is_plain(char, shown[-1:]) else raw[at:end]
        at = end
    return shown


def readable_address(url: str) -> str:
    """An address with its words as words: "/über-uns" and not "/%C3%BCber-uns". Only to look at:
    links and files keep the address as it is."""
    host = _HOST.match(url)
    return url if host is None else host[0] + _ENCODED.sub(_decoded, url[host.end() :])


def address_of(url: str) -> Address:
    try:
        parts = urlsplit(url)
        safe = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        safe = False
    text = readable_address(url) if safe else url
    is_long = len(text) > _LONGEST_SHOWN
    if is_long:
        half = _LONGEST_SHOWN // 2
        text = f"{text[: half + 10]}…{text[-(half - 10) :]}"
    return Address(text, url if safe else None, is_long)


def uri_link(uri: str) -> Markup:
    """A small link to what a value stands for, with the end of a long address, which says the
    most, and all of it as the title. Nothing for what is no web address."""
    link = address_of(uri).link
    if link is None:
        return Markup("")
    host, *parts = readable_address(link).partition("://")[2].rstrip("/").split("/")
    text = "/".join((host, *parts))
    while len(text) > _LONGEST_URI and len(parts) > 1:
        parts = parts[1:]
        text = "/".join((host, "…", *parts))
    if len(text) > _LONGEST_URI:
        text = f"{text[: _LONGEST_URI - 13]}…{text[-12:]}"
    element = Markup(
        '<a class="uri" href="{}" title="{}" target="_blank" rel="noopener noreferrer">{}</a>'
    )
    return element.format(link, link, text)


def size_text(language: Language, size: int) -> str:
    """The size of a file in the reader's words."""
    for unit, bytes_ in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if size >= bytes_:
            return f"{format_number(language, size / bytes_, 1)} {unit}"
    return f"{size} B"


def guide_address(language: Language, page: str = "index") -> str:
    """Where the user guide says more: the file ``docs/user-guide/<language>/<page>.md``."""
    return f"{_GUIDE}/{language}/{page}.md"


def usd_text(language: Language, amount: Decimal) -> str:
    """An amount in US dollars, to the cent."""
    if 0 < amount < Decimal("0.01"):
        return translate(language, "money.less")
    return translate(language, "money.usd", amount=format_number(language, float(amount), 2))


def cap_text(language: Language, cap: Decimal | None) -> str:
    """As it is typed: ``5`` or ``0,50``."""
    if cap is None:
        return ""
    text = f"{cap.normalize():f}"
    if "." in text:
        text = f"{cap:.2f}" if cap == cap.quantize(Decimal("0.01")) else text
    return text.replace(".", ",") if language == "de" else text


def limit_text(language: Language, cap: Decimal) -> str:
    """A cap in US dollars, as exact as somebody has entered it."""
    return translate(language, "money.usd", amount=cap_text(language, cap))


def about_text(language: Language, amount: Decimal) -> str:
    """An amount that nobody knows exactly, as a person would say it: about 0.60 USD, about 12
    USD, less than 1 cent."""
    if amount < Decimal("0.01"):
        return usd_text(language, amount)
    size = 100 if amount < Decimal("0.095") else 10 if amount < Decimal("9.5") else 1
    if amount >= 100:
        rounded = Decimal(f"{amount:.2g}")
    else:
        rounded = (amount * size).quantize(Decimal(1), ROUND_HALF_UP) / size
    text = format_number(language, float(rounded), 0 if size == 1 else 2)
    return translate(language, "money.about", amount=text)


def wait_text(language: Language, is_admin: bool, reason: str) -> str:
    """Why something waits, and for whoever is no admin, whom to tell."""
    text = translate(language, f"wait.{reason}")
    if is_admin or not reason.startswith("no_"):
        return text
    return f"{text} {translate(language, 'queue.tell_admin')}"


def warning_text(language: Language, code: str) -> str:
    """What a worker says about a page that it has read all the same."""
    for key in (f"record_warning.{code}", f"error.{code}.what"):
        if key in CATALOGUES[language]:
            return translate(language, key)
    return translate(language, "record.other_warning", code=code)


def license_place(language: Language, code: str) -> str:
    """Where the worker has found the licence of a page."""
    key = f"license_place.{code.replace('-', '_')}"
    return translate(language, key) if key in CATALOGUES[language] else code


def search_place(language: Language, order: SearchOrder) -> str:
    """Where a search order looks for its words, and for which ones."""
    place, words = translate(language, "sources.is_search"), ", ".join(order.terms)
    if 0 < len(order.allowed) <= MOST_ASKED:
        sites = ", ".join(host_name(one) for one in order.allowed)
        place = translate(language, "sources.is_search_in", sites=sites)
    return f"{place}: {words}"


def render(
    request: Request,
    template: str,
    /,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    problem: Problem | None = None,
    **context: Any,
) -> Response:
    """The page ``template`` in the language of the visitor. A ``problem`` brings its own status
    and headers."""
    if problem is not None:
        status_code, headers = problem.status, problem.headers
    language = language_of(request)
    user = visitor(request)
    now: datetime = request.app.state.now()
    zone = settings_of(request).zone
    values = {
        "t": partial(translate, language),
        "tn": partial(translate_count, language),
        "when": partial(moment_element, language, zone, now),
        "at": partial(clock_element, language, zone, now),
        "num": partial(format_number, language),
        "error": partial(error_text, language),
        "address": address_of,
        "uri": uri_link,
        "search_place": partial(search_place, language),
        "size": partial(size_text, language),
        "usd": partial(usd_text, language),
        "limit": partial(limit_text, language),
        "about": partial(about_text, language),
        "guide": partial(guide_address, language),
        "is_picture": is_path,
        "wait": partial(wait_text, language, user is not None and user.role == "admin"),
        "warning": partial(warning_text, language),
        "license_place": partial(license_place, language),
        "now": now,
        "lang": language,
        "languages": LANGUAGES,
        "version": build(),
        "user": user,
        "navigation": partial(_navigation, request, user),
        "open_chat": partial(open_chat, request),
        "has_chat": lambda: user is not None and has_chat(request, user),
        "here": page_path(request),
        "is_answer": request.method != "GET",
        "job_over": request.query_params.get("note") == "job_over",
        "problem": problem,
        **context,
    }
    content = _ENVIRONMENT.get_template(template).render(values)
    return settle(request, HTMLResponse(content, status_code, headers))

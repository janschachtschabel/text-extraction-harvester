"""Addresses of pages: cleaned, compared and put into the tree. No calls, no database."""

import re
from ipaddress import AddressValueError, IPv4Address, IPv6Address
from typing import Final
from urllib.parse import unquote, urlsplit

import httpx

from harvester.workers.client import MAX_URL_LENGTH

MAX_LEVELS: Final = 8  # directories below the host that the tree tells apart
_HOST: Final = re.compile(r"[a-z0-9_]([a-z0-9._-]*[a-z0-9_])?")
_ESCAPE: Final = re.compile(r"%[0-9a-fA-F]{2}")
_TRACKING: Final = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid"})
_BETWEEN_WORDS: Final = re.compile(r"[\W_]+")
_ENDING: Final = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def clean_url(raw: str) -> str | None:
    """The address in the form in which it is stored and read, or None if it is none that a
    worker can read. ``https://`` is added to a bare host name."""
    raw = raw.strip()
    if not raw or len(raw) > MAX_URL_LENGTH or not raw.isprintable():
        return None
    scheme, separator, rest = raw.partition("://")
    bare = not separator or not scheme.isalpha()  # the second: "example.org/?to=https://..."
    if bare:
        scheme, rest = "https", raw.removeprefix("//")
    elif scheme.lower() not in ("http", "https"):
        return None
    try:
        url = httpx.URL(f"{scheme}://{rest}")  # lower case, punycode, escapes, no dots in the path
        port = url.port
        host = url.raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, UnicodeDecodeError, UnicodeEncodeError):
        return None
    if url.userinfo or (port is not None and not 0 < port < 65536):
        return None
    if ":" in host:
        if not _is_ipv6(host):
            return None
        host = f"[{host}]"
    elif len(host) > 253 or not _HOST.fullmatch(host) or (bare and not _is_public_name(host)):
        return None
    clean = f"{url.scheme}://{host}{'' if port is None else f':{port}'}{url.raw_path.decode()}"
    fragment = str(url).partition("#")[2]
    if fragment.startswith(("/", "!")):  # the page of an application in the browser
        clean += f"#{fragment}"
    return clean if len(clean) <= MAX_URL_LENGTH else None


def _is_ipv6(host: str) -> bool:
    try:
        address = IPv6Address(host)
    except AddressValueError:
        return False
    return address.scope_id is None  # which means something only on one computer


def _is_public_name(host: str) -> bool:
    """Whether a text without a scheme can be meant as an address: not a word or a number."""
    if not host.rpartition(".")[2].isdigit():
        return "." in host
    try:
        IPv4Address(host)
    except AddressValueError:
        return False
    return True


def _site(url: str) -> str:
    """The host of a cleaned address without ``www.``, and its port if it is a special one."""
    parts = urlsplit(url)
    site = parts.netloc.removesuffix(":443" if parts.scheme == "https" else ":80")
    short = site.removeprefix("www.")
    return short if "." in short else site


def _same_escapes(text: str) -> str:
    return _ESCAPE.sub(lambda found: found[0].upper(), text)


def _is_tracking(parameter: str) -> bool:
    name = parameter.partition("=")[0].lower()
    return name.startswith("utm_") or name in _TRACKING


def without_tracking(url: str) -> str:
    """The address without the parameters that only say where a visitor comes from. It may be any
    text."""
    head, mark, rest = url.partition("?")
    if not mark:
        return url
    query, hash_, fragment = rest.partition("#")
    kept = "&".join(
        one for one in query.split("&") if not _is_tracking(one) and not one.startswith("mc_")
    )
    return f"{head}{'?' if kept else ''}{kept}{hash_}{fragment}"


def url_key(url: str) -> str:
    """What two addresses of the same page have in common. ``url`` has been cleaned."""
    parts = urlsplit(url)
    query = "&".join(one for one in parts.query.split("&") if one and not _is_tracking(one))
    key = _site(url) + parts.path.rstrip("/")
    if query:
        key += f"?{query}"
    if parts.fragment:
        key += f"#{parts.fragment}"
    return _same_escapes(key)


def node_of(url: str) -> str:
    """The place of a page in the tree: its host and the directory of its path, for example
    ``example.org/artikel/``. A slash at the end makes no directory: many websites write one after
    every page, and each page would be a directory of its own. ``url`` has been cleaned."""
    path = urlsplit(url).path.rstrip("/")
    folders = [one for one in path.split("/")[:-1] if one][:MAX_LEVELS]
    return _same_escapes("/".join([_site(url), *folders, ""]))


def name_of(url: str) -> str:
    """How a source with this start address is called, unless its user says something else."""
    parts = urlsplit(url)
    path = unquote(parts.path).rstrip("/")
    host = parts.hostname or ""
    return f"{host}{path}" if path.isprintable() else host


def words_of(url: str) -> str:
    """The readable words at the end of an address, for a page without a title."""
    parts = urlsplit(url)
    last = next((one for one in reversed(parts.path.split("/")) if one), "")
    words = f"{_ENDING.sub('', unquote(last))} {unquote(parts.query)}"
    return _BETWEEN_WORDS.sub(" ", words).strip() or parts.netloc

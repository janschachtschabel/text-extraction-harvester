"""The one reader for Creative Commons licences: names, short forms and addresses. Nothing is
guessed: a text that says anything else beside the licence is not read as one."""

import re
from dataclasses import dataclass
from typing import Final

from harvester.metadata.vocabulary import fold

VERSIONS: Final = frozenset({"1.0", "2.0", "2.1", "2.5", "3.0", "4.0"})
_MAX_LENGTH: Final = 500

_SEP: Final = r"[ _/,-]*"
_VERSION: Final = r"(?:[ _(-]*(?:version |v\.? ?)?(?P<version>\d\.\d)(?![\d.]*\d))?"
_COUNTRIES: Final = (  # with a version of their own, as in the addresses
    "am ar at au az be bg br ca ch cl cn co cr cz de dk ec ee eg es fi fr ge gr gt hk hr hu ie igo "
    "il in it jo jp kr lu lv mk mt mx my ng nl no nz pe ph pl pr pt ro rs scotland se sg si th tw "
    "ua ug uk us ve vn za germany deutschland austria österreich switzerland schweiz"
)
_PORT: Final = rf"(?P<port>{'|'.join(_COUNTRIES.split())})(?!\w)"
_NC: Final = r"non[ -]?commercial|nicht[ -]?kommerziell\w*|keine kommerzielle nutzung"
_SA: Final = r"share[ -]?alike|weitergabe unter gleichen bedingungen"
_ND: Final = r"no[ -]?deriv(?:ative)?s?(?: works)?|keine[ -]bearbeitung(?:en)?"
_WORDS: Final = {"NC": _NC, "SA": _SA, "ND": _ND}

# For texts from `fold`. Each match is taken out before the next pattern looks.
_ADDRESS: Final = re.compile(
    r"(?<![\w.-])(?:(?:https?:)?//)?(?:www\.)?creativecommons\.org/"
    r"(?:licen[sc]es/by(?P<more>(?:-(?:nc|sa|nd))*)|publicdomain/(?P<zero>zero))"
    rf"(?:/(?P<version>\d\.\d))?(?:/{_PORT})?(?:/(?:deed|legalcode)[\w.-]*)?"
    r"/?(?:[?#][^\s)]*)?(?=[\s).,;]|$)"
)
_LONG: Final = re.compile(
    rf"(?P<commons>(?<!\w)creative commons {_SEP})?(?<!\w)(?:attribution|namensnennung)"
    rf"(?P<more>(?:{_SEP}(?:{_NC}|{_SA}|{_ND}))*)(?!\w){_VERSION}(?: {_PORT})?"
)
_SHORT: Final = re.compile(
    rf"(?<![\w-])(?:cc|creative commons){_SEP}by(?P<more>(?:{_SEP}(?:nc|sa|nd))*)"
    rf"(?![^\W_]){_VERSION}(?:[ -]{_PORT})?"
)
_ZERO: Final = re.compile(
    r"(?<![\w-])(?:cc[ _-]?(?P<zero>0|zero)|creative commons zero)(?!\w)"
    rf"{_VERSION}"
)
_FILLERS: Final = frozenset(
    re.findall(
        r"\w+",
        "a an cc commons content creative der die diese dieser dieses einer generic inhalt inhalte "
        "international is ist licence license licensed lizenz lizenziert steht stehen the this "
        "under universal unported unter werk work",
    )
)
_ONLY_VERSION: Final = re.compile(r"(?:version |v\.? ?)?(\d)(\.\d)?")
_NO_ANSWERS: Final = frozenset(
    (
        *("keine", "keine angabe", "nein", "nicht angegeben", "no", "none", "not specified"),
        *("null", "unbekannt", "unknown"),
    )
)


@dataclass(frozen=True)
class License:
    key: str  # as WLO writes it: CC_BY_SA
    version: str | None
    is_port: bool = False  # made for one country, which ``version`` does not say


def read_license(text: str) -> License | None:
    """The one licence that the text names; None if there is none, more than one, one that does
    not exist, or something else beside it, such as an exception."""
    if len(text) > _MAX_LENGTH:
        return None
    rest = fold(text)
    keys: set[str] = set()
    versions: set[str] = set()
    is_port = False
    named = "creative commons" in rest

    for pattern in (_ADDRESS, _LONG, _ZERO, _SHORT):
        for found in pattern.finditer(rest):
            parts = found.groupdict()
            version = parts["version"]
            if pattern is _LONG and not (version or named or keys):
                return None  # "Namensnennung" alone may be anything
            more = _more(parts.get("more") or "", in_words=pattern is _LONG)
            is_zero = pattern is _ZERO or bool(parts.get("zero"))
            known = {"1.0"} if is_zero else VERSIONS
            if {"SA", "ND"} <= more or (version and version not in known):
                return None
            words = ["0"] if is_zero else ["BY", *(one for one in _WORDS if one in more)]
            keys.add("_".join(["CC", *words]))
            versions |= {version} if version else set()
            is_port |= bool(parts.get("port"))
        rest = pattern.sub(" ", rest)
    if keys == {"CC_0"}:
        rest = rest.replace("public domain dedication", " ")
    others = set(re.findall(r"\w+", rest))
    if len(keys) != 1 or len(versions) > 1 or not others <= _FILLERS:
        return None
    return License(keys.pop(), next(iter(versions), None), is_port)


def _more(text: str, *, in_words: bool) -> set[str]:
    if in_words:
        return {name for name, words in _WORDS.items() if re.search(words, text)}
    return set(re.findall("NC|SA|ND", re.sub(r"[ _/,-]", "", text).upper()))


def read_version(text: str) -> str | None:
    """The version that stands alone, also as the "4" that Excel makes of it, or in a licence."""
    alone = _ONLY_VERSION.fullmatch(fold(text))
    if alone:
        version = alone[1] + (alone[2] or ".0")
        return version if version in VERSIONS else None
    found = read_license(text)
    return found.version if found else None


def is_statement(text: str) -> bool:
    """Whether a text in the place of a licence says anything, and not "-" or "unknown"."""
    words = fold(text)
    return bool(re.search(r"[^\W\d_]{2}", words)) and words.strip(" .") not in _NO_ANSWERS

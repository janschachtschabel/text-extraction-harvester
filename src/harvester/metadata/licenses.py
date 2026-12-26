"""The one reader for Creative Commons licences: names, short forms and addresses. Nothing is
guessed: `read_license` takes a text that says anything else beside the licence for none, and
`license_in`, which is for sentences, one that may name another licence or a part of it."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import chain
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
    r"/?(?:[?#][^\s)]*)?(?=[\s).,;:!>\]\"'*|]|$)"
)
_OTHER_ADDRESS: Final = re.compile(r"(?:(?:https?:)?//|www\.)[^\s<>()\[\]\"|]+")
_CC_ADDRESS: Final = re.compile(r"creativecommons\.org/(?:licen[sc]es|publicdomain)/")
_LONG: Final = re.compile(
    rf"(?P<commons>(?<!\w)creative[ -]commons {_SEP})?(?<!\w)(?:attribution|namensnennung)"
    rf"(?P<more>(?:{_SEP}(?:{_NC}|{_SA}|{_ND}))*)(?!\w){_VERSION}(?: {_PORT})?"
)
_SHORT: Final = re.compile(
    rf"(?<![\w-])(?:cc|creative[ -]commons){_SEP}by(?P<more>(?:{_SEP}(?:nc|sa|nd))*)"
    rf"(?![^\W_]){_VERSION}(?:[ -]{_PORT})?"
)
_ZERO: Final = re.compile(
    r"(?<![\w-])(?:cc[ _-]?(?P<zero>0|zero)|creative[ -]commons zero)(?!\w)"
    rf"{_VERSION}"
)
# After the licences are taken out: one of them goes on, or has a limit.
_LEFT: Final = re.compile(rf"(?<!\w)(?:nc|sa|nd|{_NC}|{_SA}|{_ND})(?!\w)")
_FILLERS: Final = frozenset(
    re.findall(
        r"\w+",
        "a an cc commons content creative der die diese dieser dieses einer generic inhalt inhalte "
        "international is ist licence license licensed lizenz lizenziert steht stehen the this "
        "under universal unported unter werk work",
    )
)
_ONLY_VERSION: Final = re.compile(r"(?:version |v\.? ?)?(\d)(\.\d)?")
_MARK: Final = re.compile(
    r"(?:cc[ _-]*)?(?:pdm|public[ _-]domain[ _-]mark)(?:[ _-]*(?P<version>1\.0))?"
)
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

    @property
    def name(self) -> str:
        """As people write it: ``CC BY-SA 4.0``."""
        parts = self.key.split("_")[1:]
        name = "CC0" if parts == ["0"] else f"CC {'-'.join(parts)}"
        return f"{name} {self.version}" if self.version else name

    @property
    def address(self) -> str | None:
        """Its page at Creative Commons; None: which one it is is not known."""
        if self.version is None or self.is_port:
            return None
        kind = "-".join(self.key.split("_")[1:]).lower()
        path = "publicdomain/zero" if kind == "0" else f"licenses/{kind}"
        return f"https://creativecommons.org/{path}/{self.version}/"


def read_license(text: str) -> License | None:
    """The one licence that the text names; None if there is none, more than one, one that does
    not exist, or something else beside it, such as an exception."""
    if len(text) > _MAX_LENGTH:
        return None
    folded = fold(text)
    found, rest = _taken_out(folded, strict=True)
    license_ = _one(found)
    if license_ and license_.key == "CC_0":
        rest = rest.replace("public domain dedication", " ")
    return license_ if set(re.findall(r"\w+", rest)) <= _FILLERS else None


def license_address(text: str, version: str | None) -> str | None:
    """The page at Creative Commons of a licence and the version that another field has. None if
    the version is not known, or if there is no such licence in that version for all countries."""
    if mark := _MARK.fullmatch(fold(text)):
        is_known = (mark["version"] or version) == "1.0"
        return "https://creativecommons.org/publicdomain/mark/1.0/" if is_known else None
    named = read_license(text)
    if named is None or named.is_port:
        return None
    # Read once more, since a licence has only some of the versions.
    whole = read_license(f"{replace(named, version=None).name} {named.version or version or ''}")
    # 2.1 is there for single countries only, and that of 1.0 has its parts in another order.
    is_odd = whole and (whole.version == "2.1" or whole.name == "CC BY-NC-ND 1.0")
    return whole.address if whole and not is_odd else None


def license_in(text: str) -> License | None:
    """The one licence that a sentence names among other words; None if there is none, more than
    one, or one that is not clear. What the other words say of it is not looked at."""
    found, rest = _taken_out(fold(text), strict=False)
    return None if _LEFT.search(rest) else _one(found)


def without_licenses(text: str) -> str:
    """The folded text with spaces in the place of its licences and addresses."""
    return _taken_out(text, strict=False)[1]


def license_places(text: str) -> Iterator[tuple[int, int]]:
    """Where a folded text may name a licence, in no order; the same one may come twice."""
    found = chain.from_iterable(one.finditer(text) for one in (_ADDRESS, _LONG, _ZERO, _SHORT))
    return (one.span() for one in found)


def place_of(words: str, text: str) -> tuple[int, int] | None:
    """Where whole words stand in a text, both folded: a licence that is no Creative Commons one."""
    found = re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text) if words else None
    return found.span() if found else None


def _one(found: list[License | None]) -> License | None:
    """What all of them are together. None among them is one that does not exist."""
    known = [one for one in found if one]
    versions = {one.version for one in known if one.version}
    if len(known) < len(found) or len({one.key for one in known}) != 1 or len(versions) > 1:
        return None
    return License(known[0].key, next(iter(versions), None), any(one.is_port for one in known))


def _taken_out(rest: str, *, strict: bool) -> tuple[list[License | None], str]:
    """The licences of a folded text, and the text with spaces in their place."""
    licenses: list[License | None] = []
    named = bool(re.search("creative[ -]commons", rest)) or (
        not strict and bool(_SHORT.search(rest))
    )

    for pattern in (_ADDRESS, _LONG, _ZERO, _SHORT):

        def take(found: re.Match[str], pattern: re.Pattern[str] = pattern) -> str:
            parts = found.groupdict()
            version, more = parts["version"], parts.get("more") or ""
            if pattern is _LONG and not version:
                # "Namensnennung" alone may be anything.
                if strict and not (named or licenses):
                    licenses.append(None)
                elif not strict and not (parts["commons"] or (more and (named or licenses))):
                    return found[0]
            licenses.append(_license(parts, pattern))
            return " " * len(found[0])

        rest = pattern.sub(take, rest)
        if pattern is _ADDRESS and not strict:
            for found in _OTHER_ADDRESS.finditer(rest):
                if _CC_ADDRESS.search(found[0]):
                    licenses.append(None)
            rest = _OTHER_ADDRESS.sub(lambda found: " " * len(found[0]), rest)
    return licenses, rest


def _license(parts: dict[str, str | None], pattern: re.Pattern[str]) -> License | None:
    version = parts["version"]
    more = _more(parts.get("more") or "", in_words=pattern is _LONG)
    is_zero = pattern is _ZERO or bool(parts.get("zero"))
    known = {"1.0"} if is_zero else VERSIONS
    if {"SA", "ND"} <= more or (version and version not in known):
        return None
    words = ["0"] if is_zero else ["BY", *(one for one in _WORDS if one in more)]
    return License("_".join(["CC", *words]), version, bool(parts.get("port")))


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

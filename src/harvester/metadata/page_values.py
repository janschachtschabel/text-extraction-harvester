"""What a page says about itself, as the ``page_sources`` of a field name it.

Nobody has checked the page data of a worker, so everything here may be of another kind than
expected, and is left out then.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from harvester.metadata.definition import PageSource

_MAX_DEPTH: Final = 5
# Where the word for an object is, the best one first. `name` and `@id` are of schema.org,
# `prefLabel` and `id` of the profile for educational resources (AMB).
_WORDS: Final = ("@value", "name", "prefLabel", "de", "en", "@id", "id", "url")
_LRMI: Final[Mapping[str, tuple[str, ...]]] = {
    "educational_level": ("educationalLevel", "educationalAlignment"),
    "resource_type": ("learningResourceType",),
    "audience": ("audience", "educationalRole"),
}
_LICENSES: Final = ("license", "license_version", "custom_license")
_ZERO: Final = re.compile(r"CC[ -]?0(?:-(?P<version>\d\.\d))?", re.IGNORECASE)
_CC: Final = re.compile(
    r"(?:https?://(?:www\.)?creativecommons\.org/licenses/|CC[ _-]*)BY"
    r"(?P<more>(?:[ _-]+(?:NC|SA|ND))*)(?:[ _/-]+(?P<version>\d\.\d))?/?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Facts:
    """What is stored of a page. The last three go by the keys of the fields."""

    url: str
    final_url: str | None = None
    page_data: Mapping[str, Any] = field(default_factory=dict)
    imported: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # cells by column
    selected: Mapping[str, Any] = field(default_factory=dict)
    fixed: Mapping[str, Any] = field(default_factory=dict)


def read(source_name: PageSource, facts: Facts) -> tuple[Any, str] | None:
    """The raw value and where it was: the name in the page data, the property of LRMI, or for a
    licence the ``source`` that the worker names, such as ``rel-license``."""
    if source_name in _LICENSES:
        declared = _license(facts)
        raw = _license_parts(declared).get(source_name)
        return (raw, _text(declared.get("source"))) if raw and not _is_doubtful(declared) else None
    if source_name in _LRMI:
        return _lrmi(source_name, facts)
    if source_name == "url":
        return (facts.final_url, "final_url") if facts.final_url else (facts.url, "url")
    if source_name in ("image", "image_origin"):
        images = _listed(facts.page_data.get("images"))
        urls = (_text(one.get("url")) for one in images if isinstance(one, dict))
        url = next(filter(None, urls), None)
        return (url if source_name == "image" else "page", "images") if url else None
    raw = facts.page_data.get(source_name)
    words = [raw] if isinstance(raw, str) else [one for one in _listed(raw) if _text(one)]
    return (raw if isinstance(raw, str) else words, source_name) if any(words) else None


def doubt(source_name: PageSource, facts: Facts) -> str | None:
    """A licence that the page names, but perhaps not for itself: a note and no value."""
    declared = _license(facts)
    if not _is_doubtful(declared) or source_name not in _license_parts(declared):
        return None
    return next(filter(None, (_text(declared.get(name)) for name in ("id", "label", "url"))), None)


# Licences


def _license(facts: Facts) -> Mapping[str, Any]:
    declared = facts.page_data.get("license")
    return declared if isinstance(declared, dict) else {}


def _is_doubtful(declared: Mapping[str, Any]) -> bool:
    """Whether it was only mentioned in the footer, or is the link below a picture, which the
    worker trusts less than another link."""
    how = (declared.get("source"), declared.get("confidence"))
    return how[1] == "low" or how == ("rel-license", "medium")


def _license_parts(declared: Mapping[str, Any]) -> dict[str, str]:
    """``license`` as WLO writes it, with the ``license_version`` if there is one, or the
    ``custom_license``. The worker gives an id only to a licence with a version."""
    id_, label, url = (_text(declared.get(name)) for name in ("id", "label", "url"))
    for text in [id_] if id_ else [label, url]:
        zero, other = _ZERO.fullmatch(text), _CC.fullmatch(text)
        more = set(re.findall("NC|SA|ND", other["more"].upper())) if other else set()
        found = zero or other
        if found is None or {"SA", "ND"} <= more:
            continue
        words = ["0"] if zero else ["BY", *(one for one in ("NC", "SA", "ND") if one in more)]
        version = {"license_version": found["version"]} if found["version"] else {}
        return {"license": "_".join(["CC", *words])} | version
    words = list(filter(None, (label or id_, url)))
    return {"custom_license": ", ".join(words)} if words else {}


# LRMI


def _lrmi(source_name: PageSource, facts: Facts) -> tuple[Any, str] | None:
    declared = facts.page_data.get("lrmi")
    for name in _LRMI[source_name]:
        value = declared.get(name) if isinstance(declared, dict) else None
        if name == "educationalAlignment":
            value = [
                one.get("targetName")
                for one in (value if isinstance(value, list) else [value])
                if isinstance(one, dict) and one.get("alignmentType") == "educationalLevel"
            ]
        words = _words(value, ("educationalRole", "audienceType") if name == "audience" else ())
        if words:
            return words, name
    return None


def _words(value: object, first: tuple[str, ...] = (), depth: int = 0) -> list[str]:
    """The texts of a property: itself, those of a list, or of an object the best word, which is
    in one of the places ``first`` or in one of `_WORDS`."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if depth == _MAX_DEPTH:
        return []
    if isinstance(value, list):
        return [word for one in value for word in _words(one, first, depth + 1)]
    if not isinstance(value, dict):
        return []
    inner = value.get("properties")
    if isinstance(inner, dict):  # microdata
        value = inner
    # "http://schema.org/name" is "name", too.
    parts = {re.split(r"[/#:]", str(key))[-1]: value[key] for key in value}
    found = (_words(parts.get(name), first, depth + 1) for name in (*first, *_WORDS))
    return next(filter(None, found), [])


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _listed(value: object) -> list[Any]:
    return value if isinstance(value, list) else []

"""What a page says about itself, as the ``page_sources`` of a field name it.

Nobody has checked the page data of a worker, so everything here may be of another kind than
expected, and is left out then.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from harvester.metadata.definition import PageSource
from harvester.metadata.licenses import License, read_license
from harvester.metadata.values import ScreenshotPath, Word, is_address
from harvester.previews.paths import SCREENSHOTS, PreviewMode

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


@dataclass(frozen=True)
class Facts:
    """What is stored of a page. All after ``page_data`` go by the keys of the fields, the
    ``answers`` of the LLM first by the stage of the question. An answer has the ``value``, the
    ``quote`` that proves it, the ``model``, and a ``note`` about what was left out."""

    url: str
    final_url: str | None = None
    page_data: Mapping[str, Any] = field(default_factory=dict)
    imported: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # cells by column
    selected: Mapping[str, Any] = field(default_factory=dict)
    fixed: Mapping[str, Any] = field(default_factory=dict)
    answers: Mapping[str, Mapping[str, Mapping[str, Any]]] = field(default_factory=dict)
    screenshot: str | None = None  # its address on this server
    # As in `Source`: which of the page's own image and the screenshot counts.
    preview: PreviewMode = "page"
    # As in `Source`: what found words mean, by the keys of the fields.
    value_map: Mapping[str, Mapping[str, str | None]] = field(default_factory=dict)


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
        image = _image(facts)
        if image is None:
            return None
        url, origin, detail = image
        return (url if source_name == "image" else origin, detail)
    raw = facts.page_data.get(source_name)
    words = [raw] if isinstance(raw, str) else [one for one in _listed(raw) if _text(one)]
    return (raw if isinstance(raw, str) else words, source_name) if any(words) else None


def _image(facts: Facts) -> tuple[str, str, str] | None:
    """The address of the image, whether it is of the page or a screenshot, and the detail."""
    if facts.preview == "none":
        return None
    url = own_image(facts.page_data)
    shot = facts.screenshot if facts.preview in SCREENSHOTS else None
    if shot and (facts.preview == "screenshot" or url is None):
        return ScreenshotPath(shot), "screenshot", "screenshot"
    return (url, "page", "images") if url else None


def own_image(page_data: Mapping[str, Any]) -> str | None:
    """The first image of the page with an address that a field takes. A page without one is
    one that needs a screenshot."""
    images = _listed(page_data.get("images"))
    urls = (_text(one.get("url")) for one in images if isinstance(one, dict))
    return next(filter(is_address, urls), None)


def doubt(source_name: PageSource, facts: Facts) -> str | None:
    """A licence that the page names, but perhaps not for itself: a note and no value."""
    declared = _license(facts)
    if not _is_doubtful(declared) or source_name not in _license_parts(declared):
        return None
    return next(filter(None, (_text(declared.get(name)) for name in ("id", "label", "url"))), None)


def port(facts: Facts) -> str | None:
    """How the page names its licence, if that is one that was made for one country."""
    declared = _license(facts)
    texts = [_text(declared.get(name)) for name in ("url", "label")]
    if _is_doubtful(declared) or "license_version" not in _license_parts(declared):
        return None
    return next((one for one in texts if (read := read_license(one)) and read.is_port), None)


# Licences


def declared_license(facts: Facts) -> tuple[License, list[str]] | None:
    """The Creative Commons licence that the page declares for itself, and how it writes that:
    the best way first."""
    declared = _license(facts)
    parts = _license_parts(declared)
    if "license" not in parts or _is_doubtful(declared):
        return None
    texts = list(filter(None, (_text(declared.get(name)) for name in ("url", "label", "id"))))
    texts = [one for one in texts if (known := read_license(one)) and known.key == parts["license"]]
    version = parts.get("license_version")
    return License(parts["license"], version, port(facts) is not None), texts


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
    ``custom_license``. The worker gives an id only to a licence with a version. Without one the
    address counts, and the label only adds the version."""
    id_, label, url = (_text(declared.get(name)) for name in ("id", "label", "url"))
    found = [one for one in map(read_license, [id_] if id_ else [url, label]) if one]
    if found:
        same = (one.version for one in found if one.key == found[0].key)
        version = next(filter(None, same), None)
        return {"license": found[0].key} | ({"license_version": version} if version else {})
    words = list(filter(None, (label or id_, url)))
    return {"custom_license": ", ".join(words)} if words else {}


# LRMI


def _lrmi(source_name: PageSource, facts: Facts) -> tuple[Any, str] | None:
    declared = facts.page_data.get("lrmi")
    for name in _LRMI[source_name]:
        value = declared.get(name) if isinstance(declared, dict) else None
        if name == "educationalAlignment":
            value = [
                {"name": one.get("targetName"), "url": one.get("targetUrl")}
                for one in (value if isinstance(value, list) else [value])
                if isinstance(one, dict) and one.get("alignmentType") == "educationalLevel"
            ]
        words = _words(value, ("educationalRole", "audienceType") if name == "audience" else ())
        if words:
            return words, name
    return None


def _words(value: object, first: tuple[str, ...] = (), depth: int = 0) -> list[str]:
    """The texts of a property: itself, those of a list, or of an object the best word, which is
    in one of the places ``first`` or in one of `_WORDS`, together with its other ones."""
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
    places = [_words(parts.get(name), first, depth + 1) for name in (*first, *_WORDS)]
    found = [one for one in places if one]
    if not found or len(found[0]) > 1:  # nothing, or several things
        return found[0] if found else []
    every = [word for words in found for word in words]
    others = [other for word in every for other in (word, *getattr(word, "others", ()))]
    return [Word(every[0], tuple(others[1:]))]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _listed(value: object) -> list[Any]:
    return value if isinstance(value, list) else []

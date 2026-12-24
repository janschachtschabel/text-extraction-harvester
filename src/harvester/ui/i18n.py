"""The languages of the web interface: the catalogues ``locales/en.json`` and ``de.json`` (flat
dotted keys, plain text with ``{name}`` placeholders) and the choice of a language.

A text with a number has two keys, ``<key>.one`` and ``<key>.other`` (`translate_count`).
"""

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from harvester.accounts.service import Language

LANGUAGES: Final[tuple[Language, ...]] = ("de", "en")

_LOCALES: Final = Path(__file__).parent / "locales"
_PLACEHOLDER: Final = re.compile(r"\{([a-z_]+)\}")


def read_catalogue(text: str) -> dict[str, str]:
    """`ValueError` for a key that is there twice, of which JSON would drop the first."""

    def unique(pairs: list[tuple[str, str]]) -> dict[str, str]:
        texts = dict(pairs)
        if len(texts) < len(pairs):
            names = [key for key, _ in pairs]
            raise ValueError(f"twice: {sorted({key for key in names if names.count(key) > 1})}")
        return texts

    texts: dict[str, str] = json.loads(text, object_pairs_hook=unique)
    return texts


# Loaded once, at import.
CATALOGUES: Final[Mapping[Language, Mapping[str, str]]] = {
    language: read_catalogue((_LOCALES / f"{language}.json").read_text(encoding="utf-8"))
    for language in LANGUAGES
}


def known_language(value: str | None) -> Language | None:
    """``value`` when it is a language of the interface."""
    return next((language for language in LANGUAGES if language == value), None)


def translate(language: Language, key: str, /, **params: object) -> str:
    """The text of ``key``, or the key itself when there is none. Each placeholder is replaced
    by its value, which is never read for placeholders again."""
    text = CATALOGUES[language].get(key, key)
    return _PLACEHOLDER.sub(lambda match: str(params.get(match[1], match[0])), text)


def translate_count(language: Language, key: str, count: int, /, **params: object) -> str:
    """The text ``<key>.one`` for 1, ``<key>.other`` for any other number."""
    number = format_number(language, count)
    return translate(
        language, f"{key}.one" if count == 1 else f"{key}.other", count=number, **params
    )


def format_number(language: Language, value: float, digits: int = 0) -> str:
    """``value`` as it is written in the language: 1,234.5 or 1.234,5."""
    text = f"{value:,.{digits}f}"
    return text.translate(str.maketrans(",.", ".,")) if language == "de" else text


def _quality(parameters: list[str]) -> float:
    """The ``q`` of an entry of ``Accept-Language``: 1 without one, 0 for a malformed one."""
    for parameter in parameters:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "q":
            try:
                quality = float(value)
            except ValueError:
                return 0
            return quality if 0 <= quality <= 1 else 0
    return 1


def negotiate(accept_language: str | None, default: Language) -> Language:
    """The language that ``Accept-Language`` ranks highest (``de-AT`` counts as ``de``), else
    ``default``."""
    best = default
    best_quality = 0.0
    for entry in (accept_language or "").split(","):
        tag, *parameters = entry.split(";")
        language = known_language(tag.strip().split("-")[0].lower())
        quality = _quality(parameters)
        if language is not None and quality > best_quality:
            best, best_quality = language, quality
    return best

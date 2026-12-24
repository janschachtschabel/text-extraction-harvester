"""The text of a page, cut to the number of tokens that a profile allows."""

import re
from typing import Final

_PER_TOKEN: Final = 3.5  # characters, of German text in the usual models
_START: Final = 0.6
_END: Final = 0.15
_GAP: Final = "[...]"
_HEADING: Final = re.compile(r"^#{1,6} .*$", re.MULTILINE)


def fit(text: str, tokens: int) -> str:
    """The whole text if it fits; else its start, the headings after that, and its end, each cut
    between two paragraphs, with ``[...]`` where something is missing."""
    limit = int(tokens * _PER_TOKEN)
    if len(text) <= limit:
        return text
    start = _until(text[: int(limit * _START)])
    end = _from(text[len(text) - int(limit * _END) :])
    gap = f"\n\n{_GAP}\n\n"
    room = limit - len(start) - len(end) - 2 * len(gap)
    headings: list[str] = []
    for found in _HEADING.finditer(text, len(start), len(text) - len(end)):
        room -= len(found[0]) + 2
        if room < 0:
            break
        headings.append(found[0])
    parts = [start, "\n\n".join(headings), end]
    return gap.join(one for one in parts if one)[:limit]


def _until(text: str) -> str:
    """Up to the last paragraph, line or word that is whole; not much shorter, though."""
    for sign in ("\n\n", "\n", " "):
        place = text.rfind(sign)
        if place > len(text) * 0.8:
            return text[:place].rstrip() or text
    return text


def _from(text: str) -> str:
    """From the first paragraph, line or word that is whole."""
    for sign in ("\n\n", "\n", " "):
        place = text.find(sign)
        if 0 <= place < len(text) * 0.2:
            return text[place:].lstrip() or text
    return text

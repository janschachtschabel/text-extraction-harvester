"""Plain text from the Markdown that a worker has returned, for whoever wants no signs in it."""

import re
from collections.abc import Callable
from typing import Final

_FENCE: Final = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING: Final = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_QUOTE: Final = re.compile(r"(?: {0,3}> ?)+")
_BULLET: Final = re.compile(r"([ \t]*)[*+][ \t]+")
_CODE: Final = re.compile(r"`([^`\n]+)`")
_ESCAPED: Final = re.compile(r"\\([!-/:-@\[-`{-~])")
_TARGET: Final = r"\((?:[^()\s]|\([^()\s]*\))*(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'))?\)"
_IMAGE: Final = re.compile(r"!\[([^\[\]]*)\]" + _TARGET)
_LINK: Final = re.compile(r"\[([^\[\]]*)\]" + _TARGET)
_AUTOLINK: Final = re.compile(r"<((?:https?://|mailto:)[^<>\s]+)>")
_ADDRESS: Final = re.compile(r"(?:https?://|www\.)[^\s<>]+")
_ITALIC: Final = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+)(?<!\s)\*(?![\w*])")
_ITALIC_TOO: Final = re.compile(r"(?<!\w)_(?=[^\s_])([^_\n]+)(?<!\s)_(?!\w)")
_BOLD: Final = re.compile(r"\*\*(?=\S)([^*\n]+)(?<!\s)\*\*")
_BOLD_TOO: Final = re.compile(r"(?<!\w)__(?=\S)([^_\n]+)(?<!\s)__(?!\w)")
_STRUCK: Final = re.compile(r"~~(?=\S)([^~\n]+)(?<!\s)~~")
_EMPHASES: Final = (_ITALIC, _ITALIC_TOO, _BOLD, _BOLD_TOO, _ITALIC, _ITALIC_TOO, _STRUCK)
_KEPT: Final = re.compile("\ue000(\\d+)\ue001")
_EMPTY_LINES: Final = re.compile(r"\n{3,}")


def to_plain(markdown: str) -> str:
    """The words in the same lines. Code stays as it is, a link and a picture leave their text, and
    the cells of a table stay side by side."""
    lines: list[str] = []
    fence = ""
    for line in markdown.splitlines():
        found = _FENCE.match(line)
        if fence:
            if found and found[1].startswith(fence) and not line.strip(" \t`~"):
                fence = ""
            else:
                lines.append(line)
        elif found:
            fence = found[1]
        else:
            lines.append(_line(line))
    return _EMPTY_LINES.sub("\n\n", "\n".join(lines)).strip("\n")


def _line(line: str) -> str:
    line = _QUOTE.sub("", line, count=1) if line.lstrip().startswith(">") else line
    signs = set(line) - {" ", "\t"}
    is_rule = len(signs) == 1 and signs <= set("*-_=") and len("".join(line.split())) >= 3
    if is_rule or (signs <= set("|:-") and {"|", "-"} <= signs):
        return ""
    if found := _HEADING.match(line):
        return _inline(line[found.end() :].rstrip().rstrip("#").rstrip())
    if line.lstrip().startswith("|"):
        cells = line.strip().removeprefix("|").removesuffix("|").split("|")
        return _inline(" | ".join(cell.strip() for cell in cells)).strip()
    return _inline(_BULLET.sub(r"\1- ", line, count=1) if _BULLET.match(line) else line).rstrip()


def _inline(text: str) -> str:
    kept: list[str] = []

    def keep(group: int) -> Callable[[re.Match[str]], str]:
        def one(found: re.Match[str]) -> str:
            kept.append(found[group])
            return f"\ue000{len(kept) - 1}\ue001"

        return one

    def back(found: re.Match[str]) -> str:
        number = int(found[1])
        return kept[number] if number < len(kept) else found[0]

    text = _CODE.sub(keep(1), text)
    text = _ESCAPED.sub(keep(1), text)
    text = _LINK.sub(r"\1", _IMAGE.sub(r"\1", text))
    text = _ADDRESS.sub(keep(0), _AUTOLINK.sub(r"\1", text))
    for emphasis in _EMPHASES:
        text = emphasis.sub(r"\1", text)
    # What was put away last may hold what was put away before.
    return _KEPT.sub(back, _KEPT.sub(back, text))

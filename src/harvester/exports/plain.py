"""Plain text from the Markdown that a worker has returned, for whoever wants no signs in it."""

import re
from typing import Final

_FENCE: Final = re.compile(r"[ \t]*(`{3,}(?=[^`]*$)|~{3,})")
_HEADING: Final = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_QUOTE: Final = re.compile(r"(?: {0,3}> ?)+")
_BULLET: Final = re.compile(r"([ \t]*)[*+][ \t]+")
_ITEM: Final = re.compile(r"[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)")
# What stays as it is, from the left: a sign after a backslash, code between equal rows of
# backticks, and formulas. Of a single dollar a space or a digit beside it says that it is money.
_KEPT_AS_IT_IS: Final = re.compile(
    r"\\(?P<sign>[!-/:-@\[-`{-~])"
    r"|(?<!`)(?P<ticks>`++)(?P<code>(?:[^`\n]|(?<!`)(?!(?P=ticks)(?!`))`++)++)(?P=ticks)(?!`)"
    r"|\$\$(?=[^$])(?:\\.|[^\\$]|\$(?!\$))++\$\$"
    r"|(?<!\$)\$(?![\s$])(?:\\.|[^\\$\n])+(?<!\s)\$(?![\d$])",
    re.DOTALL,
)
_LONGEST_FORMULA: Final = 200  # lines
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
    """The words in the same lines. Code and formulas stay as they are, a link and a picture leave
    their text, and the cells of a table stay side by side."""
    lines: list[str] = []
    fence = ""
    in_list = False  # where a fence may stand further to the right
    every = markdown.splitlines()
    at = 0
    while at < len(every):
        line, at = every[at], at + 1
        if fence:
            found = _FENCE.match(line)
            if found and found[1].startswith(fence) and not line.strip(" \t`~"):
                fence = ""
            else:
                lines.append(line)
            continue
        item = _ITEM.match(line)
        if line.strip():
            in_list = item is not None or (in_list and line[0] in " \t")
        begin = item.end() if item else 0
        found = _FENCE.match(line, begin)
        if found and (in_list or found.start(1) - begin <= 3):
            fence = found[1]
            continue
        if more := _rest_of_formula(every, at - 1):
            line = "\n".join([line, *every[at : at + more]])
            at += more
        lines.append(_line(line))
    return _EMPTY_LINES.sub("\n\n", "\n".join(lines)).strip("\n")


def _rest_of_formula(lines: list[str], at: int) -> int:
    """How many lines a formula goes on that begins in this one: up to the next ``$$``, for a
    formula has no empty line."""
    if lines[at].count("$$") % 2 == 0:
        return 0
    for number, line in enumerate(lines[at + 1 : at + 1 + _LONGEST_FORMULA], 1):
        if not line.strip():
            return 0
        if "$$" in line:
            return number
    return 0


def _line(line: str) -> str:
    line = _QUOTE.sub("", line, count=1) if line.lstrip().startswith(">") else line
    signs = set(line) - {" ", "\t"}
    is_rule = len(signs) == 1 and signs <= set("*-_=") and len("".join(line.split())) >= 3
    if is_rule or (signs <= set("|:-") and {"|", "-"} <= signs):
        return ""
    if found := _HEADING.match(line):
        text = line[found.end() :].rstrip()
        without = text.rstrip("#")  # at the end they are signs only behind a space
        return _inline(without.rstrip() if without[-1:] in ("", " ", "\t") else text)
    if line.lstrip().startswith("|"):
        return _inline(line.strip(), is_row=True).strip()
    return _inline(_BULLET.sub(r"\1- ", line, count=1) if _BULLET.match(line) else line).rstrip()


def _cells(row: str) -> str:
    cells = row.removeprefix("|").removesuffix("|").split("|")
    return " | ".join(cell.strip() for cell in cells)


def _code(text: str) -> str:
    """One space at both ends only keeps the backticks apart."""
    is_apart = text[0] == text[-1] == " " and text.strip()
    return text[1:-1] if is_apart else text


def _inline(text: str, *, is_row: bool = False) -> str:
    """``is_row``: of a table, whose cells end where nothing holds the sign between them."""
    kept: list[str] = []

    def keep(text: str) -> str:
        kept.append(text)
        return f"\ue000{len(kept) - 1}\ue001"

    def as_it_is(found: re.Match[str]) -> str:
        if found["sign"]:
            return keep(found["sign"])
        if found["code"]:
            code = _code(found["code"])
            return keep(code.replace("\\|", "|") if is_row else code)
        return keep(found[0])

    def back(found: re.Match[str]) -> str:
        number = int(found[1])
        return kept[number] if number < len(kept) else found[0]

    text = _KEPT_AS_IT_IS.sub(as_it_is, text)
    if is_row:
        text = _cells(text)
    text = _LINK.sub(r"\1", _IMAGE.sub(r"\1", text))
    text = _ADDRESS.sub(lambda found: keep(found[0]), _AUTOLINK.sub(r"\1", text))
    for emphasis in _EMPHASES:
        text = emphasis.sub(r"\1", text)
    # What was put away last may hold what was put away before.
    return _KEPT.sub(back, _KEPT.sub(back, text))

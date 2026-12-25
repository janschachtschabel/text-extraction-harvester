"""The patterns that a text field can have, matched with RE2.

Users write them and set files bring them. Python's own `re` can need years for a short text, and
stops the whole process meanwhile. RE2 needs time in proportion to the text, and lets the other
threads run. It has no backreferences and no lookahead, and ``\\w``, ``\\d`` and ``\\b`` know only
ASCII; ``\\p{L}`` is a letter of any language.
"""

from typing import Any, Final

import re2

_OPTIONS: Final = re2.Options()
_OPTIONS.log_errors = False  # it would write the pattern to stderr
# Bytes for a compiled pattern; `[\p{L} ]{1,40}` fits. It also bounds the time: the slowest pattern
# that was found needs half a second for 1000 characters, usual ones need microseconds.
_OPTIONS.max_mem = 1 << 20


def _compiled(pattern: str) -> Any:
    return re2.compile(pattern, _OPTIONS)  # RE2 keeps the last ones


def linear(pattern: str) -> Any:
    """One of our own patterns for texts that users bring, with ``sub`` as that of `re`."""
    return re2.compile(pattern)


def is_pattern(text: str) -> bool:
    """Whether RE2 can express it, in a reasonable size."""
    try:
        _compiled(text)
    except (re2.error, UnicodeEncodeError):
        return False
    return True


def fits(pattern: str, text: str) -> bool:
    """Whether the pattern describes the whole text."""
    return _compiled(pattern).fullmatch(text) is not None

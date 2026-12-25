"""Reading what another service answers without trusting its size.

A small answer can unpack to any size, and a short text with many small lists and objects takes a
hundred times its length once it is parsed. So both are bounded here, before anything is parsed:
the bytes while they are unpacked, and the values by the signs that separate them.
"""

import re
import zlib
from collections.abc import AsyncIterable
from typing import Final

MAX_VALUES: Final = 1_000_000  # of one answer or file: at most some 300 MB
_SIGNS: Final = (b"{", b"[", b",")  # before each value, but for the keys, stands one of them
# One without an end goes to the end, so that nothing is ever looked at twice.
_TEXTS: Final = re.compile(rb'"(?:[^"\\]++|\\.)*+"?', re.DOTALL)


class UnusableAnswerError(Exception):
    """The answer is too large, or it is not packed as it says."""


async def unpacked(parts: AsyncIterable[bytes], encoding: str | None, most: int) -> bytes:
    """The whole body, at most ``most`` bytes; ``encoding``: the header ``Content-Encoding``.
    Unpacked here and not by the HTTP client, which takes several layers of compression and
    unpacks each piece whole: a small answer could fill the memory before anyone sees its size."""
    encoding = (encoding or "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise UnusableAnswerError
    unpacker = zlib.decompressobj(31) if encoding == "gzip" else None
    content = bytearray()
    async for part in parts:
        if unpacker is not None:
            try:  # one byte more than allowed shows that there is more
                part = unpacker.decompress(part, most + 1 - len(content))
            except zlib.error:
                raise UnusableAnswerError from None
        content += part
        # Anything after the end of the compressed data would pile up in `unused_data`.
        if len(content) > most or (unpacker is not None and unpacker.unused_data):
            raise UnusableAnswerError
    if unpacker is not None and not unpacker.eof:
        raise UnusableAnswerError
    return bytes(content)


def has_more_values(content: bytes, most: int) -> bool:
    """Whether a JSON text has more than ``most`` values. The signs within its texts do not count,
    but they are only looked for when there are many: that takes longer."""

    def count(text: bytes) -> int:
        return sum(map(text.count, _SIGNS))

    return count(content) > most and count(_TEXTS.sub(b"", content)) > most

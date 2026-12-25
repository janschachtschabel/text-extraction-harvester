"""Which build of the harvester this is."""

import os
import re
from importlib.metadata import version
from typing import Final

VERSION: Final = version("text-extraction-harvester")


def commit() -> str | None:
    """The first seven signs of the commit that the image was built from, as in its tag
    ``sha-<commit>``; None without an image. No setting: the build of the image writes it."""
    found = os.environ.get("HARVESTER_COMMIT", "")
    return found[:7] if re.fullmatch(r"[0-9a-f]{7,64}", found) else None


def build() -> str:
    """The version, and the commit if it is known."""
    known = commit()
    return VERSION if known is None else f"{VERSION} ({known})"

"""The address of a preview on this server, and where preview images come from. It imports nothing
of the others, since the metadata and the sources need it, too."""

import re
from pathlib import Path
from typing import Final, Literal

# The page itself, a screenshot of it, or both in this order. With "screenshot" the image of the
# page only stands in for a picture that is not there.
type PreviewMode = Literal["page_or_screenshot", "screenshot", "page", "none"]
SCREENSHOTS: Final[tuple[PreviewMode, ...]] = ("page_or_screenshot", "screenshot")

TOKEN: Final = re.compile(r"[0-9a-f]{32}")
_PATH: Final = re.compile(rf"/previews/{TOKEN.pattern}\.webp")


def path_of(token: str) -> str:
    return f"/previews/{token}.webp"


def file_of(folder: Path, token: str) -> Path:
    return folder / token[:2] / f"{token}.webp"


def is_path(text: object) -> bool:
    return isinstance(text, str) and _PATH.fullmatch(text) is not None

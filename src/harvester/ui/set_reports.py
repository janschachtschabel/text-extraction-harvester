"""What a set from a file of another program does not have, for the page that shows the new set.

It is news and no part of the set, so it is only in memory, and only for the last ones.
"""

import threading
from collections.abc import Mapping, Sequence
from typing import Final

from harvester.accounts.service import Language
from harvester.metadata.definition import Label
from harvester.metadata.schema_files import LeftKind
from harvester.ui.i18n import translate

_MOST: Final = 100


class Reports:
    """Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._found: dict[int, Mapping[LeftKind, Sequence[Label]]] = {}  # by the id of the set

    def keep(self, set_id: int, left: Mapping[LeftKind, Sequence[Label]]) -> None:
        with self._lock:
            self._found[set_id] = left
            while len(self._found) > _MOST:
                del self._found[next(iter(self._found))]

    def of(self, set_id: int) -> Mapping[LeftKind, Sequence[Label]]:
        return self._found.get(set_id, {})


def left_out(language: Language, left: Mapping[LeftKind, Sequence[Label]]) -> str:
    """One sentence with the names of the fields; empty if everything has come along."""
    parts = []
    for kind, names in sorted(left.items(), key=lambda one: one[0] == "technical"):
        text = translate(language, f"schema_left.{kind}")
        shown = ", ".join(dict.fromkeys(one.get(language) for one in names))
        parts.append(f"{text} ({shown})" if shown else text)
    return translate(language, "schema_left.sentence", parts="; ".join(parts)) if parts else ""

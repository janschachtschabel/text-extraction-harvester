"""Which forms have made a source already, so that the second one of two clicks makes no other one.

`ui.js` sends a form only once; this is for browsers without a script. Each view of the form has
a random mark. A form with the same mark and the same entries leads to the source of the first
one; with other entries it is a new wish. Nothing of this is written to the disk: after a restart
only a second click in the same moment would count twice.
"""

import hashlib
import json
import threading
from collections.abc import Callable
from typing import Final

from harvester.ui.forms import Form

_MOST: Final = 500


class SentForms:
    """Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # held while a source is made, so that the second one waits
        self._made: dict[str, int] = {}  # the oldest come first

    def once(
        self,
        user_id: int,
        form: Form,
        make: Callable[[], int],
        is_there: Callable[[int], bool],
    ) -> int:
        """The id that ``make`` returns, or that it has returned for the same form of this user if
        that still ``is_there``. A form without a ``mark`` is always a new one."""
        if not form["mark"]:
            return make()
        # A form may be long, and nobody needs its words again.
        key = hashlib.sha256(json.dumps([user_id, sorted(form.items())]).encode()).hexdigest()
        with self._lock:
            known = self._made.get(key)
            if known is not None and is_there(known):
                return known
            self._made.pop(key, None)
            made = make()
            self._made[key] = made
            if len(self._made) > _MOST:
                del self._made[next(iter(self._made))]
        return made

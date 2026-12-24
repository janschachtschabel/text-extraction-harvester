"""What a chat may cost, with the judgements that were begun in it."""

from decimal import Decimal
from typing import Final

from harvester.llm.caller import Cap

CAP: Final = Decimal("0.50")  # USD, and by so much it is raised
CAP_TOKENS: Final = 1_000_000  # take the place of `CAP` for a profile without prices


def cap_of(raised: Decimal | None) -> Cap:
    """For `Caller.ask`. ``raised``: `Chat.cap`, None as long as the user has not raised it."""
    usd = raised or CAP
    return Cap(usd, int(CAP_TOKENS * usd / CAP), None)

"""The figures of the language models for ``/metrics``, counted as the calls end."""

from decimal import Decimal
from typing import Final

from prometheus_client import Counter

from harvester.llm.client import Usage

_CALLS: Final = Counter(
    "harvester_llm_calls", "Calls to language models, by how they ended.", ["result"]
)
_TOKENS: Final = Counter(
    "harvester_llm_tokens",
    "Tokens of these calls. The cached ones are a part of the input.",
    ["kind"],
)
_COST: Final = Counter("harvester_llm_cost_usd", "What they have cost, where prices are known.")

_CALLS.labels("done")  # shows 0 from the start
for _kind in ("input", "cached", "output"):
    _TOKENS.labels(_kind)


def count_call(result: str, usage: Usage | None, cost: Decimal | None) -> None:
    """``result``: "done" or an `LlmErrorKind`."""
    _CALLS.labels(result).inc()
    if usage is not None:
        _TOKENS.labels("input").inc(usage.input)
        _TOKENS.labels("cached").inc(usage.cached)
        _TOKENS.labels("output").inc(usage.output)
    if cost is not None:
        _COST.inc(float(cost))

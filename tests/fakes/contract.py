"""The stored API description of the worker (``tests/contract/worker-openapi.json``)."""

import json
from functools import cache
from pathlib import Path
from typing import Any, Final

from jsonschema import Draft202012Validator

SPEC: Final[dict[str, Any]] = json.loads(
    (Path(__file__).parents[1] / "contract" / "worker-openapi.json").read_text("utf-8")
)
SCHEMAS: Final[dict[str, Any]] = SPEC["components"]["schemas"]


@cache
def _validator(schema: str) -> Draft202012Validator:
    # With the components beside the reference, it resolves inside this one document.
    return Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": SPEC["components"]}
    )


def problems(schema: str, value: object) -> list[dict[str, Any]]:
    """What ``value`` lacks to be a ``schema`` of the API, in the form of the worker's 422."""
    return [
        {"loc": ["body", *error.absolute_path], "msg": error.message}
        for error in _validator(schema).iter_errors(value)
    ]

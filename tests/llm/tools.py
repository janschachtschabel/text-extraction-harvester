"""The pages of these tests and what comes with the package."""

import json
from pathlib import Path
from typing import Any

from harvester.llm.answer import PageText
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.metadata.service import _package
from harvester.metadata.vocabulary import Matcher

PAGES = ("article", "worksheet", "event", "licence", "instruction")
LABEL = {"de": "Feld", "en": "Field"}
SETS, _VOCABULARIES = _package()
MATCHERS = {key: Matcher(one) for key, one in _VOCABULARIES.items()}


def template(name: str) -> SetDefinition:
    return parse_definition(SETS[name][1])


def text_of(name: str) -> str:
    return (Path(__file__).parent / "pages" / f"{name}.md").read_text("utf-8")


def page(name: str, **more: Any) -> PageText:
    known = {"page_data": {}, "url": f"https://a.example/{name}"} | more
    return PageText(text=text_of(name), **known)


def field(key: str = "a", type_: str = "text", **more: Any) -> dict[str, Any]:
    return {"key": key, "label": LABEL, "type": type_} | more


def definition(*fields: dict[str, Any], **more: Any) -> SetDefinition:
    return parse_definition({"fields": list(fields)} | more)


def as_text(**answers: Any) -> str:
    return json.dumps(answers, ensure_ascii=False)

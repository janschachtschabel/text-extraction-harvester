"""A page that says something about every field of WLO Basic, and a model that finds all of it."""

import json
from collections.abc import Mapping
from typing import Any, Final

from fakes.llm import Reply

TEXT: Final = """# Brüche kürzen

Ein Arbeitsblatt für die Klasse 6 mit Lösungen.

![Pizza](https://a.example/pizza.jpg)

Foto: Erika Muster, CC BY 4.0

## Impressum

Autorin: Ada Weber

Dieser Text steht unter der Lizenz CC BY-SA 4.0.

Veröffentlicht am 15.03.2024, zuletzt geändert am 02.05.2025.
"""
_LICENSE: Final = "Dieser Text steht unter der Lizenz CC BY-SA 4.0."
# By the name of the field, as the question has it for a German page.
_SAYS: Final[dict[str, Any]] = {
    "Titel": "Brüche kürzen",
    "Kurztitel": "Brüche",
    "Beschreibung": "Ein Arbeitsblatt zum Kürzen von Brüchen mit Lösungen.",
    "Schlagwörter": ["Brüche", "Kürzen"],
    "Fach": ["Mathematik"],
    "Bildungsstufe": ["Sekundarstufe I"],
    "Lernressourcentyp": ["Arbeitsblatt"],
    "Sprache": "Deutsch",
    "Autor:in / Urheber:in": {"value": ["Ada Weber"], "quote": "Autorin: Ada Weber"},
    "Lizenz (Creative Commons)": {"value": "CC BY-SA", "quote": _LICENSE},
    "Version der Lizenz": {"value": "4.0", "quote": _LICENSE},
    "Andere Lizenz": None,  # it has a Creative Commons licence
    "Lizenz des Vorschaubilds": {"value": "CC BY 4.0", "quote": "Foto: Erika Muster, CC BY 4.0"},
    "Veröffentlichungsdatum": "2024-03-15",
    "Änderungsdatum": "2025-05-02",
}


def everything(body: dict[str, Any]) -> Reply:
    """For `FakeLlm.reply`: what the page says, and the first allowed value for all other fields."""
    schema = body["response_format"]["json_schema"]["schema"]
    says = {
        key: _SAYS[one["description"]] if one["description"] in _SAYS else _some(one, schema)
        for key, one in schema["properties"].items()
    }
    return Reply(json.dumps(says, ensure_ascii=False))


def _some(wanted: Mapping[str, Any], schema: Mapping[str, Any]) -> Any:
    if "$ref" in wanted:
        return _some(schema["$defs"][wanted["$ref"].rpartition("/")[2]], schema)
    if "enum" in wanted:
        return next(one for one in wanted["enum"] if one is not None)
    if "anyOf" in wanted:
        return _some(next(one for one in wanted["anyOf"] if one.get("type") != "null"), schema)
    if wanted["type"] == "array":
        return [_some(wanted["items"], schema)]
    if wanted["type"] == "object":
        return None  # it needs a quote
    return "Gefunden" if "string" in wanted["type"] else None

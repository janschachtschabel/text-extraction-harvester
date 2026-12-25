"""What the schemata editor exports, small. Where it comes from: ``schemata/README.md``."""

import json
import zipfile
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).parent / "schemata"
CORE, EVENT = ((FOLDER / name).read_bytes() for name in ("core.json", "event.json"))


def schema(*fields: Mapping[str, Any], **more: Any) -> dict[str, Any]:
    return {"profileId": "x", "version": "1.0.0", "groups": [], "fields": list(fields)} | more


def raw(id_: str, **system: Any) -> dict[str, Any]:
    return {"id": id_, "label": {"de": id_.title()}, "system": {"datatype": "string"} | system}


def zipped(files: Mapping[str, bytes], packing: int = zipfile.ZIP_DEFLATED) -> bytes:
    target = BytesIO()
    with zipfile.ZipFile(target, "w", packing) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return target.getvalue()


def manifest(name: str, *versions: str, default: str = "", **more: Any) -> bytes:
    schemas = {"schemas": ["core.json", "event.json"], "deactivated": ["course.json"]} | more
    every = {one: {"isDefault": one == default} | schemas for one in versions}
    return json.dumps({"contextName": name, "name": name, "versions": every}).encode()


def export() -> bytes:
    """Two contexts, of which the second one is the default, and has two versions."""
    registry = {
        "contexts": {
            "other": {"name": "Other", "defaultVersion": "1.0.0", "path": "other"},
            "wlo": {"name": "WLO", "defaultVersion": "1.9.0", "path": "wlo"},
        },
        "defaultContext": "wlo",
    }
    files = {
        "context-registry.json": json.dumps(registry).encode(),
        "other/manifest.json": manifest("Other", "1.0.0", default="1.0.0"),
        "wlo/manifest.json": manifest("WLO", "1.9.0", "1.10.0", "2.0.0", default="1.9.0"),
    }
    for folder in ("other/v1.0.0", "wlo/v1.9.0", "wlo/v1.10.0", "wlo/v2.0.0"):
        files |= {f"{folder}/core.json": CORE, f"{folder}/event.json": EVENT}
    return zipped(files, zipfile.ZIP_STORED)

"""A default is the same in the code, the compose file, ``.env.example`` and both guides."""

import re
from pathlib import Path
from typing import Final

import pytest

from harvester.settings import Settings

ROOT: Final = Path(__file__).parents[1]
COMPOSE: Final = (ROOT / "docker-compose.yml").read_text("utf-8")
ENV_EXAMPLE: Final = (ROOT / ".env.example").read_text("utf-8")
# Variables that only compose reads, with their defaults there.
COMPOSE_ONLY: Final = {
    "HARVESTER_PORT": "8090",
    "HARVESTER_VERSION": "latest",
    "HARVESTER_MEMORY": "1g",
    "TRAEFIK_NETWORK": "text-extraction-harvester-web",
    "TRAEFIK_ROUTER": "text-extraction-harvester",
    "TRAEFIK_ENTRYPOINT": "websecure",
    "TRAEFIK_CERTRESOLVER": "letsencrypt",
}
_NOTHING: Final = {"en": "empty", "de": "leer"}


def _settings() -> dict[str, str]:
    """Every setting with its default as one writes it in the environment."""
    return {
        name.upper(): ""
        if value is None
        else f"{value:g}"
        if isinstance(value, float)
        else str(value)
        for name, value in Settings().model_dump().items()
    }


def _in_compose() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for name, default in re.findall(r"\$\{([A-Z_]+):-([^}]*)\}", COMPOSE):
        found.setdefault(name, set()).add(default)
    return found


def test_compose_passes_settings_on_and_names_no_default_of_its_own() -> None:
    """Empty means "not set", so the default stays in the code alone."""
    passed = set(re.findall(r"^      ([A-Z_]+): \$\{\1:-\}$", COMPOSE, re.MULTILINE))
    fixed_by_the_image = {
        "DATA_DIR",
        "PUBLIC_HOST",
        "PUBLIC_PORT",
        "INTERNAL_HOST",
        "INTERNAL_PORT",
        "SHUTDOWN_DRAIN_SECONDS",  # Docker waits only 30 s
    }
    assert passed == set(_settings()) - fixed_by_the_image
    assert _in_compose() == {
        **{name: {default} for name, default in COMPOSE_ONLY.items()},
        **{name: {""} for name in passed},
    }


def test_env_example() -> None:
    active = dict(re.findall(r"^([A-Z_]+)=(.*)$", ENV_EXAMPLE, re.MULTILINE))
    assert active == {
        "DOMAIN": "",
        "HARVESTER_PORT": "8090",
        "HARVESTER_VERSION": "latest",
        "SETUP_CODE": "",
    }
    optional = dict(re.findall(r"^# ([A-Z_]+)=(.*)$", ENV_EXAMPLE, re.MULTILINE))
    known = {**_settings(), **COMPOSE_ONLY}
    assert optional == {name: known.get(name) for name in optional}
    assert active.keys() | optional.keys() == _in_compose().keys()


@pytest.mark.parametrize("language", ["en", "de"])
def test_the_guide_names_every_setting_with_its_default(language: str) -> None:
    guide = (ROOT / "docs" / "user-guide" / language / "install.md").read_text("utf-8")
    rows = dict(re.findall(r"^\| `([A-Z_]+)` \| ([^|]*) \|", guide, re.MULTILINE))
    expected = {**COMPOSE_ONLY, **_settings()}
    assert rows == {
        name: f"`{default}`" if default else _NOTHING[language]
        for name, default in expected.items()
    }

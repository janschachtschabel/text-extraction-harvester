import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from harvester.settings import ConfigError, Settings, load_settings


def test_defaults() -> None:
    settings = load_settings()

    assert settings.model_dump() == {
        "data_dir": Path("data"),
        "domain": "",
        "public_host": "0.0.0.0",  # noqa: S104 - the documented default
        "public_port": 8080,
        "internal_host": "0.0.0.0",  # noqa: S104 - the documented default
        "internal_port": 9090,
        "log_level": "INFO",
        "log_format": "json",
        "shutdown_drain_seconds": 0.0,
        "setup_code": None,
        "setup_window_minutes": 60,
        "session_days": 14,
        "export_days": 30,
        "keep_tasks_days": 90,
        "keep_changes_days": 365,
        "time_zone": "Europe/Berlin",
        "ui_default_language": "de",
    }
    assert settings.database_path == Path("data/harvester.db")


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", "/data")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("SETUP_CODE", "geheim")

    settings = load_settings()

    assert settings.database_path == Path("/data/harvester.db")
    assert settings.log_level == "DEBUG"
    assert settings.setup_code is not None
    assert settings.setup_code.get_secret_value() == "geheim"
    assert "geheim" not in repr(settings)


def test_the_time_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().zone == ZoneInfo("Europe/Berlin")
    monkeypatch.setenv("TIME_ZONE", "America/New_York")
    assert load_settings().zone == ZoneInfo("America/New_York")


def test_the_time_zones_do_not_need_the_system() -> None:
    """Not every image has them in /usr/share/zoneinfo."""
    code = "from harvester.settings import Settings; print(Settings().zone.key)"
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        env={"PYTHONTZPATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == "Europe/Berlin\n", done.stderr


def test_an_empty_variable_counts_as_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compose files pass ``${NAME:-}`` as an empty string."""
    for name in ("SETUP_CODE", "SETUP_WINDOW_MINUTES", "DATA_DIR"):
        monkeypatch.setenv(name, "")

    assert load_settings() == Settings()
    assert load_settings().setup_code is None
    assert Settings.model_validate({"setup_code": ""}).setup_code is None


@pytest.mark.parametrize(("value", "code"), [(" open sesame\n", "open sesame"), (" \t ", None)])
def test_blanks_around_the_setup_code_do_not_count(
    monkeypatch: pytest.MonkeyPatch, value: str, code: str | None
) -> None:
    """The service strips what the visitor enters, so such a code could never be matched."""
    monkeypatch.setenv("SETUP_CODE", value)

    setup_code = load_settings().setup_code

    assert (None if setup_code is None else setup_code.get_secret_value()) == code


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SETUP_WINDOW_MINUTES", "0"),
        ("SETUP_WINDOW_MINUTES", "1441"),
        ("SESSION_DAYS", "0"),
        ("SESSION_DAYS", "91"),
        ("EXPORT_DAYS", "0"),
        ("EXPORT_DAYS", "366"),
        ("KEEP_TASKS_DAYS", "-1"),
        ("KEEP_TASKS_DAYS", "3651"),
        ("KEEP_CHANGES_DAYS", "-1"),
        ("TIME_ZONE", "Berlin"),
        ("TIME_ZONE", "Europe"),
        ("TIME_ZONE", "../etc/passwd"),
        ("PUBLIC_PORT", "70000"),
        ("LOG_LEVEL", "LOUD"),
        ("LOG_FORMAT", "xml"),
        ("UI_DEFAULT_LANGUAGE", "fr"),
        ("SHUTDOWN_DRAIN_SECONDS", "-1"),
        ("SHUTDOWN_DRAIN_SECONDS", "inf"),
    ],
)
def test_an_invalid_value_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize(
    "value", ["", "srv123456.hstgr.cloud", "Harvester.example.org", "xn--mller-kva.de"]
)
def test_a_bare_host_name_is_a_domain(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DOMAIN", value)

    assert load_settings().domain == value


@pytest.mark.parametrize(
    "value",
    [
        "https://example.org",
        "example.org/",
        "example.org/harvester",
        "example.org:8090",
        " example.org",
        "example.org ",
        "example.org\n",
        "exam ple.org",
        " ",
        "a.example.org,b.example.org",
        "example..org",
        "-example.org",
        "example.org.",
        "müller.de",
        "`example.org`",
        "a" * 64 + ".org",
        ".".join(["a" * 60] * 5),
    ],
)
def test_anything_else_is_no_domain(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DOMAIN", value)

    with pytest.raises(ConfigError, match="DOMAIN: write only the bare host name"):
        load_settings()


def test_the_error_holds_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SETUP_CODE", "geheim")
    monkeypatch.setenv("SETUP_WINDOW_MINUTES", "0")

    with pytest.raises(ConfigError) as caught:
        load_settings()

    assert "geheim" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_settings_are_frozen() -> None:
    with pytest.raises(ValidationError):
        Settings().public_port = 1

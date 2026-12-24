"""Environment-driven settings. Every setting is an env var with a documented default."""

import re
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict

_LABEL = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST_NAME = re.compile(rf"(?=.{{1,253}}\Z){_LABEL}(\.{_LABEL})*")


class ConfigError(Exception):
    """The configuration is invalid. The message never contains the value of a setting that is
    secret."""


class Settings(BaseSettings):
    """The settings of the service, each read from the env var of its name in capitals. An empty
    variable counts as not set (compose files pass ``${NAME:-}`` that way)."""

    model_config = SettingsConfigDict(
        frozen=True, extra="forbid", env_ignore_empty=True, hide_input_in_errors=True
    )

    data_dir: Path = Path("data")  # database, previews, exports; the volume in the container
    # The host name for HTTPS. The proxy routes by it (compose file); here it is only checked, since
    # with a wrong one the proxy answers 404 without a reason.
    domain: str = ""
    public_host: str = "0.0.0.0"  # noqa: S104 - bind inside the container
    public_port: int = Field(default=8080, ge=1, le=65535)
    internal_host: str = "0.0.0.0"  # noqa: S104 - bind inside the container
    internal_port: int = Field(default=9090, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"  # any case
    log_format: Literal["json", "text"] = "json"
    # How long /ready says 503 while requests are still served, before the shutdown.
    shutdown_drain_seconds: float = Field(default=0.0, ge=0, le=300)
    setup_code: SecretStr | None = None  # secret; when set, the first setup asks for it
    # The first setup is open this long after a start, while no account exists.
    setup_window_minutes: int = Field(default=60, ge=1, le=1440)
    session_days: int = Field(default=14, ge=1, le=90)  # a login lasts this long
    export_days: int = Field(default=30, ge=1, le=365)  # then a built file is deleted
    # Then the pages of a finished run with the ended proposals and judgements, and the changes of
    # the records, are cleaned up; 0: never.
    keep_tasks_days: int = Field(default=90, ge=0, le=3650)
    keep_changes_days: int = Field(default=365, ge=0, le=3650)
    time_zone: str = "Europe/Berlin"  # of the schedules, and of times without a browser
    ui_default_language: Literal["de", "en"] = "de"

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("time_zone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError, OSError):  # unknown, a path, or a folder of zones
            raise PydanticCustomError(
                "time_zone", "write the name of a time zone, for example Europe/Berlin"
            ) from None
        return value

    @field_validator("domain")
    @classmethod
    def _bare_host_name(cls, value: str) -> str:
        if value and not _HOST_NAME.fullmatch(value):
            raise PydanticCustomError(
                "domain",
                "write only the bare host name, for example srv123456.hstgr.cloud, without "
                "https://, slash, port or blanks (a name with umlauts in its xn-- form)",
            )
        return value

    @field_validator("setup_code")
    @classmethod
    def _stripped(cls, value: SecretStr | None) -> SecretStr | None:
        """Without blanks around it, as the visitor's input is compared; empty means none."""
        code = value.get_secret_value().strip() if value else ""
        return SecretStr(code) if code else None

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)

    @property
    def database_path(self) -> Path:
        return self.data_dir / "harvester.db"


def load_settings() -> Settings:
    """Build ``Settings`` from the environment; any problem becomes a ``ConfigError``."""
    try:
        return Settings()
    except ValidationError as error:
        # Input values are left out on purpose: they can be secret.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']).upper()}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False, include_context=False)
        )
        raise ConfigError(f"Invalid configuration: {problems}") from None

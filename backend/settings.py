"""Settings for the local, development and production environments."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class Environment(StrEnum):
    """The environments the project runs in."""

    LOCAL = "local"
    DEVELOPMENT = "development"
    PRODUCTION = "production"


DEFAULT_DATABASES: dict[Environment, str] = {
    Environment.LOCAL: "undercover.local.db",
    Environment.DEVELOPMENT: "undercover.development.db",
    Environment.PRODUCTION: "undercover.db",
}
DEFAULT_LOG_LEVELS: dict[Environment, str] = {
    Environment.LOCAL: "DEBUG",
    Environment.DEVELOPMENT: "INFO",
    Environment.PRODUCTION: "WARNING",
}


@dataclass(frozen=True)
class Settings:
    """Everything that changes between environments."""

    environment: Environment
    database_path: str
    backend_url: str
    log_level: str


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build the settings from APP_ENV and optional overrides."""
    values = os.environ if env is None else env
    environment = Environment(values.get("APP_ENV", Environment.LOCAL))
    return Settings(
        environment=environment,
        database_path=values.get("DATABASE_PATH", DEFAULT_DATABASES[environment]),
        backend_url=values.get("BACKEND_URL", "http://127.0.0.1:8000"),
        log_level=values.get("LOG_LEVEL", DEFAULT_LOG_LEVELS[environment]),
    )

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
    agent_url: str = ""
    database_url: str = ""
    allow_sqlite: bool = False
    auth_enabled: bool = False
    supabase_url: str = ""
    auth_jwt_secret: str = ""
    api_key: str = ""


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build the settings from APP_ENV and optional overrides."""
    values = os.environ if env is None else env
    environment = Environment(values.get("APP_ENV", Environment.LOCAL))
    auth_enabled = values.get(
        "AUTH_ENABLED",
        "true" if environment is not Environment.LOCAL else "false",
    ).lower() in {"1", "true", "yes", "on"}
    return Settings(
        environment=environment,
        database_path=values.get("DATABASE_PATH", ""),
        backend_url=values.get("BACKEND_URL", "http://127.0.0.1:8000"),
        log_level=values.get("LOG_LEVEL", DEFAULT_LOG_LEVELS[environment]),
        agent_url=values.get("UNDERCOVER_AGENT", "http://127.0.0.1:8080"),
        database_url=values.get(
            "DATABASE_URL",
            "",
        ),
        auth_enabled=auth_enabled,
        supabase_url=values.get(
            "SUPABASE_URL",
            values.get("NEXT_PUBLIC_SUPABASE_URL", ""),
        ),
        auth_jwt_secret=values.get("AUTH_JWT_SECRET", ""),
        api_key=values.get("UNDERCOVER_API_KEY", ""),
    )

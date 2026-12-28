"""Versioned claim-agent configuration, recipes and platform settings."""

import json
import os
from difflib import unified_diff
from pathlib import Path
from typing import Final

from backend.claims import now
from backend.database import Database, Record
from backend.models import (
    ConfigurationVersion,
    ModelOption,
    PlatformSettings,
    RecipeVersion,
    SettingsAuditEntry,
    SettingsResponse,
    SettingsUpdateRequest,
)
from backend.scoring import version_scores

DEFAULT_SETTINGS: Final[PlatformSettings] = PlatformSettings(
    approval_limit=1000,
    minimum_accuracy=0.6,
    minimum_grade=1.0,
    accuracy_noise=0.1,
    grade_noise=0.15,
    cost_noise=0.15,
    time_noise=0.15,
    accuracy_tolerance=0.1,
    grade_tolerance=0.15,
    cost_tolerance=1.0,
    time_tolerance=0.25,
    round_budget=0.5,
    evaluation_concurrency=25,
)
DEFAULT_AGENT_MODEL: Final[str] = "deepseek/deepseek-v4.1-flash"


class ConfigurationRepository:
    """Persist and retrieve immutable configuration and recipe versions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def seed(
        self,
        instructions: str,
        recipe: str,
        models: list[ModelOption],
        settings: PlatformSettings = DEFAULT_SETTINGS,
    ) -> None:
        """Create version one and initial settings if they do not exist."""
        timestamp = now()
        configured_model = os.getenv("MODEL_NAME")
        model = configured_model or DEFAULT_AGENT_MODEL
        reasoning_effort = "default" if configured_model else "low"
        self._db.execute(
            "INSERT INTO agent_configurations "
            "(version, instructions, model, reasoning_effort, change_summary, "
            "created_at, approved_at, is_current) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(version) DO NOTHING",
            (
                1,
                instructions,
                model,
                reasoning_effort,
                "Initial claim-agent configuration",
                timestamp,
                timestamp,
                True,
            ),
        )
        self._db.execute(
            "INSERT INTO recipe_versions "
            "(version, recipe, change_summary, created_at, approved_at, is_current) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(version) DO NOTHING",
            (1, recipe, "Initial improver recipe", timestamp, timestamp, True),
        )
        for model in models:
            self._db.execute(
                "INSERT INTO model_catalog "
                "(model, reasoning_efforts, input_price, output_price) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(model) DO NOTHING",
                (
                    model.model,
                    json.dumps(model.reasoning_efforts),
                    model.input_price,
                    model.output_price,
                ),
            )
        for key, value in settings.model_dump().items():
            self._db.execute(
                "INSERT INTO platform_settings "
                "(setting_key, setting_value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(setting_key) DO NOTHING",
                (key, json.dumps(value), timestamp),
            )

    def current_configuration(self) -> ConfigurationVersion:
        """Return the active claim-agent configuration."""
        row = self._db.fetch_one(
            "SELECT * FROM agent_configurations WHERE is_current = ?",
            (True,),
        )
        if row is None:
            raise ValueError("No current claim-agent configuration exists")
        return self._configuration(dict(row))

    def get_configuration(self, version: int) -> ConfigurationVersion:
        """Return one configuration version."""
        row = self._db.fetch_one(
            "SELECT * FROM agent_configurations WHERE version = ?", (version,)
        )
        if row is None:
            raise ValueError(f"Configuration version {version} not found")
        return self._configuration(dict(row))

    def create_version(  # noqa: PLR0913, PLR0917
        self,
        instructions: str,
        model: str,
        reasoning_effort: str,
        change_summary: str,
        proposed_by: str,
        approved_by: str,
    ) -> ConfigurationVersion:
        """Store an approved change as a new version; it is not current yet."""
        row = self._db.fetch_one("SELECT MAX(version) AS v FROM agent_configurations")
        version = int(row["v"] if row else 0) + 1
        timestamp = now()
        self._db.execute(
            "INSERT INTO agent_configurations "
            "(version, instructions, model, reasoning_effort, change_summary, "
            "proposed_by, approved_by, created_at, approved_at, is_current) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                version,
                instructions,
                model,
                reasoning_effort,
                change_summary,
                proposed_by,
                approved_by,
                timestamp,
                timestamp,
                False,
            ),
        )
        return self.get_configuration(version)

    def make_current(self, version: int) -> None:
        """Make one version the one the claim agent uses."""
        self.get_configuration(version)
        with self._db.transaction():
            self._db.execute("UPDATE agent_configurations SET is_current = ?", (False,))
            self._db.execute(
                "UPDATE agent_configurations SET is_current = ? WHERE version = ?",
                (True, version),
            )

    def create_recipe_version(
        self, recipe: str, change_summary: str, proposed_by: str, approved_by: str
    ) -> RecipeVersion:
        """Store an approved recipe as the new current recipe."""
        row = self._db.fetch_one("SELECT MAX(version) AS v FROM recipe_versions")
        version = int(row["v"] if row else 0) + 1
        timestamp = now()
        with self._db.transaction():
            self._db.execute("UPDATE recipe_versions SET is_current = ?", (False,))
            self._db.execute(
                "INSERT INTO recipe_versions "
                "(version, recipe, change_summary, proposed_by, approved_by, "
                "created_at, approved_at, is_current) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version,
                    recipe,
                    change_summary,
                    proposed_by,
                    approved_by,
                    timestamp,
                    timestamp,
                    True,
                ),
            )
        return self.current_recipe()

    def configurations(self) -> list[ConfigurationVersion]:
        """Return configuration versions from newest to oldest."""
        rows = self._db.fetch_all(
            "SELECT * FROM agent_configurations ORDER BY version DESC"
        )
        return [self._configuration(dict(row)) for row in rows]

    def current_recipe(self) -> RecipeVersion:
        """Return the active improver recipe."""
        row = self._db.fetch_one(
            "SELECT * FROM recipe_versions WHERE is_current = ?",
            (True,),
        )
        if row is None:
            raise ValueError("No current improver recipe exists")
        return self._recipe(dict(row))

    def recipes(self) -> list[RecipeVersion]:
        """Return recipe versions from newest to oldest."""
        rows = self._db.fetch_all("SELECT * FROM recipe_versions ORDER BY version DESC")
        return [self._recipe(dict(row)) for row in rows]

    def settings(self) -> SettingsResponse:
        """Return platform settings, allowed models and audit history."""
        values = {
            str(row["setting_key"]): json.loads(str(row["setting_value"]))
            for row in self._db.fetch_all(
                "SELECT setting_key, setting_value FROM platform_settings"
            )
        }
        models = [
            ModelOption(
                model=str(row["model"]),
                reasoning_efforts=json.loads(str(row["reasoning_efforts"])),
                input_price=float(row["input_price"]),
                output_price=float(row["output_price"]),
            )
            for row in self._db.fetch_all("SELECT * FROM model_catalog ORDER BY model")
        ]
        audit = [
            SettingsAuditEntry.model_validate(dict(row))
            for row in self._db.fetch_all(
                "SELECT * FROM settings_audit ORDER BY audit_id DESC"
            )
        ]
        return SettingsResponse(
            settings=PlatformSettings.model_validate(values),
            models=models,
            audit=audit,
        )

    def update_settings(
        self, request: SettingsUpdateRequest, handler_id: str
    ) -> SettingsResponse:
        """Replace editable settings and record every changed value."""
        before = self.settings().settings.model_dump()
        after = request.model_dump()
        timestamp = now()
        with self._db.transaction():
            for key, value in after.items():
                old_value = before[key]
                if old_value == value:
                    continue
                self._db.execute(
                    "UPDATE platform_settings SET setting_value = ?, "
                    "updated_by = ?, updated_at = ? WHERE setting_key = ?",
                    (json.dumps(value), handler_id, timestamp, key),
                )
                self._db.execute(
                    "INSERT INTO settings_audit "
                    "(setting_key, old_value, new_value, handler_id, changed_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        key,
                        json.dumps(old_value),
                        json.dumps(value),
                        handler_id,
                        timestamp,
                    ),
                )
        return self.settings()

    def _configuration(self, row: Record) -> ConfigurationVersion:
        """Convert a stored configuration and calculate its predecessor diff."""
        previous = self._db.fetch_one(
            "SELECT instructions FROM agent_configurations WHERE version = ?",
            (int(row["version"]) - 1,),
        )
        diff = None
        if previous is not None:
            diff = "\n".join(
                unified_diff(
                    str(previous["instructions"]).splitlines(),
                    str(row["instructions"]).splitlines(),
                    fromfile=f"version-{int(row['version']) - 1}",
                    tofile=f"version-{int(row['version'])}",
                    lineterm="",
                )
            )
        return ConfigurationVersion(
            version=int(row["version"]),
            instructions=str(row["instructions"]),
            model=str(row["model"]),
            reasoning_effort=str(row["reasoning_effort"]),
            change_summary=str(row["change_summary"]),
            proposed_by=row["proposed_by"],
            approved_by=row["approved_by"],
            created_at=str(row["created_at"]),
            approved_at=row["approved_at"],
            is_current=bool(row["is_current"]),
            diff=diff,
            scores=version_scores(self._db, int(row["version"])),
        )

    def _recipe(self, row: Record) -> RecipeVersion:
        """Convert a stored recipe and calculate its predecessor diff."""
        previous = self._db.fetch_one(
            "SELECT recipe FROM recipe_versions WHERE version = ?",
            (int(row["version"]) - 1,),
        )
        diff = None
        if previous is not None:
            diff = "\n".join(
                unified_diff(
                    str(previous["recipe"]).splitlines(),
                    str(row["recipe"]).splitlines(),
                    fromfile=f"recipe-{int(row['version']) - 1}",
                    tofile=f"recipe-{int(row['version'])}",
                    lineterm="",
                )
            )
        return RecipeVersion(
            version=int(row["version"]),
            recipe=str(row["recipe"]),
            change_summary=str(row["change_summary"]),
            proposed_by=row["proposed_by"],
            approved_by=row["approved_by"],
            created_at=str(row["created_at"]),
            approved_at=row["approved_at"],
            is_current=bool(row["is_current"]),
            diff=diff,
        )


def load_models(data_dir: Path) -> list[ModelOption]:
    """Load the allowed model catalog, or the sole free MODEL_NAME override."""
    configured_model = os.getenv("MODEL_NAME")
    if configured_model:
        return [
            ModelOption(
                model=configured_model,
                reasoning_efforts=["default"],
                input_price=0,
                output_price=0,
            )
        ]
    records: list[Record] = json.loads(
        (data_dir / "models.json").read_text(encoding="utf-8")
    )
    return [ModelOption.model_validate(record) for record in records]


def load_settings(data_dir: Path) -> PlatformSettings:
    """Load the starting settings: the approval limit and the file in data."""
    company: Record = json.loads(
        (data_dir / "company.json").read_text(encoding="utf-8")
    )
    values: Record = json.loads(
        (data_dir / "settings.json").read_text(encoding="utf-8")
    )
    return PlatformSettings.model_validate(
        {"approval_limit": company["payout_approval_limit"], **values}
    )

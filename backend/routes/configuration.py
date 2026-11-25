"""Configuration and platform settings operations."""

from fastapi import APIRouter, HTTPException

from backend.auth import AuthenticatedHandler
from backend.dependencies import ConfigurationDep, CurrentHandlerDep
from backend.models import (
    ClaimRunConfiguration,
    ConfigurationVersion,
    RecipeVersion,
    SettingsResponse,
    SettingsUpdateRequest,
)

router = APIRouter(prefix="/api")


@router.get("/configuration", operation_id="get_configuration")
def get_configuration(
    configuration: ConfigurationDep,
) -> list[ConfigurationVersion]:
    """Return all claim-agent configuration versions."""
    return configuration.configurations()


@router.get("/configuration/current", operation_id="get_current_configuration")
def get_current_configuration(
    configuration: ConfigurationDep,
) -> ConfigurationVersion:
    """Return the active claim-agent configuration."""
    return configuration.current_configuration()


def _run_configuration(version: ConfigurationVersion) -> ClaimRunConfiguration:
    return ClaimRunConfiguration(
        version=version.version,
        instructions=version.instructions,
        model=version.model,
        reasoning_effort=version.reasoning_effort,
    )


@router.get("/configuration/current/run", operation_id="get_current_run_configuration")
def get_current_run_configuration(
    configuration: ConfigurationDep,
) -> ClaimRunConfiguration:
    """Return what the claim agent runs with now, without any scores."""
    return _run_configuration(configuration.current_configuration())


@router.get("/configuration/{version}/run", operation_id="get_run_configuration")
def get_run_configuration(
    version: int, configuration: ConfigurationDep
) -> ClaimRunConfiguration:
    """Return one version for the claim agent to run, without any scores."""
    try:
        return _run_configuration(configuration.get_configuration(version))
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/recipes", operation_id="list_recipes")
def list_recipes(configuration: ConfigurationDep) -> list[RecipeVersion]:
    """Return all improver recipe versions."""
    return configuration.recipes()


@router.get("/settings", operation_id="get_settings")
def get_settings(configuration: ConfigurationDep) -> SettingsResponse:
    """Return platform settings and the allowed model catalog."""
    return configuration.settings()


@router.put("/settings", operation_id="update_settings")
def update_settings(
    request: SettingsUpdateRequest,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> SettingsResponse:
    """Replace editable platform settings as an authorized handler."""
    handler = _authorized_handler(current)
    if not handler.handler.can_approve_over_limit:
        raise HTTPException(403, "Only senior handlers can change platform settings")
    return configuration.update_settings(request, handler.handler.handler_id)


def _authorized_handler(
    current: AuthenticatedHandler | None,
) -> AuthenticatedHandler:
    """Require the authenticated handler for a settings mutation."""
    if current is None:
        raise HTTPException(401, "A signed-in handler is required")
    return current

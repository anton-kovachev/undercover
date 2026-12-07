"""Configuration and platform settings operations."""

from fastapi import APIRouter, HTTPException

from backend.auth import AuthenticatedHandler
from backend.dependencies import ConfigurationDep, CurrentHandlerDep, SharedAccessDep
from backend.models import (
    ClaimRunConfiguration,
    ConfigurationVersion,
    ConfigurationVersionRequest,
    RecipeVersion,
    RecipeVersionRequest,
    SettingsResponse,
    SettingsUpdateRequest,
)

router = APIRouter(prefix="/api")


@router.get("/configuration", operation_id="get_configuration")
def get_configuration(
    configuration: ConfigurationDep, _: SharedAccessDep
) -> list[ConfigurationVersion]:
    """Return all claim-agent configuration versions."""
    return configuration.configurations()


@router.get("/configuration/current", operation_id="get_current_configuration")
def get_current_configuration(
    configuration: ConfigurationDep, _: SharedAccessDep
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
    configuration: ConfigurationDep, _: SharedAccessDep
) -> ClaimRunConfiguration:
    """Return what the claim agent runs with now, without any scores."""
    return _run_configuration(configuration.current_configuration())


@router.get("/configuration/{version}/run", operation_id="get_run_configuration")
def get_run_configuration(
    version: int, configuration: ConfigurationDep, _: SharedAccessDep
) -> ClaimRunConfiguration:
    """Return one version for the claim agent to run, without any scores."""
    try:
        return _run_configuration(configuration.get_configuration(version))
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/configuration", operation_id="create_configuration_version")
def create_configuration_version(
    request: ConfigurationVersionRequest,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> ConfigurationVersion:
    """Create and apply a new configuration version directly, as a senior handler."""
    handler = _authorized_handler(current)
    if not handler.handler.can_approve_over_limit:
        raise HTTPException(
            403, "Only senior handlers can create a configuration version"
        )
    _require_allowed_model(configuration, request.model, request.reasoning_effort)
    created = configuration.create_version(
        request.instructions,
        request.model,
        request.reasoning_effort,
        request.change_summary,
        handler.handler.handler_id,
        handler.handler.handler_id,
    )
    configuration.make_current(created.version)
    return configuration.get_configuration(created.version)


@router.get("/recipes", operation_id="list_recipes")
def list_recipes(
    configuration: ConfigurationDep, _: SharedAccessDep
) -> list[RecipeVersion]:
    """Return all improver recipe versions."""
    return configuration.recipes()


@router.post("/recipes", operation_id="create_recipe_version")
def create_recipe_version(
    request: RecipeVersionRequest,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> RecipeVersion:
    """Create and apply a new recipe version directly, as a senior handler."""
    handler = _authorized_handler(current)
    if not handler.handler.can_approve_over_limit:
        raise HTTPException(403, "Only senior handlers can create a recipe version")
    return configuration.create_recipe_version(
        request.recipe,
        request.change_summary,
        handler.handler.handler_id,
        handler.handler.handler_id,
    )


@router.get("/settings", operation_id="get_settings")
def get_settings(
    configuration: ConfigurationDep, _: SharedAccessDep
) -> SettingsResponse:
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


def _require_allowed_model(
    configuration: ConfigurationDep, model: str, effort: str
) -> None:
    """Refuse a model or effort the platform settings do not allow."""
    for option in configuration.settings().models:
        if option.model == model and effort in option.reasoning_efforts:
            return
    raise HTTPException(409, f"{model} at {effort} effort is not an allowed model")

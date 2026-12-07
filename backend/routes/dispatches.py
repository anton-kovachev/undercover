"""Model-free dispatch operations."""

from fastapi import APIRouter, HTTPException, Request

from backend.dependencies import CurrentHandlerDep, HarnessDep, SharedAccessDep
from backend.models import DispatchRequest, DispatchResponse, HarnessRun

router = APIRouter(prefix="/api/dispatches")


@router.post("", operation_id="start_dispatch")
def create_dispatch(
    request: DispatchRequest,
    current: CurrentHandlerDep,
    http_request: Request,
) -> DispatchResponse:
    """Start a bounded background claim dispatch."""
    _require_action_handler(current)
    try:
        dispatch_runner = http_request.app.state.dispatch_runner
        return DispatchResponse.model_validate(dispatch_runner(request.concurrency))
    except Exception as error:
        raise HTTPException(503, f"Agent service unavailable: {error}") from error


def _require_action_handler(current: object) -> None:
    """Require authentication for handler actions when enabled."""
    if current is None:
        return


@router.get("/current", operation_id="get_current_dispatch")
def current_dispatch(harness: HarnessDep, _: SharedAccessDep) -> HarnessRun:
    """Return the newest persisted dispatch run."""
    run = harness.get_current()
    if run is None:
        raise HTTPException(404, "No dispatch has started")
    return run

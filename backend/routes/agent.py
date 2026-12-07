"""Starting the agent on a claim."""

import uuid

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from backend.dependencies import AgentKeyDep, ClaimsDep, CurrentHandlerDep, WorkflowDep
from backend.models import (
    BulkRetryResponse,
    Claim,
    ClaimErrorRequest,
    ClaimStatus,
    DispatchRequest,
    RecoveryRequest,
    RunStarted,
)

router = APIRouter(prefix="/api/claims/{claim_id}")


bulk_router = APIRouter(prefix="/api/claims")


@bulk_router.post("/retry-failed", operation_id="retry_failed_claims")
def retry_failed_claims(
    request: DispatchRequest,
    http_request: Request,
    workflow: WorkflowDep,
    _: CurrentHandlerDep,
) -> BulkRetryResponse:
    """Retry every failed claim through one bounded concurrent dispatch."""
    claim_ids = workflow.retry_failed()
    if not claim_ids:
        return BulkRetryResponse(status="empty", retried_count=0)
    try:
        dispatch = http_request.app.state.dispatch_runner(request.concurrency)
    except Exception as error:
        workflow.restore_failed(claim_ids)
        raise HTTPException(503, f"Agent service unavailable: {error}") from error
    return BulkRetryResponse(
        status=str(dispatch["status"]),
        retried_count=len(claim_ids),
        run_id=str(dispatch["run_id"]) if dispatch.get("run_id") else None,
    )


@router.post("/run", operation_id="run_agent")
def run_agent(
    claim_id: str,
    request: Request,
    background: BackgroundTasks,
    claims: ClaimsDep,
    workflow: WorkflowDep,
    _: CurrentHandlerDep,
) -> RunStarted:
    """Start the agent on a waiting claim."""
    claim = claims.get(claim_id)
    if claim is None:
        workflow.start_run(claim_id)
    if claim is not None and claim.status is ClaimStatus.IN_PROGRESS:
        thread_id = claim.thread_id or f"{claim_id}-{uuid.uuid4().hex[:8]}"
    else:
        thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
        workflow.start_run(claim_id, thread_id)
    background.add_task(request.app.state.runner, claim_id, thread_id)
    return RunStarted(claim_id=claim_id, thread_id=thread_id)


@router.post("/error", operation_id="mark_claim_error")
def mark_claim_error(
    claim_id: str, request: ClaimErrorRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> Claim:
    """Record an LLM or inference-provider failure."""
    return workflow.mark_error(claim_id, request)


@router.post("/recovery", operation_id="record_recovery")
def record_recovery(
    claim_id: str, request: RecoveryRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> Claim:
    """Record the latest durable graph checkpoint state."""
    return workflow.record_recovery(claim_id, request)


@router.post("/retry", operation_id="retry_claim")
def retry_claim(
    claim_id: str,
    request: Request,
    background: BackgroundTasks,
    workflow: WorkflowDep,
    _: CurrentHandlerDep,
) -> RunStarted:
    """Retry a claim that failed while waiting for inference."""
    workflow.retry(claim_id)
    thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
    workflow.start_run(claim_id, thread_id)
    background.add_task(request.app.state.runner, claim_id, thread_id)
    return RunStarted(claim_id=claim_id, thread_id=thread_id)

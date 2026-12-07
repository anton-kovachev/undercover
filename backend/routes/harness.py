"""Queue harness operations and activity reads."""

from fastapi import APIRouter, HTTPException, Request

from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    HarnessDep,
    SharedAccessDep,
)
from backend.models import (
    AvailableClaim,
    ClaimEscalationRequest,
    ClaimRetryRequest,
    HarnessActivity,
    HarnessActivityRequest,
    HarnessRun,
    QueueRunRequest,
    RunCompletionRequest,
    RunResumeRequest,
)

router = APIRouter(prefix="/api")


@router.post("/runs", operation_id="start_queue_run")
def start_queue_run(
    request: QueueRunRequest, harness: HarnessDep, _: AgentKeyDep
) -> HarnessRun:
    """Start a capped queue run."""
    return harness.start(request.claim_cap)


@router.get("/runs/current", operation_id="get_current_run")
def get_current_run(harness: HarnessDep, _: SharedAccessDep) -> HarnessRun:
    """Return the newest queue run and its to-do list."""
    run = harness.get_current()
    if run is None:
        raise HTTPException(404, "No harness run has started")
    return run


@router.get("/runs/{run_id}", operation_id="get_run")
def get_run(run_id: str, harness: HarnessDep, _: SharedAccessDep) -> HarnessRun:
    """Return a queue run and its to-do list."""
    return harness.get(run_id)


@router.get("/runs/{run_id}/activity", operation_id="list_run_activity")
def list_run_activity(
    run_id: str, harness: HarnessDep, _: SharedAccessDep
) -> list[HarnessActivity]:
    """List a queue run's coordinator and claim-worker activity."""
    harness.get(run_id)
    return harness.activity(run_id)


@router.post("/runs/{run_id}/activity", operation_id="record_run_activity")
def record_run_activity(
    run_id: str, request: HarnessActivityRequest, harness: HarnessDep, _: AgentKeyDep
) -> HarnessActivity:
    """Record one coordinator or claim-worker activity entry."""
    return harness.record_activity(
        run_id, request.claim_id, request.source, request.kind, request.message
    )


@router.post("/runs/{run_id}/complete", operation_id="complete_queue_run")
def complete_queue_run(
    run_id: str, request: RunCompletionRequest, harness: HarnessDep, _: AgentKeyDep
) -> HarnessRun:
    """Complete a queue run with its handler summary."""
    return harness.complete(run_id, request.summary)


@router.post("/runs/{run_id}/pause", operation_id="pause_queue_run")
def pause_queue_run(
    run_id: str, harness: HarnessDep, _: CurrentHandlerDep
) -> HarnessRun:
    """Pause a queue run while preserving unfinished claim checkpoints."""
    return harness.pause(run_id)


@router.post("/runs/{run_id}/resume", operation_id="resume_queue_run")
def resume_queue_run(
    run_id: str,
    request: RunResumeRequest,
    http_request: Request,
    harness: HarnessDep,
    _: CurrentHandlerDep,
) -> HarnessRun:
    """Resume a paused queue run from its saved claim checkpoints."""
    run = harness.resume(run_id)
    try:
        http_request.app.state.resume_dispatch_runner(run_id, request.concurrency)
    except Exception as error:
        harness.pause(run_id)
        raise HTTPException(503, f"Agent service unavailable: {error}") from error
    return run


@router.post("/runs/{run_id}/cancel", operation_id="cancel_queue_run")
def cancel_queue_run(
    run_id: str, harness: HarnessDep, _: CurrentHandlerDep
) -> HarnessRun:
    """Cancel a queue run and its unfinished run to-dos."""
    return harness.cancel(run_id)


@router.post("/runs/{run_id}/claims/{claim_id}/start", operation_id="start_run_claim")
def start_run_claim(
    run_id: str, claim_id: str, harness: HarnessDep, _: AgentKeyDep
) -> None:
    """Mark one planned queue-run claim as in progress."""
    harness.begin_claim(run_id, claim_id)


@router.post(
    "/runs/{run_id}/claims/{claim_id}/complete", operation_id="complete_run_claim"
)
def complete_run_claim(
    run_id: str,
    claim_id: str,
    request: RunCompletionRequest,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> None:
    """Mark one queue-run claim as complete."""
    harness.finish_claim(run_id, claim_id, request.summary)


@router.post(
    "/runs/{run_id}/claims/{claim_id}/retry", operation_id="schedule_claim_retry"
)
def schedule_claim_retry(
    run_id: str,
    claim_id: str,
    request: ClaimRetryRequest,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> None:
    """Return one failed claim to the queue for retry."""
    harness.retry_claim(run_id, claim_id, request.reason)


@router.post(
    "/runs/{run_id}/claims/{claim_id}/left-for-handler",
    operation_id="leave_claim_for_handler",
)
def leave_claim_for_handler(
    run_id: str,
    claim_id: str,
    request: ClaimEscalationRequest,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> None:
    """Stop automatic handling of a claim and leave it for a handler."""
    harness.leave_for_handler(run_id, claim_id, request.reason)


@router.get("/claims/available", operation_id="list_available_claims")
def list_available_claims(
    harness: HarnessDep, _: SharedAccessDep
) -> list[AvailableClaim]:
    """List waiting claims eligible for automatic work."""
    return harness.available_claims()

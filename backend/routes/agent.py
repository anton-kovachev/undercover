"""Starting the agent on a claim."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Request

from backend.claim_coordination import ClaimCoordinator
from backend.dependencies import (
    AgentKeyDep,
    ClaimsDep,
    CurrentHandlerDep,
    DatabaseDep,
    EventsDep,
    HarnessDep,
    WorkflowDep,
)
from backend.models import (
    BulkRetryResponse,
    Claim,
    ClaimErrorRequest,
    ClaimStatus,
    DispatchRequest,
    RecoveryRequest,
    RunStarted,
)
from backend.routes.dispatches import prepare_dispatch, send_dispatch
from backend.runner import run_with_claim_capability

router = APIRouter(prefix="/api/claims/{claim_id}")


bulk_router = APIRouter(prefix="/api/claims")


@bulk_router.post("/retry-failed", operation_id="retry_failed_claims")
def retry_failed_claims(
    request: DispatchRequest,
    db: DatabaseDep,
    events: EventsDep,
    harness: HarnessDep,
    _: CurrentHandlerDep,
) -> BulkRetryResponse:
    """Retry every failed claim through one bounded concurrent dispatch."""
    snapshots: dict[str, tuple[object, object | None, object | None]] = {}

    def reset_failed() -> list[str]:
        rows = db.fetch_all(
            "UPDATE claims SET status = status WHERE status = ? "
            "RETURNING claim_id, dispatch_status",
            (ClaimStatus.ERROR,),
        )
        for row in rows:
            claim_id = str(row["claim_id"])
            ClaimCoordinator(db).invalidate(claim_id)
            db.execute(
                "DELETE FROM claim_resume_leases WHERE claim_id = ?", (claim_id,)
            )
            metadata = db.fetch_one(
                "SELECT retry_disabled, next_attempt_at FROM claim_harness "
                "WHERE claim_id = ?",
                (claim_id,),
            )
            snapshots[claim_id] = (
                row["dispatch_status"],
                metadata["retry_disabled"] if metadata is not None else None,
                metadata["next_attempt_at"] if metadata is not None else None,
            )
            db.execute(
                "UPDATE claims SET status = ?, dispatch_status = NULL "
                "WHERE claim_id = ?",
                (ClaimStatus.WAITING, claim_id),
            )
            db.execute(
                "UPDATE claim_harness SET retry_disabled = 0, next_attempt_at = NULL "
                "WHERE claim_id = ?",
                (claim_id,),
            )
            events.add(claim_id, "retry", "Bulk retry requested by a handler")
        return list(snapshots)

    prepared = prepare_dispatch(db, harness, request.concurrency, reset_failed)
    if prepared is None:
        return BulkRetryResponse(status="empty", retried_count=0)
    lease, run, claim_ids = prepared

    def restore_failed() -> None:
        for claim_id in claim_ids:
            dispatch_status, retry_disabled, next_attempt_at = snapshots[claim_id]
            restored = db.fetch_one(
                "UPDATE claims SET status = ?, dispatch_status = ? "
                "WHERE claim_id = ? AND status = ? RETURNING claim_id",
                (ClaimStatus.ERROR, dispatch_status, claim_id, ClaimStatus.WAITING),
            )
            if restored is not None and retry_disabled is not None:
                db.execute(
                    "UPDATE claim_harness SET retry_disabled = ?, next_attempt_at = ? "
                    "WHERE claim_id = ? AND retry_disabled = 0 "
                    "AND next_attempt_at IS NULL",
                    (retry_disabled, next_attempt_at, claim_id),
                )

    send_dispatch(db, lease, restore_failed)
    return BulkRetryResponse(
        status="started",
        retried_count=len(claim_ids),
        run_id=run.run_id,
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
    thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
    started = workflow.start_owned(claim_id, thread_id)
    thread_id = started.thread_id or thread_id
    background.add_task(
        run_with_claim_capability,
        request.app.state.runner,
        claim_id,
        thread_id,
        started.claim_lease_token,
    )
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
    started = workflow.start_owned(claim_id, thread_id)
    background.add_task(
        run_with_claim_capability,
        request.app.state.runner,
        claim_id,
        thread_id,
        started.claim_lease_token,
    )
    return RunStarted(claim_id=claim_id, thread_id=thread_id)

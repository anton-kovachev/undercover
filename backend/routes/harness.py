"""Queue harness operations and activity reads."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    DatabaseDep,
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
    OwnedRunCompletionRequest,
    QueueRunRequest,
    RunResumeRequest,
    WorkFailureRequest,
    WorkLeaseRequest,
)
from backend.routes.dispatches import send_dispatch
from backend.work_coordination import (
    CoordinatedWork,
    WorkBusy,
    WorkCoordinator,
    WorkLease,
)

router = APIRouter(prefix="/api")


@router.post("/runs", operation_id="start_queue_run")
def start_queue_run(
    request: QueueRunRequest, harness: HarnessDep, _: AgentKeyDep
) -> HarnessRun:
    """Refuse legacy agent-owned creation of a queue run."""
    raise HTTPException(409, "Start a dispatch through the backend")


def _lease(request: WorkLeaseRequest) -> WorkLease:
    return WorkLease(request.kind, request.work_id, request.lease_token, 0, None)


def _work_status(db: DatabaseDep, request: WorkLeaseRequest) -> str | None:
    table, key = {
        "dispatch": ("harness_runs", "run_id"),
        "evaluation": ("evaluations", "evaluation_id"),
        "round": ("improvement_rounds", "round_id"),
    }[request.kind]
    row = db.fetch_one(
        f"SELECT status FROM {table} WHERE {key} = ?",  # noqa: S608
        (request.work_id,),
    )
    return str(row["status"]) if row else None


@router.post("/work/heartbeat", operation_id="heartbeat_global_work")
def heartbeat_global_work(
    request: WorkLeaseRequest, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Renew the agent's current global work lease."""
    with db.transaction():
        if not WorkCoordinator(db).heartbeat(_lease(request)):
            raise HTTPException(409, "The work lease is not current")
        if _work_status(db, request) not in {"running", "planned", "evaluating"}:
            raise HTTPException(409, "The work is not active")
    return {"status": "ok"}


@router.post("/work/release", operation_id="release_global_work")
def release_global_work(
    request: WorkLeaseRequest, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Release a completed, stopped, paused or review-waiting work lease."""
    with db.transaction():
        coordinator = WorkCoordinator(db)
        if not coordinator.heartbeat(_lease(request)):
            raise HTTPException(409, "The work lease is not current")
        if _work_status(db, request) not in {
            "completed",
            "stopped",
            "paused",
            "cancelled",
            "failed",
            "finished",
            "error",
            "waiting_for_change_approval",
            "waiting_for_recipe_approval",
        }:
            raise HTTPException(409, "The work has not stopped")
        if not coordinator.release(_lease(request)):
            raise HTTPException(409, "The work lease is not current")
    return {"status": "released"}


@router.post("/work/fail", operation_id="fail_global_work")
def fail_global_work(
    request: WorkFailureRequest, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Stop failed work and release only the reporting owner's lease."""
    with db.transaction():
        coordination = CoordinatedWork(db)
        lease = _lease(request)
        coordination.leases.require_active(lease)
        coordination.stop(lease, request.reason)
        if not coordination.leases.release(lease):
            raise HTTPException(409, "The work lease is not current")
    return {"status": "stopped"}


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
    run_id: str,
    request: HarnessActivityRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> HarnessActivity:
    """Record one coordinator or claim-worker activity entry."""
    with db.transaction():
        WorkCoordinator(db).require_active(
            WorkLease("dispatch", run_id, request.lease_token, 0, None)
        )
        return harness.record_activity(
            run_id, request.claim_id, request.source, request.kind, request.message
        )


@router.post("/runs/{run_id}/complete", operation_id="complete_queue_run")
def complete_queue_run(
    run_id: str,
    request: OwnedRunCompletionRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> HarnessRun:
    """Complete an owned queue run with its handler summary."""
    with db.transaction():
        lease = WorkLease("dispatch", run_id, request.lease_token, 0, None)
        coordinator = WorkCoordinator(db)
        if not coordinator.heartbeat(lease):
            raise HTTPException(409, "The work lease is not current")
        result = harness.complete_in_transaction(run_id, request.summary)
        coordinator.release(lease)
        return result


@router.post("/runs/{run_id}/pause", operation_id="pause_queue_run")
def pause_queue_run(
    run_id: str, harness: HarnessDep, _: CurrentHandlerDep
) -> HarnessRun:
    """Pause a queue run while preserving unfinished claim checkpoints."""
    return harness.pause(run_id)


@router.post("/runs/{run_id}/agent-pause", operation_id="agent_pause_queue_run")
def agent_pause_queue_run(
    run_id: str,
    request: WorkLeaseRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> HarnessRun:
    """Pause an owned run after its workers have finished."""
    if request.kind != "dispatch" or request.work_id != run_id:
        raise HTTPException(409, "The work lease does not name this run")
    with db.transaction():
        coordinator = WorkCoordinator(db)
        lease = _lease(request)
        coordinator.require_active(lease)
        run = harness.pause_in_transaction(run_id)
        coordinator.release(lease)
        return run


@router.post("/runs/{run_id}/resume", operation_id="resume_queue_run")
def resume_queue_run(
    run_id: str,
    request: RunResumeRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    _: CurrentHandlerDep,
) -> HarnessRun:
    """Resume a paused queue run from its saved claim checkpoints."""
    try:
        with db.transaction():
            lease = CoordinatedWork(db).claim("dispatch", run_id)
            run = harness.resume_in_transaction(run_id, request.concurrency)
    except WorkBusy as error:
        raise HTTPException(409, str(error)) from error

    def restore_pause() -> None:
        db.execute(
            "UPDATE harness_runs SET status = 'paused' WHERE run_id = ?", (run_id,)
        )

    send_dispatch(db, lease, restore_pause)
    return run


@router.post("/runs/{run_id}/cancel", operation_id="cancel_queue_run")
def cancel_queue_run(
    run_id: str, harness: HarnessDep, _: CurrentHandlerDep
) -> HarnessRun:
    """Cancel a queue run and its unfinished run to-dos."""
    return harness.cancel(run_id)


@router.post("/runs/{run_id}/claims/{claim_id}/start", operation_id="start_run_claim")
def start_run_claim(
    run_id: str,
    claim_id: str,
    request: WorkLeaseRequest,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> None:
    """Mark one planned queue-run claim as in progress."""
    if request.kind != "dispatch" or request.work_id != run_id:
        raise HTTPException(409, "The work lease does not name this run")
    harness.begin_claim(run_id, claim_id, request.lease_token)


@router.post(
    "/runs/{run_id}/claims/{claim_id}/complete", operation_id="complete_run_claim"
)
def complete_run_claim(
    run_id: str,
    claim_id: str,
    request: OwnedRunCompletionRequest,
    harness: HarnessDep,
    _: AgentKeyDep,
) -> None:
    """Mark one queue-run claim as complete."""
    harness.finish_claim(run_id, claim_id, request.summary, request.lease_token)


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
    harness.retry_claim(run_id, claim_id, request.reason, request.lease_token)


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
    harness.leave_for_handler(run_id, claim_id, request.reason, request.lease_token)


@router.get("/claims/available", operation_id="list_available_claims")
def list_available_claims(
    harness: HarnessDep, _: SharedAccessDep
) -> list[AvailableClaim]:
    """List waiting claims eligible for automatic work."""
    return harness.available_claims()

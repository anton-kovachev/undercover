"""Evaluation and scoreboard operations."""

import uuid

from fastapi import APIRouter, HTTPException, Request

from backend import invocation
from backend.database import Database
from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    DatabaseDep,
    EvaluationsDep,
    SharedAccessDep,
    api_key_matches,
)
from backend.invocation import AgentDeliveryError, AgentDeliveryUncertain, AgentRefusal
from backend.models import (
    AgentEvaluationStopRequest,
    Evaluation,
    EvaluationRequest,
    EvaluationResultRequest,
    EvaluationStopRequest,
    WorkLeaseRequest,
)
from backend.work_coordination import (
    CoordinatedWork,
    WorkBusy,
    WorkCoordinator,
    WorkLease,
)

router = APIRouter(prefix="/api/evaluations")


def _require_evaluation_owner(
    db: Database,
    evaluation_id: str,
    lease: WorkLease,
    *,
    allow_planned: bool = False,
) -> WorkLease:
    if lease.kind not in {"evaluation", "round"}:
        raise HTTPException(409, "The evaluation is not owned by this work")
    WorkCoordinator(db).require_active(lease)
    row = db.fetch_one(
        "SELECT status, round_id FROM evaluations WHERE evaluation_id = ?",
        (evaluation_id,),
    )
    if row is None:
        raise HTTPException(404, "Evaluation not found")
    expected_kind = "round" if row["round_id"] else "evaluation"
    expected_id = row["round_id"] or evaluation_id
    if lease.kind != expected_kind or lease.work_id != expected_id:
        raise HTTPException(409, "The evaluation is not owned by this work")
    allowed = {"planned", "running"} if allow_planned else {"running"}
    if row["status"] not in allowed:
        raise HTTPException(409, "The evaluation is not active")
    return lease


@router.post("", operation_id="start_evaluation")
def start_evaluation(
    request: EvaluationRequest,
    evaluations: EvaluationsDep,
    current: CurrentHandlerDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Refuse legacy agent-owned creation of a standalone evaluation."""
    raise HTTPException(409, "Start an evaluation through the backend")


@router.post("/run", operation_id="run_evaluation")
def run_evaluation_route(
    request: EvaluationRequest,
    db: DatabaseDep,
    evaluations: EvaluationsDep,
    current: CurrentHandlerDep,
) -> dict[str, str]:
    """Create and start an isolated evaluation through the agent."""
    _require_action_handler(current)
    coordination = CoordinatedWork(db)
    evaluation_id = f"EVAL-{uuid.uuid4().hex[:8].upper()}"
    try:
        with db.transaction():
            lease = coordination.claim("evaluation", evaluation_id)
            evaluations.create(
                request.set_label,
                request.concurrency,
                request.tiny,
                evaluation_id=evaluation_id,
            )
            evaluations.start(evaluation_id)
    except WorkBusy as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        invocation.invoke_agent(
            {
                "operation": "work_run",
                "run_id": evaluation_id,
                "lease_token": lease.token,
            }
        )
    except AgentDeliveryError as error:
        coordination.fail_delivery(lease, str(error))
        code = 409 if isinstance(error, AgentRefusal) else 503
        raise HTTPException(code, f"Agent did not take the work: {error}") from error
    except AgentDeliveryUncertain as error:
        raise HTTPException(
            503, f"Delivery uncertain; reload to check: {error}"
        ) from error
    return {"status": "started", "evaluation_id": evaluation_id}


@router.get("", operation_id="list_evaluations")
def list_evaluations(
    evaluations: EvaluationsDep, _: SharedAccessDep
) -> list[Evaluation]:
    """List scoreboard evaluations newest first."""
    return evaluations.list()


@router.get("/{evaluation_id}", operation_id="get_evaluation")
def get_evaluation(
    evaluation_id: str, evaluations: EvaluationsDep, _: SharedAccessDep
) -> Evaluation:
    """Return one evaluation and its claim comparisons."""
    try:
        return evaluations.get(evaluation_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{evaluation_id}/start", operation_id="begin_evaluation")
def begin_evaluation(
    evaluation_id: str,
    request: WorkLeaseRequest,
    db: DatabaseDep,
    evaluations: EvaluationsDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Mark an owned evaluation as running."""
    try:
        with db.transaction():
            _require_evaluation_owner(
                db,
                evaluation_id,
                WorkLease(request.kind, request.work_id, request.lease_token, 0, None),
                allow_planned=True,
            )
            return evaluations.start(evaluation_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post(
    "/{evaluation_id}/claims/{copy_claim_id}/result",
    operation_id="record_evaluation_result",
)
def record_evaluation_result(
    evaluation_id: str,
    copy_claim_id: str,
    request: EvaluationResultRequest,
    db: DatabaseDep,
    evaluations: EvaluationsDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Record an isolated claim result without exposing the answer key."""
    with db.transaction():
        _require_evaluation_owner(
            db,
            evaluation_id,
            WorkLease(request.kind, request.work_id, request.lease_token, 0, None),
        )
        evaluations.record_result(
            evaluation_id,
            copy_claim_id,
            request.decision,
            request.payout,
            request.reason,
            request.status,
            request.cost,
            request.duration_seconds,
        )
    return {"status": "recorded"}


@router.post("/{evaluation_id}/complete", operation_id="complete_evaluation")
def complete_evaluation(
    evaluation_id: str,
    request: WorkLeaseRequest,
    db: DatabaseDep,
    evaluations: EvaluationsDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Calculate and store an owned evaluation scoreboard."""
    try:
        with db.transaction():
            lease = _require_evaluation_owner(
                db,
                evaluation_id,
                WorkLease(request.kind, request.work_id, request.lease_token, 0, None),
            )
        return evaluations.complete(evaluation_id, lease)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{evaluation_id}/stop", operation_id="stop_evaluation")
def stop_evaluation(
    evaluation_id: str,
    request: EvaluationStopRequest,
    http_request: Request,
    evaluations: EvaluationsDep,
    current: CurrentHandlerDep,
    _: SharedAccessDep,
) -> Evaluation:
    """Stop a running evaluation at a handler's request."""
    _require_action_handler(current)
    if current is None and api_key_matches(http_request):
        raise HTTPException(403, "The agent must stop its owned evaluation")
    try:
        return evaluations.stop(evaluation_id, request.reason)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{evaluation_id}/agent-stop", operation_id="stop_owned_evaluation")
def stop_owned_evaluation(
    evaluation_id: str,
    request: AgentEvaluationStopRequest,
    db: DatabaseDep,
    evaluations: EvaluationsDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Stop an evaluation only while its agent owns the work."""
    with db.transaction():
        lease = _require_evaluation_owner(
            db,
            evaluation_id,
            WorkLease(request.kind, request.work_id, request.lease_token, 0, None),
        )
        result = evaluations.stop(evaluation_id, request.reason)
        if lease.kind == "evaluation":
            WorkCoordinator(db).release(lease)
        return result


def _require_action_handler(current: object) -> None:
    """Require authentication for handler actions when enabled."""
    if current is None:
        return

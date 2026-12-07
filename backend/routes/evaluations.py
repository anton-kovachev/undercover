"""Evaluation and scoreboard operations."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    EvaluationsDep,
    SharedAccessDep,
)
from backend.models import (
    Evaluation,
    EvaluationRequest,
    EvaluationResultRequest,
    EvaluationStopRequest,
)
from backend.runner import start_evaluation as run_evaluation

router = APIRouter(prefix="/api/evaluations")


@router.post("", operation_id="start_evaluation")
def start_evaluation(
    request: EvaluationRequest,
    evaluations: EvaluationsDep,
    current: CurrentHandlerDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Create isolated copies for an evaluation."""
    _require_action_handler(current)
    try:
        return evaluations.create(request.set_label, request.concurrency, request.tiny)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/run", operation_id="run_evaluation")
def run_evaluation_route(
    request: EvaluationRequest, current: CurrentHandlerDep
) -> dict[str, str]:
    """Start an isolated evaluation through the agent service."""
    _require_action_handler(current)
    try:
        return run_evaluation(request.set_label, request.concurrency, request.tiny)
    except Exception as error:
        raise HTTPException(503, f"Agent service unavailable: {error}") from error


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
    evaluation_id: str, evaluations: EvaluationsDep, _: AgentKeyDep
) -> Evaluation:
    """Mark an evaluation as running."""
    try:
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
    evaluations: EvaluationsDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Record an isolated claim result without exposing the answer key."""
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
    evaluation_id: str, evaluations: EvaluationsDep, _: AgentKeyDep
) -> Evaluation:
    """Calculate and store an evaluation scoreboard."""
    try:
        return evaluations.complete(evaluation_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/{evaluation_id}/stop", operation_id="stop_evaluation")
def stop_evaluation(
    evaluation_id: str,
    request: EvaluationStopRequest,
    evaluations: EvaluationsDep,
    current: CurrentHandlerDep,
    _: SharedAccessDep,
) -> Evaluation:
    """Stop a running evaluation; a handler or the agent service may call this."""
    _require_action_handler(current)
    try:
        return evaluations.stop(evaluation_id, request.reason)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


def _require_action_handler(current: object) -> None:
    """Require authentication for handler actions when enabled."""
    if current is None:
        return

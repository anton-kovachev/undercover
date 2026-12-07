"""Improvement-round lifecycle operations."""

import contextlib

import httpx
from fastapi import APIRouter, HTTPException

from backend.auth import AuthenticatedHandler
from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    ImprovementDep,
    SharedAccessDep,
)
from backend.models import (
    Evaluation,
    ImprovementConfigurationProposalRequest,
    ImprovementCostRequest,
    ImprovementDecisionRequest,
    ImprovementEvaluationRequest,
    ImprovementFailureRequest,
    ImprovementProgressRequest,
    ImprovementProposal,
    ImprovementRecipeProposalRequest,
    ImprovementRecordedDecisionRequest,
    ImprovementRound,
    ImprovementStartRequest,
)
from backend.runner import relay_improvement_decision, start_improvement

router = APIRouter(prefix="/api/improvement")


@router.post(
    "/rounds/{round_id}/proposals/configuration",
    operation_id="create_improvement_configuration_proposal",
)
def create_configuration_proposal(
    round_id: str,
    request: ImprovementConfigurationProposalRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Persist a configuration proposal from the improver service."""
    try:
        return improvement.propose_configuration(
            round_id,
            request.instructions,
            request.model,
            request.reasoning_effort,
            request.change_summary,
            request.reason,
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post(
    "/rounds/{round_id}/proposals/recipe",
    operation_id="create_improvement_recipe_proposal",
)
def create_recipe_proposal(
    round_id: str,
    request: ImprovementRecipeProposalRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Persist a recipe proposal from the improver service."""
    try:
        return improvement.propose_recipe(
            round_id, request.recipe, request.change_summary, request.reason
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post(
    "/rounds/{round_id}/evaluations", operation_id="create_improvement_evaluation"
)
def create_round_evaluation(
    round_id: str,
    request: ImprovementEvaluationRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Create an evaluation for the round, refused if the budget cannot pay."""
    try:
        return improvement.create_evaluation(
            round_id,
            request.set_label,
            request.tiny,
            request.concurrency,
            request.configuration_version,
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post(
    "/proposals/{proposal_id}/record-decision",
    operation_id="record_improvement_decision",
)
def record_decision(
    proposal_id: str,
    request: ImprovementRecordedDecisionRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Record a handler's decision, relayed by the agent service."""
    try:
        return improvement.decide_proposal(
            proposal_id, request.handler_id, request.approved, request.reason
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/progress", operation_id="set_improvement_progress")
def set_progress(
    round_id: str,
    request: ImprovementProgressRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record what the improver is doing, from the improver service."""
    try:
        return improvement.set_progress(round_id, request.progress)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/cost", operation_id="set_improvement_cost")
def set_cost(
    round_id: str,
    request: ImprovementCostRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record the improver's own model cost so far, from the improver service."""
    improvement.set_cost(round_id, request.cost)
    return improvement.get(round_id)


@router.post("/rounds/{round_id}/conclude", operation_id="conclude_improvement_round")
def conclude_round(
    round_id: str, improvement: ImprovementDep, _: AgentKeyDep
) -> ImprovementRound:
    """Apply the keep-or-roll-back rule to the tried version."""
    try:
        return improvement.conclude(round_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/finish", operation_id="finish_improvement_round")
def finish_round(
    round_id: str, improvement: ImprovementDep, _: AgentKeyDep
) -> ImprovementRound:
    """Close the round when the improver is done."""
    try:
        return improvement.finish(round_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/fail", operation_id="fail_improvement_round")
def fail_round(
    round_id: str,
    request: ImprovementFailureRequest,
    improvement: ImprovementDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record an unexpected improver failure."""
    return improvement.fail(round_id, request.reason)


@router.post("/rounds", operation_id="start_improvement_round")
def start_round(
    request: ImprovementStartRequest,
    improvement: ImprovementDep,
    current: CurrentHandlerDep,
) -> ImprovementRound:
    """Start one durable improvement round."""
    _require_senior(current)
    try:
        round_record = improvement.start(
            request.reason,
            current.handler.handler_id if current else "local-handler",
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    # The agent service picks an open round up when it next starts.
    with contextlib.suppress(httpx.HTTPError):
        start_improvement(round_record.round_id)
    return round_record


@router.get("/rounds", operation_id="list_improvement_rounds")
def list_rounds(
    improvement: ImprovementDep, _: SharedAccessDep
) -> list[ImprovementRound]:
    """List improvement rounds newest first."""
    return improvement.list()


@router.get("/rounds/current", operation_id="get_current_improvement_round")
def current_round(
    improvement: ImprovementDep, _: SharedAccessDep
) -> ImprovementRound | None:
    """Return the open improvement round."""
    return improvement.current()


@router.get("/rounds/{round_id}", operation_id="get_improvement_round")
def get_round(
    round_id: str, improvement: ImprovementDep, _: SharedAccessDep
) -> ImprovementRound:
    """Return one durable improvement round."""
    try:
        return improvement.get(round_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post("/rounds/{round_id}/stop", operation_id="stop_improvement_round")
def stop_round(
    round_id: str,
    improvement: ImprovementDep,
    current: CurrentHandlerDep,
) -> ImprovementRound:
    """Stop one open improvement round."""
    _require_senior(current)
    try:
        return improvement.stop(round_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get(
    "/proposals/{proposal_id}",
    operation_id="get_improvement_proposal",
)
def get_proposal(
    proposal_id: str, improvement: ImprovementDep, _: SharedAccessDep
) -> ImprovementProposal:
    """Return one pending or decided proposal."""
    try:
        return improvement.get_proposal(proposal_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.post(
    "/proposals/{proposal_id}/decision",
    operation_id="decide_improvement_proposal",
)
def decide_proposal(
    proposal_id: str,
    request: ImprovementDecisionRequest,
    improvement: ImprovementDep,
    current: CurrentHandlerDep,
) -> ImprovementProposal:
    """Approve or reject an improver proposal."""
    handler = _require_senior(current)
    handler_id = handler.handler.handler_id if handler else "local-handler"
    try:
        improvement.get_proposal(proposal_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    try:
        relay_improvement_decision(
            proposal_id, handler_id, request.approved, request.reason
        )
    except httpx.HTTPStatusError as error:
        raise HTTPException(409, error.response.text) from error
    except httpx.HTTPError:
        # No agent service: record the answer now; it resumes the round on restart.
        try:
            improvement.decide_proposal(
                proposal_id, handler_id, request.approved, request.reason
            )
        except ValueError as refusal:
            raise HTTPException(409, str(refusal)) from refusal
    return improvement.get_proposal(proposal_id)


@router.get(
    "/rounds/{round_id}/proposals",
    operation_id="list_improvement_proposals",
)
def list_proposals(
    round_id: str, improvement: ImprovementDep, _: SharedAccessDep
) -> list[ImprovementProposal]:
    """List proposals belonging to one improvement round."""
    try:
        return improvement.proposals(round_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


def _require_senior(
    current: AuthenticatedHandler | None,
) -> AuthenticatedHandler | None:
    """Require a senior handler for improvement actions."""
    if current is None:
        return None
    if not current.handler.can_approve_over_limit:
        raise HTTPException(403, "Only senior handlers can control improvement rounds")
    return current

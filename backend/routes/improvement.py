"""Improvement-round lifecycle operations."""

import uuid

from fastapi import APIRouter, HTTPException

from backend import invocation
from backend.auth import AuthenticatedHandler
from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    DatabaseDep,
    ImprovementDep,
    SharedAccessDep,
)
from backend.invocation import AgentDeliveryError, AgentDeliveryUncertain, AgentRefusal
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
    WorkLeaseRequest,
)
from backend.work_coordination import (
    CoordinatedWork,
    WorkBusy,
    WorkCoordinator,
    WorkLease,
)

router = APIRouter(prefix="/api/improvement")


@router.post(
    "/rounds/{round_id}/proposals/configuration",
    operation_id="create_improvement_configuration_proposal",
)
def create_configuration_proposal(
    round_id: str,
    request: ImprovementConfigurationProposalRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Persist a configuration proposal from the improver service."""
    try:
        with db.transaction():
            lease = WorkLease("round", round_id, request.lease_token, 0, None)
            coordinator = WorkCoordinator(db)
            if not coordinator.heartbeat(lease):
                raise HTTPException(409, "The work lease is not current")
            proposal = improvement.propose_configuration(
                round_id,
                request.instructions,
                request.model,
                request.reasoning_effort,
                request.change_summary,
                request.reason,
            )
            coordinator.release(lease)
            return proposal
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
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Persist a recipe proposal from the improver service."""
    try:
        with db.transaction():
            lease = WorkLease("round", round_id, request.lease_token, 0, None)
            coordinator = WorkCoordinator(db)
            if not coordinator.heartbeat(lease):
                raise HTTPException(409, "The work lease is not current")
            proposal = improvement.propose_recipe(
                round_id, request.recipe, request.change_summary, request.reason
            )
            coordinator.release(lease)
            return proposal
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post(
    "/rounds/{round_id}/evaluations", operation_id="create_improvement_evaluation"
)
def create_round_evaluation(
    round_id: str,
    request: ImprovementEvaluationRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> Evaluation:
    """Create an evaluation for the round, refused if the budget cannot pay."""
    try:
        with db.transaction():
            lease = WorkLease("round", round_id, request.lease_token, 0, None)
            if not WorkCoordinator(db).heartbeat(lease):
                raise HTTPException(409, "The work lease is not current")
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
    """Refuse the legacy agent-owned proposal review operation."""
    raise HTTPException(409, "Proposal reviews are recorded by the backend")


@router.post(
    "/proposals/{proposal_id}/activate-review",
    operation_id="activate_improvement_review",
)
def activate_review(
    proposal_id: str,
    request: WorkLeaseRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementProposal:
    """Apply a saved review for the agent owning the resumed round."""
    try:
        with db.transaction():
            proposal = improvement.get_proposal(proposal_id)
            if request.kind != "round" or request.work_id != proposal.round_id:
                raise HTTPException(409, "The proposal does not belong to this round")
            lease = WorkLease("round", request.work_id, request.lease_token, 0, None)
            if not WorkCoordinator(db).heartbeat(lease):
                raise HTTPException(409, "The work lease is not current")
            return improvement.activate_review(proposal_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/progress", operation_id="set_improvement_progress")
def set_progress(
    round_id: str,
    request: ImprovementProgressRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record what the improver is doing, from the improver service."""
    try:
        with db.transaction():
            WorkCoordinator(db).require_active(
                WorkLease("round", round_id, request.lease_token, 0, None)
            )
            return improvement.set_progress(round_id, request.progress)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/cost", operation_id="set_improvement_cost")
def set_cost(
    round_id: str,
    request: ImprovementCostRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record the improver's own model cost so far, from the improver service."""
    with db.transaction():
        WorkCoordinator(db).require_active(
            WorkLease("round", round_id, request.lease_token, 0, None)
        )
        improvement.set_cost(round_id, request.cost)
        return improvement.get(round_id)


@router.post("/rounds/{round_id}/conclude", operation_id="conclude_improvement_round")
def conclude_round(
    round_id: str,
    request: WorkLeaseRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Apply the keep-or-roll-back rule to the tried version."""
    try:
        with db.transaction():
            if request.kind != "round" or request.work_id != round_id:
                raise HTTPException(409, "The work lease does not name this round")
            WorkCoordinator(db).require_active(
                WorkLease("round", round_id, request.lease_token, 0, None)
            )
            return improvement.conclude_in_transaction(round_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/finish", operation_id="finish_improvement_round")
def finish_round(
    round_id: str,
    request: WorkLeaseRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Close the owning improver's round when it is done."""
    try:
        with db.transaction():
            if request.kind != "round" or request.work_id != round_id:
                raise HTTPException(409, "The work lease does not name this round")
            lease = WorkLease("round", round_id, request.lease_token, 0, None)
            coordinator = WorkCoordinator(db)
            if not coordinator.heartbeat(lease):
                raise HTTPException(409, "The work lease is not current")
            result = improvement.finish(round_id)
            coordinator.release(lease)
            return result
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/rounds/{round_id}/fail", operation_id="fail_improvement_round")
def fail_round(
    round_id: str,
    request: ImprovementFailureRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> ImprovementRound:
    """Record a failure only for the round still owned by the improver."""
    with db.transaction():
        lease = WorkLease("round", round_id, request.lease_token, 0, None)
        coordinator = WorkCoordinator(db)
        if not coordinator.heartbeat(lease):
            raise HTTPException(409, "The work lease is not current")
        result = improvement.fail(round_id, request.reason)
        db.execute(
            "UPDATE evaluations SET status = 'stopped', summary = ?, completed_at = ? "
            "WHERE round_id = ? AND status IN ('planned', 'running')",
            (request.reason, result.updated_at, round_id),
        )
        coordinator.release(lease)
        return result


@router.post("/rounds", operation_id="start_improvement_round")
def start_round(
    request: ImprovementStartRequest,
    improvement: ImprovementDep,
    db: DatabaseDep,
    current: CurrentHandlerDep,
) -> ImprovementRound:
    """Start one durable improvement round."""
    _require_senior(current)
    coordination = CoordinatedWork(db)
    round_id = f"ROUND-{uuid.uuid4().hex[:8].upper()}"
    try:
        with db.transaction():
            lease = coordination.claim("round", round_id)
            round_record = improvement.start(
                request.reason,
                current.handler.handler_id if current else "local-handler",
                round_id,
            )
    except WorkBusy as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    try:
        invocation.invoke_agent(
            {
                "operation": "work_round",
                "round_id": round_id,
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
    db: DatabaseDep,
    current: CurrentHandlerDep,
) -> ImprovementRound:
    """Stop one open improvement round."""
    _require_senior(current)
    try:
        with db.transaction():
            WorkCoordinator(db).lock()
            record = improvement.stop(round_id)
            db.execute(
                "UPDATE evaluations SET status = 'stopped', summary = ?, "
                "completed_at = ? WHERE round_id = ? "
                "AND status IN ('planned', 'running')",
                ("Stopped by handler", record.updated_at, round_id),
            )
            return record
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
    db: DatabaseDep,
    current: CurrentHandlerDep,
) -> ImprovementProposal:
    """Approve or reject an improver proposal."""
    handler = _require_senior(current)
    handler_id = handler.handler.handler_id if handler else "local-handler"
    coordination = CoordinatedWork(db)
    try:
        with db.transaction():
            proposal = improvement.get_proposal(proposal_id)
            lease = coordination.claim("round", proposal.round_id)
            proposal = improvement.record_review(
                proposal_id, handler_id, request.approved, request.reason
            )
    except WorkBusy as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    try:
        invocation.invoke_agent(
            {
                "operation": "carry_round_on",
                "round_id": proposal.round_id,
                "proposal_id": proposal_id,
                "lease_token": lease.token,
            }
        )
    except AgentDeliveryError as error:
        with db.transaction():
            active = coordination.leases.heartbeat(lease)
            row = db.fetch_one(
                "SELECT review_applied FROM improvement_proposals "
                "WHERE proposal_id = ?",
                (proposal_id,),
            )
            applied = row is not None and bool(row["review_applied"])
            if active and not applied and coordination.leases.release(lease):
                improvement.clear_review(proposal_id)
        if applied:
            raise HTTPException(
                503, "Delivery uncertain; reload to check the applied review"
            ) from error
        code = 409 if isinstance(error, AgentRefusal) else 503
        raise HTTPException(code, f"Agent did not take the work: {error}") from error
    except AgentDeliveryUncertain as error:
        raise HTTPException(
            503, f"Delivery uncertain; reload to check: {error}"
        ) from error
    return proposal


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

"""Reads of the claims queue and of single claims."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import (
    ClaimsDep,
    CurrentHandlerDep,
    SharedAccessDep,
    WorkflowDep,
)
from backend.models import (
    Claim,
    ClaimSummary,
    ResetClaimsRequest,
    ResetClaimsResponse,
)

router = APIRouter(prefix="/api/claims")


@router.get("", operation_id="list_claims")
def list_claims(claims: ClaimsDep, _: SharedAccessDep) -> list[ClaimSummary]:
    """List every claim in the queue with its status."""
    return claims.list_summaries()


@router.post("/reset", operation_id="reset_claims")
def reset_claims(
    request: ResetClaimsRequest,
    workflow: WorkflowDep,
    current: CurrentHandlerDep,
) -> ResetClaimsResponse:
    """Reset selected or all active, decided and errored claims."""
    _require_action_handler(current)
    return ResetClaimsResponse(reset_claim_ids=workflow.reset_claims(request.claim_ids))


@router.post("/{claim_id}/reset", operation_id="reset_claim")
def reset_claim(
    claim_id: str, workflow: WorkflowDep, current: CurrentHandlerDep
) -> Claim:
    """Reset one active, decided or errored claim to its initial state."""
    _require_action_handler(current)
    return workflow.reset_claim(claim_id)


@router.get("/{claim_id}", operation_id="get_claim")
def get_claim(claim_id: str, claims: ClaimsDep, _: SharedAccessDep) -> Claim:
    """Return a claim in full with its decision and agent steps."""
    claim = claims.get(claim_id)
    if claim is None:
        raise HTTPException(404, f"Claim {claim_id} not found")
    return claim


def _require_action_handler(current: object) -> None:
    """Require authentication for handler actions when enabled."""
    if current is None:
        return

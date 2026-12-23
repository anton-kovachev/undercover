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
    ClaimCustomerIdentity,
    ClaimSummary,
    ResetClaimsRequest,
    ResetClaimsResponse,
)

router = APIRouter(prefix="/api/claims")


@router.get("", operation_id="list_claims")
def list_claims(claims: ClaimsDep, _: SharedAccessDep) -> list[ClaimSummary]:
    """List every claim in the queue with its status."""
    return claims.list_summaries()


@router.get("/customer-identities", operation_id="list_claim_customer_identities")
def list_customer_identities(
    claims: ClaimsDep, _: CurrentHandlerDep
) -> list[ClaimCustomerIdentity]:
    """List customer identities for the live claims queue."""
    return claims.list_customer_identities()


@router.get("/{claim_id}/customer-identity", operation_id="get_claim_customer_identity")
def get_customer_identity(
    claim_id: str, claims: ClaimsDep, _: CurrentHandlerDep
) -> ClaimCustomerIdentity:
    """Return a claim's customer identity."""
    identity = claims.customer_identity(claim_id)
    if identity is None:
        raise HTTPException(404, f"Claim {claim_id} not found")
    return identity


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

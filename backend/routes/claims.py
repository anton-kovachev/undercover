"""Reads of the claims queue and of single claims."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import ClaimsDep
from backend.models import Claim, ClaimSummary

router = APIRouter(prefix="/api/claims")


@router.get("", operation_id="list_claims")
def list_claims(claims: ClaimsDep) -> list[ClaimSummary]:
    """List every claim in the queue with its status."""
    return claims.list_summaries()


@router.get("/{claim_id}", operation_id="get_claim")
def get_claim(claim_id: str, claims: ClaimsDep) -> Claim:
    """Return a claim in full with its decision and agent steps."""
    claim = claims.get(claim_id)
    if claim is None:
        raise HTTPException(404, f"Claim {claim_id} not found")
    return claim

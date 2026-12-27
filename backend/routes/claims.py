"""Reads of the claims queue and of single claims."""

import logging
import os

from fastapi import APIRouter, HTTPException

from backend import invocation
from backend.dependencies import (
    ClaimsDep,
    CurrentHandlerDep,
    DatabaseDep,
    SharedAccessDep,
    WorkflowDep,
)
from backend.models import (
    Claim,
    ClaimCustomerIdentity,
    ClaimReset,
    ClaimSummary,
    MemoryCleanupStatus,
    ResetClaimsRequest,
    ResetClaimsResponse,
)

router = APIRouter(prefix="/api/claims")
logger = logging.getLogger(__name__)


def _trigger_runtime_cleanup() -> None:
    if not os.getenv("UNDERCOVER_AGENT_RUNTIME"):
        return
    try:
        invocation.invoke_agent({"operation": "reconcile_memory"})
    except (invocation.AgentDeliveryError, invocation.AgentDeliveryUncertain) as error:
        logger.warning(
            "Memory cleanup remains queued after Runtime trigger failure (%s)",
            type(error).__name__,
        )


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
    selected = workflow.reset_claims(request.claim_ids)
    if selected:
        _trigger_runtime_cleanup()
    return ResetClaimsResponse(
        reset_claim_ids=selected,
        memory_cleanup="pending" if selected else "not_required",
    )


@router.post("/{claim_id}/reset", operation_id="reset_claim")
def reset_claim(
    claim_id: str, workflow: WorkflowDep, current: CurrentHandlerDep
) -> ClaimReset:
    """Reset one active, decided or errored claim to its initial state."""
    _require_action_handler(current)
    claim = workflow.reset_claim(claim_id)
    _trigger_runtime_cleanup()
    return ClaimReset(**claim.model_dump())


@router.get("/{claim_id}/memory-cleanup", operation_id="claim_memory_cleanup")
def claim_memory_cleanup(
    claim_id: str, db: DatabaseDep, _: CurrentHandlerDep
) -> list[MemoryCleanupStatus]:
    """List physical memory cleanup work for a claim."""
    rows = db.fetch_all(
        "SELECT cleanup_id, status, created_at, attempts, last_error "
        "FROM memory_cleanup_tasks "
        "WHERE claim_id = ? ORDER BY created_at, cleanup_id",
        (claim_id,),
    )
    return [MemoryCleanupStatus(**dict(row)) for row in rows]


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

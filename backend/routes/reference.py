"""Reads of policies, customer history, documents and handlers."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import CompanyDep, CustomersDep, HandlersDep, PoliciesDep
from backend.documents import read_instructions, read_policy_wording
from backend.models import (
    ApprovalLimit,
    ClaimHistoryEntry,
    Handler,
    PolicyDetail,
    TextDocument,
)

router = APIRouter(prefix="/api")


@router.get("/policies/{policy_id}", operation_id="get_policy")
def get_policy(policy_id: str, policies: PoliciesDep) -> PolicyDetail:
    """Return a policy with its plan limits and add-ons."""
    policy = policies.get_detail(policy_id)
    if policy is None:
        raise HTTPException(404, f"Policy {policy_id} not found")
    return policy


@router.get("/customers/{customer_id}/claim-history", operation_id="get_claim_history")
def get_claim_history(
    customer_id: str, customers: CustomersDep
) -> list[ClaimHistoryEntry]:
    """Return the earlier claims of a customer."""
    history = customers.claim_history(customer_id)
    if history is None:
        raise HTTPException(404, f"Customer {customer_id} not found")
    return history


@router.get("/policy-wording", operation_id="get_policy_wording")
def get_policy_wording() -> TextDocument:
    """Return the policy wording text."""
    return TextDocument(text=read_policy_wording())


@router.get("/instructions", operation_id="get_instructions")
def get_instructions() -> TextDocument:
    """Return the agent's instructions, read only."""
    return TextDocument(text=read_instructions())


@router.get("/handlers", operation_id="list_handlers")
def list_handlers(handlers: HandlersDep) -> list[Handler]:
    """List the claims handlers who can sign off payouts."""
    return handlers.list_all()


@router.get("/approval-limit", operation_id="get_approval_limit")
def get_approval_limit(company: CompanyDep) -> ApprovalLimit:
    """Return the payout above which a handler must sign off."""
    return ApprovalLimit(limit=company.get().payout_approval_limit)

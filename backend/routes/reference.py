"""Reads of policies, customer history, documents and handlers."""

from fastapi import APIRouter, HTTPException

from backend.claim_coordination import ClaimCoordinator
from backend.dependencies import (
    ClaimsDep,
    CompanyDep,
    ConfigurationDep,
    CustomersDep,
    DatabaseDep,
    HandlersDep,
    PoliciesDep,
    SharedAccessDep,
)
from backend.documents import POLICY_WORDING, DocumentRepository
from backend.models import (
    ApprovalLimit,
    ClaimHistoryEntry,
    Handler,
    PayoutRequest,
    PayoutResponse,
    PolicyDetail,
    TextDocument,
)
from backend.payout import PayoutLine, work_out_payout

router = APIRouter(prefix="/api")


@router.get("/policies/{policy_id}", operation_id="get_policy")
def get_policy(
    policy_id: str, policies: PoliciesDep, _: SharedAccessDep
) -> PolicyDetail:
    """Return a policy with its plan limits and add-ons."""
    policy = policies.get_detail(policy_id)
    if policy is None:
        raise HTTPException(404, f"Policy {policy_id} not found")
    return policy


@router.get("/customers/{customer_id}/claim-history", operation_id="get_claim_history")
def get_claim_history(
    customer_id: str, customers: CustomersDep, _: SharedAccessDep
) -> list[ClaimHistoryEntry]:
    """Return the earlier claims of a customer."""
    history = customers.claim_history(customer_id)
    if history is None:
        raise HTTPException(404, f"Customer {customer_id} not found")
    return history


@router.get("/policy-wording", operation_id="get_policy_wording")
def get_policy_wording(db: DatabaseDep, _: SharedAccessDep) -> TextDocument:
    """Return the policy wording text."""
    text = DocumentRepository(db).text(POLICY_WORDING)
    if text is None:
        raise HTTPException(404, "The policy wording has not been loaded")
    return TextDocument(text=text)


@router.get("/instructions", operation_id="get_instructions")
def get_instructions(
    configuration: ConfigurationDep, _: SharedAccessDep
) -> TextDocument:
    """Return the current version's instructions, read only."""
    return TextDocument(text=configuration.current_configuration().instructions)


@router.get("/handlers", operation_id="list_handlers")
def list_handlers(handlers: HandlersDep, _: SharedAccessDep) -> list[Handler]:
    """List the claims handlers who can sign off payouts."""
    return handlers.list_all()


@router.get("/approval-limit", operation_id="get_approval_limit")
def get_approval_limit(company: CompanyDep, _: SharedAccessDep) -> ApprovalLimit:
    """Return the payout above which a handler must sign off."""
    return ApprovalLimit(limit=company.get().payout_approval_limit)


@router.post("/payout", operation_id="calculate_payout")
def calculate_payout(
    request: PayoutRequest,
    policies: PoliciesDep,
    claims: ClaimsDep,
    db: DatabaseDep,
    _: SharedAccessDep,
) -> PayoutResponse:
    """Calculate a claim's payout from the policy rules and keep the calculation."""
    with db.transaction():
        ClaimCoordinator(db).require_current(
            request.claim_id, request.claim_lease_token
        )
        return _calculate_payout(request, policies, claims)


def _calculate_payout(
    request: PayoutRequest, policies: PoliciesDep, claims: ClaimsDep
) -> PayoutResponse:
    claim = claims.get(request.claim_id)
    if claim is None:
        raise HTTPException(404, f"Claim {request.claim_id} not found")
    if claim.policy_id != request.policy_id:
        raise HTTPException(
            422, f"Claim {request.claim_id} is not under policy {request.policy_id}"
        )
    policy = policies.get_detail(request.policy_id)
    if policy is None:
        raise HTTPException(404, f"Policy {request.policy_id} not found")
    raw_policy = {
        "plan": policy.plan.plan,
        "add_ons": [add_on.add_on for add_on in policy.add_ons],
        "travelers": policy.travelers,
        "trip": {"trip_cost": policy.trip.trip_cost},
    }
    result = work_out_payout(
        raw_policy,
        request.benefit,
        [PayoutLine.model_validate(line.model_dump()) for line in request.lines],
        request.paid_by_others,
    )
    claims.save_calculation(
        request.claim_id,
        claim.attempt_count,
        request.benefit,
        [dict(step) for step in result["calculation"]],
        result["payout"],
    )
    return PayoutResponse.model_validate(result)

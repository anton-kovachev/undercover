"""Operations that move a claim forward."""

from fastapi import APIRouter

from backend.dependencies import WorkflowDep
from backend.models import (
    Claim,
    DecisionRequest,
    Event,
    EventRequest,
    Payment,
    PaymentRequest,
    SignOffRequest,
)

router = APIRouter(prefix="/api/claims/{claim_id}")


@router.post("/start", operation_id="start_claim")
def start_claim(claim_id: str, workflow: WorkflowDep) -> Claim:
    """Mark a waiting claim as in progress."""
    return workflow.start(claim_id)


@router.post("/decision", operation_id="record_decision")
def record_decision(
    claim_id: str, request: DecisionRequest, workflow: WorkflowDep
) -> Claim:
    """Record approve, decline or refer with the payout, reason and policy section."""
    return workflow.record_decision(claim_id, request)


@router.post("/events", operation_id="record_event")
def record_event(claim_id: str, request: EventRequest, workflow: WorkflowDep) -> Event:
    """Log one step the agent took on a claim."""
    return workflow.record_event(claim_id, request)


@router.post("/sign-off", operation_id="sign_off_claim")
def sign_off_claim(
    claim_id: str, request: SignOffRequest, workflow: WorkflowDep
) -> Claim:
    """Let a handler sign off a payout over the approval limit."""
    return workflow.sign_off(claim_id, request)


@router.post("/payment", operation_id="pay_claim")
def pay_claim(claim_id: str, request: PaymentRequest, workflow: WorkflowDep) -> Payment:
    """Pay a claim the amount given, blocked until any needed sign-off."""
    return workflow.pay(claim_id, request)

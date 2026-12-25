"""Operations that move a claim forward."""

import logging
from typing import cast

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from backend.claim_coordination import ClaimCoordinator
from backend.dependencies import (
    AgentKeyDep,
    CurrentHandlerDep,
    DatabaseDep,
    WorkflowDep,
)
from backend.models import (
    Claim,
    ClaimLeaseRequest,
    ClaimSource,
    ClaimSourceRequest,
    ClaimStarted,
    DecisionRequest,
    Event,
    EventRequest,
    HoldRequest,
    Payment,
    PaymentRequest,
    SignOffRejectionRequest,
    SignOffRequest,
    WorkLeaseRequest,
)
from backend.runner import ResumeRunner
from backend.work_coordination import WorkLease
from backend.workflow import ClaimWorkflow

router = APIRouter(prefix="/api/claims/{claim_id}")
logger = logging.getLogger(__name__)


@router.post("/start", operation_id="start_claim")
def start_claim(
    claim_id: str,
    request: WorkLeaseRequest,
    workflow: WorkflowDep,
    _: AgentKeyDep,
) -> ClaimStarted:
    """Start an eligible claim under a backend-owned global run."""
    parent = WorkLease(request.kind, request.work_id, request.lease_token, 0, None)
    return workflow.start_owned(claim_id, parent=parent)


@router.post("/start-direct", operation_id="start_direct_claim")
def start_direct_claim(
    claim_id: str, workflow: WorkflowDep, _: AgentKeyDep
) -> ClaimStarted:
    """Start a waiting claim as one independently leased worker."""
    return workflow.start_owned(claim_id)


@router.post("/take", operation_id="take_sent_back_claim")
def take_claim(
    claim_id: str, request: ClaimLeaseRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> ClaimStarted:
    """Atomically take a sent-back claim or reclaim an expired lease."""
    return workflow.take_sent_back(claim_id, request.token)


@router.post("/resume-lease", operation_id="take_signed_off_claim")
def take_signed_off_claim(
    claim_id: str, workflow: WorkflowDep, _: AgentKeyDep
) -> ClaimStarted:
    """Take a signed-off claim for its independent graph resume."""
    return workflow.take_signed_off(claim_id)


@router.post("/heartbeat", operation_id="heartbeat_claim")
def heartbeat_claim(
    claim_id: str, request: ClaimLeaseRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> None:
    """Renew the lease held by the current worker."""
    workflow.heartbeat_claim(claim_id, request.token)


@router.post("/work-heartbeat", operation_id="heartbeat_claim_work")
def heartbeat_claim_work(
    claim_id: str, request: ClaimLeaseRequest, db: DatabaseDep, _: AgentKeyDep
) -> None:
    """Renew the backend-issued capability for a claim worker."""
    with db.transaction():
        ClaimCoordinator(db).heartbeat(claim_id, request.token)


@router.post("/work-release", operation_id="release_claim_work")
def release_claim_work(
    claim_id: str, request: ClaimLeaseRequest, db: DatabaseDep, _: AgentKeyDep
) -> None:
    """Release only this claim worker's capability."""
    with db.transaction():
        if not ClaimCoordinator(db).release(claim_id, request.token):
            raise HTTPException(409, "The claim capability is not current")


@router.post("/decision", operation_id="record_decision")
def record_decision(
    claim_id: str, request: DecisionRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> Claim:
    """Record approve, decline or refer with the payout, reason and policy section."""
    return workflow.record_decision(claim_id, request)


@router.post("/gateway-hold", operation_id="hold_payment")
def hold_payment(
    claim_id: str, request: HoldRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> Claim:
    """Hold an approved payment for a handler after the Gateway refused it."""
    return workflow.hold_payment(claim_id, request)


@router.post("/events", operation_id="record_event")
def record_event(
    claim_id: str, request: EventRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> Event:
    """Log one step the agent took on a claim."""
    return workflow.record_event(claim_id, request)


@router.post("/sources", operation_id="record_claim_source")
def record_claim_source(
    claim_id: str, request: ClaimSourceRequest, workflow: WorkflowDep, _: AgentKeyDep
) -> ClaimSource:
    """Log one wording or manual section the claim agent read."""
    return workflow.record_source(claim_id, request)


@router.post("/sign-off", operation_id="sign_off_claim")
def sign_off_claim(  # noqa: PLR0913, PLR0917
    claim_id: str,
    request: SignOffRequest,
    http_request: Request,
    background: BackgroundTasks,
    workflow: WorkflowDep,
    current: CurrentHandlerDep,
) -> Claim:
    """Let a handler sign off a payout over the approval limit."""
    if current is not None:
        request = request.model_copy(update={"handler_id": current.handler.handler_id})
    claim = workflow.sign_off(claim_id, request)
    _dispatch_resume(
        http_request, background, workflow, claim, "approved", request.handler_id, ""
    )
    return claim


@router.post("/reject-sign-off", operation_id="reject_sign_off")
def reject_sign_off(  # noqa: PLR0913, PLR0917
    claim_id: str,
    request: SignOffRejectionRequest,
    http_request: Request,
    background: BackgroundTasks,
    workflow: WorkflowDep,
    current: CurrentHandlerDep,
) -> Claim:
    """Reject a proposed payout and send the handler note back to the agent."""
    if current is not None:
        request = request.model_copy(update={"handler_id": current.handler.handler_id})
    claim = workflow.reject_sign_off(claim_id, request)
    _dispatch_resume(
        http_request,
        background,
        workflow,
        claim,
        "rejected",
        request.handler_id,
        request.note,
    )
    return claim


@router.post("/payment", operation_id="pay_claim")
def pay_claim(
    claim_id: str,
    request: PaymentRequest,
    workflow: WorkflowDep,
    _: AgentKeyDep,
) -> Payment:
    """Pay a claim the amount given, blocked until any needed sign-off."""
    return workflow.pay(claim_id, request)


def _dispatch_resume(  # noqa: PLR0913, PLR0917
    request: Request,
    background: BackgroundTasks,
    workflow: ClaimWorkflow,
    claim: Claim,
    status: str,
    handler_id: str,
    note: str,
) -> None:
    """Dispatch a saved sign-off without delaying the API response."""
    runner = getattr(request.app.state, "resume_runner", None)
    if runner is not None and claim.thread_id:
        background.add_task(
            _resume_or_record_failure,
            runner,
            workflow,
            claim.claim_id,
            claim.thread_id,
            status,
            handler_id,
            note,
        )


def _resume_or_record_failure(  # noqa: PLR0913, PLR0917
    runner: object,
    workflow: ClaimWorkflow,
    claim_id: str,
    thread_id: str,
    status: str,
    handler_id: str,
    note: str,
) -> None:
    """Run the resume dispatch without changing the committed handler decision."""
    try:
        resume = cast("ResumeRunner", runner)
        resume(claim_id, thread_id, status, handler_id, note)
    except Exception as error:  # noqa: BLE001
        logger.warning("Could not resume claim %s after sign-off: %s", claim_id, error)

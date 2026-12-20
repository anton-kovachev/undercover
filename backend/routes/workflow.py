"""Operations that move a claim forward."""

import contextlib
from typing import cast

from fastapi import APIRouter, BackgroundTasks, Request

from backend.dependencies import AgentKeyDep, CurrentHandlerDep, WorkflowDep
from backend.models import (
    Claim,
    ClaimErrorRequest,
    ClaimSource,
    ClaimSourceRequest,
    DecisionRequest,
    Event,
    EventRequest,
    HoldRequest,
    Payment,
    PaymentRequest,
    SignOffRejectionRequest,
    SignOffRequest,
)
from backend.runner import ResumeRunner
from backend.workflow import ClaimWorkflow

router = APIRouter(prefix="/api/claims/{claim_id}")


@router.post("/start", operation_id="start_claim")
def start_claim(claim_id: str, workflow: WorkflowDep, _: AgentKeyDep) -> Claim:
    """Mark a waiting claim as in progress."""
    return workflow.start(claim_id)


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
    if runner is not None and claim.thread_id and claim.status != "decided":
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
    """Run the resume dispatch, recording a retryable error if it fails.

    The sign-off response has already been sent by the time this runs, so a
    dispatch failure must not only raise - it needs to leave a durable,
    retryable trace a handler (or `retry-failed`) can act on.
    """
    try:
        resume = cast("ResumeRunner", runner)
        resume(claim_id, thread_id, status, handler_id, note)
    except Exception as error:  # noqa: BLE001
        with contextlib.suppress(Exception):
            workflow.mark_error(
                claim_id,
                ClaimErrorRequest(
                    reason=f"Resuming the agent service after sign-off failed: {error}"
                ),
            )

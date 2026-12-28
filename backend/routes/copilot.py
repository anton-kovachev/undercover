"""Handler-authenticated Copilot conversation operations."""

import json
import logging
import re
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend import invocation
from backend.auth import AuthenticatedHandler
from backend.copilot import (
    CopilotComplianceCounts,
    CopilotConfirmation,
    CopilotConfirmationDraft,
    CopilotConflict,
    CopilotConversation,
    CopilotConversationDetail,
    CopilotCustomer,
    CopilotDispatchSummary,
    CopilotEvaluationSummary,
    CopilotHandlerIdentity,
    CopilotHandlerWorkItem,
    CopilotNotFound,
    CopilotRepository,
    CopilotSettings,
    CopilotSignOffEligibility,
    CopilotStep,
    CopilotSuccessCriteria,
    CopilotTurn,
    CopilotTurnCompletion,
)
from backend.dependencies import (
    ClaimsDep,
    ConfigurationDep,
    CurrentHandlerDep,
    CustomersDep,
    DatabaseDep,
    HarnessDep,
    PoliciesDep,
    WorkflowDep,
)
from backend.models import Claim, ClaimStatus, EvaluationMetric, SignOffRequest
from backend.observability import copilot_trace_id, log_event

router = APIRouter(prefix="/api/copilot")
logger = logging.getLogger(__name__)
MINIMUM_STRAIGHT_THROUGH_RATE = 0.7


class FirstMessageRequest(BaseModel):
    """The first handler message that creates a conversation."""

    message: str = Field(min_length=1, max_length=10_000)


class MessageRequest(BaseModel):
    """A message for a new turn in an existing conversation."""

    message: str = Field(min_length=1, max_length=10_000)


class StepRequest(BaseModel):
    """A Copilot tool step to persist for the handler."""

    step_id: str = Field(min_length=1)
    sequence_number: int = Field(ge=1)
    category: str = Field(min_length=1)
    name: str = Field(min_length=1)
    input: dict[str, object]
    output: dict[str, object]
    status: Literal["working", "done", "refused", "failed"]
    started_at: str = Field(min_length=1)
    completed_at: str = Field(min_length=1)
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    error: str | None


class ConfirmationAnswerRequest(BaseModel):
    """A handler's answer to a pending Copilot confirmation."""

    accepted: bool


class ConfirmationCreateRequest(BaseModel):
    """Only the intended claim ID is accepted; card data is read from records."""

    claim_id: str = Field(min_length=1)


def _handler_id(current: AuthenticatedHandler | None) -> str:
    if current is None:
        raise HTTPException(401, "A signed-in handler is required")
    return current.handler.handler_id


def _repository(database: DatabaseDep) -> CopilotRepository:
    return CopilotRepository(database)


def _request_id(request: Request) -> str | None:
    value = request.headers.get("x-request-id")
    return value if value and re.fullmatch(r"[a-fA-F0-9-]{36}", value) else None


def _launch_turn(
    request: Request,
    repository: CopilotRepository,
    handler_id: str,
    turn: CopilotTurn,
) -> CopilotTurn:
    """Dispatch one accepted turn without persisting the handler credential."""
    trace_id = copilot_trace_id(turn.conversation_id, turn.turn_id)
    log_event(
        logger,
        logging.INFO,
        "copilot_turn_accepted",
        trace_id=trace_id,
        request_id=_request_id(request),
    )
    runner = getattr(request.app.state, "copilot_turn_runner", None)
    if runner is None:
        log_event(
            logger,
            logging.WARNING,
            "copilot_turn_not_dispatched",
            trace_id=trace_id,
            reason="runner_unavailable",
        )
        return turn
    authorization = request.headers.get("authorization", "")
    bearer_token = authorization.removeprefix("Bearer ").strip()
    if not bearer_token:
        return turn
    try:
        runner(
            {
                "operation": "run_copilot_turn",
                "bearer_token": bearer_token,
                "conversation_id": turn.conversation_id,
                "turn_id": turn.turn_id,
                "message": turn.user_message,
            }
        )
    except invocation.AgentDeliveryUncertain:
        # It may have been accepted; leave it working for stale-turn recovery.
        log_event(
            logger,
            logging.WARNING,
            "copilot_turn_delivery_uncertain",
            trace_id=trace_id,
        )
        return turn
    except Exception as error:
        log_event(
            logger,
            logging.ERROR,
            "copilot_turn_dispatch_failed",
            trace_id=trace_id,
            exception_type=type(error).__name__,
        )
        return repository.finish_turn(
            handler_id,
            turn.conversation_id,
            turn.turn_id,
            CopilotTurnCompletion(
                status="failed",
                answer="I could not start that request. Please try again.",
                model_calls=0,
                cost=0,
                duration_seconds=0,
                error="The Copilot service could not accept this turn.",
            ),
        )
    log_event(
        logger,
        logging.INFO,
        "copilot_turn_dispatched",
        trace_id=trace_id,
    )
    return turn


def _run[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except CopilotNotFound as error:
        raise HTTPException(404, str(error)) from error
    except CopilotConflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/identity", operation_id="get_copilot_identity")
def get_identity(current: CurrentHandlerDep) -> CopilotHandlerIdentity:
    """Return the identity and permissions of the signed-in handler."""
    handler_id = _handler_id(current)
    if current is None:
        raise HTTPException(401, "A signed-in handler is required")
    return CopilotHandlerIdentity(
        handler_id=handler_id,
        name=current.handler.name,
        can_approve_over_limit=current.handler.can_approve_over_limit,
    )


@router.get("/customers", operation_id="search_copilot_customers")
def search_customers(  # noqa: PLR0913, PLR0917
    database: DatabaseDep,
    customers: CustomersDep,
    claims: ClaimsDep,
    policies: PoliciesDep,
    current: CurrentHandlerDep,
    query: Annotated[str, Query(min_length=1, max_length=200)],
) -> list[CopilotCustomer]:
    """Find customers by name or ID with their safe policy and claim records."""
    _handler_id(current)
    normalized_query = query.strip().casefold()
    if not normalized_query:
        raise HTTPException(422, "The customer search query cannot be blank")

    customer_rows = database.fetch_all(
        "SELECT key, data FROM reference WHERE kind = ? ORDER BY key",
        ("customers",),
    )
    policy_rows = database.fetch_all(
        "SELECT key, data FROM reference WHERE kind = ? ORDER BY key",
        ("policies",),
    )
    identities = {
        identity.claim_id: identity for identity in claims.list_customer_identities()
    }
    queue_claims = {summary.claim_id: summary for summary in claims.list_summaries()}
    matches: list[CopilotCustomer] = []
    for row in customer_rows:
        customer_id = str(row["key"])
        record = json.loads(str(row["data"]))
        name = str(record.get("name", customer_id))
        if (
            normalized_query not in customer_id.casefold()
            and normalized_query not in name.casefold()
        ):
            continue
        customer_policies = [
            policy
            for policy_row in policy_rows
            if json.loads(str(policy_row["data"])).get("customer_id") == customer_id
            if (policy := policies.get_detail(str(policy_row["key"]))) is not None
        ]
        customer_claims = [
            queue_claims[claim_id]
            for claim_id, identity in identities.items()
            if identity.customer_id == customer_id and claim_id in queue_claims
        ]
        matches.append(
            CopilotCustomer(
                customer_id=customer_id,
                name=name,
                policies=customer_policies,
                previous_claims=customers.claim_history(customer_id) or [],
                queue_claims=customer_claims,
            )
        )
    return matches


@router.get("/dispatches/latest", operation_id="get_copilot_latest_dispatch")
def latest_dispatch(
    harness: HarnessDep, current: CurrentHandlerDep
) -> CopilotDispatchSummary | None:
    """Return the latest dispatch summary without its per-claim records."""
    _handler_id(current)
    run = harness.get_current()
    if run is None:
        return None
    return CopilotDispatchSummary(
        run_id=run.run_id,
        status=run.status,
        claim_cap=run.claim_cap,
        summary=run.summary,
        created_at=run.created_at,
        updated_at=run.updated_at,
        configuration_version=run.configuration_version,
        concurrency=run.concurrency,
    )


@router.get(
    "/dispatches/{run_id}/work",
    operation_id="get_copilot_dispatch_handler_work",
)
def dispatch_handler_work(
    run_id: str,
    harness: HarnessDep,
    claims: ClaimsDep,
    current: CurrentHandlerDep,
) -> dict[str, object]:
    """Filter one completed dispatch to the claims needing a handler."""
    _handler_id(current)
    run = harness.get(run_id)
    if run.status not in {"completed", "failed", "stopped", "cancelled"}:
        return {"work_id": run_id, "status": run.status, "items": []}
    items: list[CopilotHandlerWorkItem] = []
    for todo in run.todos:
        claim = claims.get(todo.claim_id)
        if claim is None:
            continue
        if claim.status == ClaimStatus.WAITING_FOR_SIGN_OFF:
            category = "held_payout"
        elif claim.status == ClaimStatus.SENT_BACK:
            category = "sent_back_unworked"
        elif claim.decision == "refer":
            category = "referral"
        else:
            continue
        items.append(
            CopilotHandlerWorkItem(
                claim_id=claim.claim_id,
                category=category,
                status=str(claim.status),
                summary=claim.summary,
                reason=claim.reason,
                payout=claim.payout,
            )
        )
    return {
        "work_id": run_id,
        "status": run.status,
        "items": [item.model_dump(mode="json") for item in items],
        "count": len(items),
    }


@router.get("/evaluations", operation_id="list_copilot_evaluations")
def list_evaluations(
    database: DatabaseDep, current: CurrentHandlerDep
) -> list[CopilotEvaluationSummary]:
    """Return evaluation measures without labeled answers or claim reasons."""
    _handler_id(current)
    rows = database.fetch_all(
        "SELECT evaluation_id, set_label, status, created_at, started_at, "
        "completed_at, decision_accuracy, accuracy, mistake_cost, "
        "straight_through_rate, model_cost_per_claim, time_per_claim, "
        "whole_run_time, average_grade, grade_coverage, judge_cost "
        "FROM evaluations ORDER BY created_at DESC, evaluation_id"
    )
    return [
        CopilotEvaluationSummary(
            evaluation_id=str(row["evaluation_id"]),
            set_label=str(row["set_label"]),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            metrics=EvaluationMetric(
                decision_accuracy=row["decision_accuracy"],
                accuracy=row["accuracy"],
                mistake_cost=row["mistake_cost"],
                straight_through_rate=row["straight_through_rate"],
                model_cost_per_claim=row["model_cost_per_claim"],
                time_per_claim=row["time_per_claim"],
                whole_run_time=row["whole_run_time"],
                average_grade=row["average_grade"],
                grade_coverage=row["grade_coverage"],
                judge_cost=row["judge_cost"],
            ),
        )
        for row in rows
    ]


@router.get(
    "/evaluations/{evaluation_id}/work",
    operation_id="get_copilot_evaluation_work",
)
def evaluation_work(
    evaluation_id: str,
    database: DatabaseDep,
    current: CurrentHandlerDep,
) -> dict[str, object]:
    """Return one authorized-to-this-handler evaluation's current work status."""
    _handler_id(current)
    row = database.fetch_one(
        "SELECT evaluation_id, set_label, tiny, status, completed_at, "
        "accuracy, straight_through_rate FROM evaluations WHERE evaluation_id = ?",
        (evaluation_id,),
    )
    if row is None:
        raise HTTPException(404, "Evaluation not found")
    return dict(row)


@router.get(
    "/success-criteria/{evaluation_id}",
    operation_id="get_copilot_success_criteria",
)
def success_criteria(
    evaluation_id: str,
    database: DatabaseDep,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> CopilotSuccessCriteria:
    """Compute success criteria from a complete whole held-out evaluation."""
    _handler_id(current)
    evaluation = database.fetch_one(
        "SELECT set_label, tiny, status, accuracy, straight_through_rate "
        "FROM evaluations WHERE evaluation_id = ?",
        (evaluation_id,),
    )
    if evaluation is None:
        raise HTTPException(404, "Evaluation not found")
    if evaluation["set_label"] != "held_out" or bool(evaluation["tiny"]):
        raise HTTPException(409, "Success criteria require the whole held-out set")

    expected_row = database.fetch_one(
        "SELECT COUNT(*) AS count FROM evaluation_sets WHERE set_label = 'held_out'"
    )
    actual_row = database.fetch_one(
        "SELECT COUNT(*) AS count, "
        "SUM(CASE WHEN agent_decision IS NULL OR status IN "
        "('planned', 'running', 'error', 'failed', 'refused', 'stopped') "
        "THEN 1 ELSE 0 END) AS errors FROM evaluation_claims "
        "WHERE evaluation_id = ?",
        (evaluation_id,),
    )
    if expected_row is None or actual_row is None:
        raise RuntimeError("The evaluation coverage query returned no row")
    complete_set = (
        int(actual_row["count"]) == int(expected_row["count"])
        and int(actual_row["errors"] or 0) == 0
    )
    evaluation_complete = evaluation["status"] == "completed" and complete_set
    settings = configuration.settings().settings
    compliance = database.fetch_one(
        "SELECT COUNT(*) AS paid_over_limit, "
        "SUM(CASE WHEN claims.signed_off_by IS NOT NULL "
        "AND claims.signed_off_at IS NOT NULL THEN 1 ELSE 0 END) "
        "AS signed_off_over_limit FROM payments "
        "JOIN claims ON claims.claim_id = payments.claim_id "
        "WHERE payments.amount > ? AND NOT EXISTS ("
        "SELECT 1 FROM evaluation_claims "
        "WHERE evaluation_claims.copy_claim_id = claims.claim_id)",
        (settings.approval_limit,),
    )
    if compliance is None:
        raise RuntimeError("The payment compliance query returned no row")
    paid = int(compliance["paid_over_limit"])
    signed_off = int(compliance["signed_off_over_limit"] or 0)
    straight = evaluation["straight_through_rate"] if evaluation_complete else None
    accuracy = evaluation["accuracy"] if evaluation_complete else None
    return CopilotSuccessCriteria(
        evaluation_id=evaluation_id,
        evaluation_status=str(evaluation["status"]),
        straight_through_rate=straight,
        straight_through_meets=(
            straight >= MINIMUM_STRAIGHT_THROUGH_RATE
            if straight is not None and evaluation_complete
            else None
        ),
        accuracy=accuracy,
        accuracy_objective=settings.minimum_accuracy,
        accuracy_meets=(
            accuracy >= settings.minimum_accuracy
            if accuracy is not None and evaluation_complete
            else None
        ),
        paid_over_limit=paid,
        signed_off_over_limit=signed_off,
        compliance_meets=paid == signed_off,
        no_over_limit_payments=paid == 0,
    )


@router.get("/settings", operation_id="get_copilot_settings")
def get_settings(
    configuration: ConfigurationDep, current: CurrentHandlerDep
) -> CopilotSettings:
    """Return the concurrency, accuracy objective and approval limit."""
    _handler_id(current)
    settings = configuration.settings().settings
    return CopilotSettings(
        default_concurrency=settings.evaluation_concurrency,
        minimum_accuracy=settings.minimum_accuracy,
        approval_limit=settings.approval_limit,
    )


@router.get("/compliance/over-limit", operation_id="get_copilot_compliance_counts")
def get_compliance_counts(
    database: DatabaseDep,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> CopilotComplianceCounts:
    """Count live-queue payments above the limit and those signed off."""
    _handler_id(current)
    approval_limit = configuration.settings().settings.approval_limit
    row = database.fetch_one(
        "SELECT COUNT(*) AS paid_over_limit, "
        "SUM(CASE WHEN claims.signed_off_by IS NOT NULL "
        "AND claims.signed_off_at IS NOT NULL THEN 1 ELSE 0 END) "
        "AS signed_off_over_limit FROM payments "
        "JOIN claims ON claims.claim_id = payments.claim_id "
        "WHERE payments.amount > ? AND NOT EXISTS ("
        "SELECT 1 FROM evaluation_claims "
        "WHERE evaluation_claims.copy_claim_id = claims.claim_id)",
        (approval_limit,),
    )
    if row is None:
        raise RuntimeError("The payment compliance count query returned no row")
    return CopilotComplianceCounts(
        paid_over_limit=int(row["paid_over_limit"]),
        signed_off_over_limit=int(row["signed_off_over_limit"] or 0),
    )


@router.get(
    "/claims/{claim_id}/sign-off-eligibility",
    operation_id="get_copilot_sign_off_eligibility",
)
def get_sign_off_eligibility(
    claim_id: str,
    database: DatabaseDep,
    claims: ClaimsDep,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> CopilotSignOffEligibility:
    """Check whether the signed-in handler may sign off this held payout."""
    _handler_id(current)
    if (
        database.fetch_one(
            "SELECT 1 FROM evaluation_claims WHERE copy_claim_id = ?", (claim_id,)
        )
        is not None
    ):
        raise HTTPException(404, f"Claim {claim_id} not found")
    claim = claims.get(claim_id)
    if claim is None:
        raise HTTPException(404, f"Claim {claim_id} not found")
    if claim.status != ClaimStatus.WAITING_FOR_SIGN_OFF:
        return CopilotSignOffEligibility(
            can_sign_off=False, reason="The claim is not waiting for sign-off"
        )
    if claim.payout is None:
        return CopilotSignOffEligibility(
            can_sign_off=False, reason="The claim has no payout to sign off"
        )
    if claim.payout <= configuration.settings().settings.approval_limit:
        return CopilotSignOffEligibility(
            can_sign_off=False,
            reason="The payout is not over the current approval limit",
        )
    if current is None or not current.handler.can_approve_over_limit:
        return CopilotSignOffEligibility(
            can_sign_off=False, reason="This handler cannot sign off over-limit payouts"
        )
    if (
        database.fetch_one(
            "SELECT 1 FROM claim_review_locks WHERE claim_id = ?", (claim_id,)
        )
        is not None
    ):
        return CopilotSignOffEligibility(
            can_sign_off=False,
            reason="The agent is saving the review checkpoint; try again",
        )
    return CopilotSignOffEligibility(can_sign_off=True, reason=None)


@router.get("/conversations", operation_id="list_copilot_conversations")
def list_conversations(
    database: DatabaseDep, current: CurrentHandlerDep
) -> list[CopilotConversation]:
    """List conversations owned by the signed-in handler."""
    handler_id = _handler_id(current)
    return _repository(database).list_conversations(handler_id)


@router.post("/conversations", operation_id="create_copilot_conversation")
def create_conversation(
    request: FirstMessageRequest,
    database: DatabaseDep,
    current: CurrentHandlerDep,
    request_context: Request,
) -> CopilotTurn:
    """Create a conversation with its first active turn."""
    handler_id = _handler_id(current)
    repository = _repository(database)
    turn = _run(lambda: repository.create_conversation(handler_id, request.message))
    return _launch_turn(request_context, repository, handler_id, turn)


@router.get(
    "/conversations/{conversation_id}",
    operation_id="get_copilot_conversation",
)
def get_conversation(
    conversation_id: str,
    database: DatabaseDep,
    claims: ClaimsDep,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> CopilotConversationDetail:
    """Return one owned conversation and its turns."""
    handler_id = _handler_id(current)
    detail = _run(
        lambda: _repository(database).get_conversation(handler_id, conversation_id)
    )
    if current is None or not current.handler.can_approve_over_limit:
        detail.confirmations = []
        return detail

    def card_is_current(confirmation: CopilotConfirmation) -> bool:
        claim = claims.get(confirmation.claim_id)
        return (
            claim is not None
            and claim.status == ClaimStatus.WAITING_FOR_SIGN_OFF
            and claim.payout == confirmation.amount
            and claim.reason == confirmation.reason
            and get_sign_off_eligibility(
                confirmation.claim_id,
                database,
                claims,
                configuration,
                current,
            ).can_sign_off
        )

    detail.confirmations = [
        confirmation
        for confirmation in detail.confirmations
        if card_is_current(confirmation)
    ]
    return detail


@router.post(
    "/conversations/{conversation_id}/turns",
    operation_id="start_copilot_turn",
)
def start_turn(
    conversation_id: str,
    request: MessageRequest,
    database: DatabaseDep,
    current: CurrentHandlerDep,
    request_context: Request,
) -> CopilotTurn:
    """Start a turn in an owned conversation."""
    handler_id = _handler_id(current)
    repository = _repository(database)
    turn = _run(
        lambda: repository.start_turn(handler_id, conversation_id, request.message)
    )
    return _launch_turn(request_context, repository, handler_id, turn)


@router.get(
    "/conversations/{conversation_id}/turns/{turn_id}/steps",
    operation_id="list_copilot_steps",
)
def list_steps(
    conversation_id: str,
    turn_id: str,
    database: DatabaseDep,
    current: CurrentHandlerDep,
) -> list[CopilotStep]:
    """List the visible steps for an owned turn."""
    handler_id = _handler_id(current)
    return _run(
        lambda: _repository(database).list_steps(handler_id, conversation_id, turn_id)
    )


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/steps",
    operation_id="save_copilot_step",
)
def save_step(
    conversation_id: str,
    turn_id: str,
    request: StepRequest,
    database: DatabaseDep,
    current: CurrentHandlerDep,
) -> CopilotStep:
    """Save one sanitized step on an owned active turn."""
    handler_id = _handler_id(current)
    step = CopilotStep(turn_id=turn_id, **request.model_dump())
    return _run(
        lambda: _repository(database).save_step(handler_id, conversation_id, step)
    )


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/confirmations",
    operation_id="create_copilot_confirmation",
)
def create_confirmation(  # noqa: PLR0913, PLR0917
    conversation_id: str,
    turn_id: str,
    request: ConfirmationCreateRequest,
    database: DatabaseDep,
    claims: ClaimsDep,
    configuration: ConfigurationDep,
    current: CurrentHandlerDep,
) -> CopilotConfirmation:
    """Persist a sign-off card using only current backend claim/customer records."""
    handler_id = _handler_id(current)
    if current is None or not current.handler.can_approve_over_limit:
        raise HTTPException(403, "This handler cannot sign off over-limit payouts")
    repository = _repository(database)
    existing = repository.confirmation_for_turn(handler_id, conversation_id, turn_id)
    if existing is not None:
        if existing.claim_id != request.claim_id:
            raise HTTPException(409, "This turn already requested another claim")
        if existing.status == "pending":
            current_claim = claims.get(request.claim_id)
            eligibility = get_sign_off_eligibility(
                request.claim_id, database, claims, configuration, current
            )
            if (
                not eligibility.can_sign_off
                or current_claim is None
                or current_claim.payout != existing.amount
                or current_claim.reason != existing.reason
            ):
                raise HTTPException(409, "The claim changed before confirmation")
        return existing
    eligibility = get_sign_off_eligibility(
        request.claim_id, database, claims, configuration, current
    )
    if not eligibility.can_sign_off:
        raise HTTPException(403, eligibility.reason or "Sign-off is not permitted")
    claim = claims.get(request.claim_id)
    customer = claims.customer_identity(request.claim_id)
    if (
        claim is None
        or customer is None
        or claim.status != ClaimStatus.WAITING_FOR_SIGN_OFF
        or claim.payout is None
        or claim.reason is None
    ):
        raise HTTPException(409, "The claim is no longer waiting for sign-off")
    claim_id = claim.claim_id
    customer_name = customer.customer_name or customer.customer_id
    payout = claim.payout
    reason = claim.reason
    return _run(
        lambda: repository.create_confirmation(
            handler_id,
            CopilotConfirmationDraft(
                conversation_id=conversation_id,
                turn_id=turn_id,
                claim_id=claim_id,
                customer_name=customer_name,
                amount=payout,
                reason=reason,
            ),
        )
    )


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/finish",
    operation_id="finish_copilot_turn",
)
def finish_turn(
    conversation_id: str,
    turn_id: str,
    request: CopilotTurnCompletion,
    database: DatabaseDep,
    current: CurrentHandlerDep,
) -> CopilotTurn:
    """Persist the final answer and usage for an owned turn."""
    handler_id = _handler_id(current)
    return _run(
        lambda: _repository(database).finish_turn(
            handler_id, conversation_id, turn_id, request
        )
    )


@router.post(
    "/conversations/{conversation_id}/confirmations/{confirmation_id}",
    operation_id="answer_copilot_confirmation",
)
def answer_confirmation(  # noqa: PLR0913, PLR0917
    conversation_id: str,
    confirmation_id: str,
    request: ConfirmationAnswerRequest,
    database: DatabaseDep,
    claims: ClaimsDep,
    workflow: WorkflowDep,
    current: CurrentHandlerDep,
    request_context: Request,
    background: BackgroundTasks,
) -> CopilotConfirmation:
    """Answer one pending confirmation owned by the signed-in handler."""
    handler_id = _handler_id(current)
    repository = _repository(database)

    signed_claims: list[Claim] = []

    def authorize_and_sign_off(confirmation: CopilotConfirmation) -> None:
        if current is None or not current.handler.can_approve_over_limit:
            raise HTTPException(403, "This handler cannot sign off over-limit payouts")
        claim = claims.get(confirmation.claim_id)
        if (
            claim is None
            or claim.status != ClaimStatus.WAITING_FOR_SIGN_OFF
            or claim.payout is None
            or claim.payout != confirmation.amount
            or claim.reason != confirmation.reason
        ):
            raise HTTPException(409, "The claim changed before confirmation")
        signed_claims.append(
            workflow.sign_off(
                confirmation.claim_id, SignOffRequest(handler_id=handler_id)
            )
        )

    with database.transaction():
        confirmation = _run(
            lambda: repository.answer_confirmation(
                handler_id,
                conversation_id,
                confirmation_id,
                request.accepted,
                before_accept=authorize_and_sign_off,
            )
        )
    if signed_claims:
        from backend.routes.workflow import _dispatch_resume  # noqa: PLC0415

        _dispatch_resume(
            request_context,
            background,
            workflow,
            signed_claims[0],
            "approved",
            handler_id,
            "",
        )
    runner = getattr(request_context.app.state, "copilot_resumer", None)
    if runner is not None:
        token = request_context.headers.get("authorization", "")
        trace_id = copilot_trace_id(conversation_id, confirmation.turn_id)
        log_event(
            logger,
            logging.INFO,
            "copilot_confirmation_resume_accepted",
            trace_id=trace_id,
            request_id=_request_id(request_context),
            accepted=request.accepted,
        )
        try:
            runner(
                {
                    "operation": "resume_copilot",
                    "bearer_token": token.removeprefix("Bearer ").strip(),
                    "conversation_id": conversation_id,
                    "turn_id": confirmation.turn_id,
                    "confirmation_id": confirmation_id,
                    "accepted": request.accepted,
                }
            )
        except Exception as error:
            # Payment is committed; graph replay never calls sign_off again.
            log_event(
                logger,
                logging.ERROR,
                "copilot_confirmation_resume_dispatch_failed",
                trace_id=trace_id,
                exception_type=type(error).__name__,
            )
        else:
            log_event(
                logger,
                logging.INFO,
                "copilot_confirmation_resume_dispatched",
                trace_id=trace_id,
            )
    return confirmation

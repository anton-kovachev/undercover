"""The data shapes the API accepts and returns."""

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

MAX_AMOUNT = 1_000_000.0


def _whole_cents(amount: float) -> float:
    if round(amount, 2) != amount:
        raise ValueError("amounts have at most two decimal places")
    return amount


Money = Annotated[
    float,
    Field(ge=0, le=MAX_AMOUNT, allow_inf_nan=False, strict=True),
    AfterValidator(_whole_cents),
]


class PayoutStepResponse(BaseModel):
    """One line in a payout calculation response."""

    step: str
    amount: float


class ClaimStatus(StrEnum):
    """Where a claim stands."""

    WAITING = "waiting"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_SIGN_OFF = "waiting_for_sign_off"
    SENT_BACK = "sent_back"
    DECIDED = "decided"
    ERROR = "error"


class DecisionType(StrEnum):
    """What the agent decides about a claim."""

    APPROVE = "approve"
    DECLINE = "decline"
    REFER = "refer"


class RunStatus(StrEnum):
    """Where a harness run stands."""

    PLANNED = "planned"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    STOPPED = "stopped"


class UsageRequest(BaseModel):
    """One model response's usage metadata."""

    usage_id: str = Field(min_length=1)
    claim_id: str | None
    run_id: str | None
    evaluation_id: str | None
    model: str = Field(min_length=1)
    reasoning_effort: str = Field(min_length=1)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost: float = Field(ge=0, allow_inf_nan=False)
    started_at: str = Field(min_length=1)
    completed_at: str = Field(min_length=1)
    attempt: int = Field(ge=1)


class TimingRequest(BaseModel):
    """One active claim-processing segment."""

    timing_id: str = Field(min_length=1)
    claim_id: str = Field(min_length=1)
    run_id: str | None
    evaluation_id: str | None
    attempt: int = Field(ge=1)
    status: str = Field(min_length=1)
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    started_at: str = Field(min_length=1)
    completed_at: str = Field(min_length=1)


class TodoStatus(StrEnum):
    """Where a claim sits in a harness run."""

    TO_DO = "to_do"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    LEFT_FOR_HANDLER = "left_for_handler"
    CANCELLED = "cancelled"


class ClaimItem(BaseModel):
    """One thing the customer is claiming for."""

    description: str
    category: str
    amount: float


class ClaimDocument(BaseModel):
    """A supporting document, as text."""

    name: str
    type: str
    content: str


class Event(BaseModel):
    """One step the agent took on a claim."""

    event_id: int
    claim_id: str
    kind: str
    message: str
    created_at: str


class ClaimSource(BaseModel):
    """One policy wording or claims-manual section a claim's agent read."""

    source_id: int
    claim_id: str
    source: str
    section_id: str
    title: str
    created_at: str
    tool: str = ""
    file: str = ""
    system: str = ""
    owner: str = ""
    reviewed: str = ""


class ClaimCustomerIdentity(BaseModel):
    """The customer identity shown to a claims handler."""

    claim_id: str
    customer_id: str
    customer_name: str | None


class ClaimSummary(BaseModel):
    """A claim as a row of the queue."""

    claim_id: str
    claim_type: str
    summary: str
    submitted_on: str
    amount_claimed: float
    status: ClaimStatus
    decision: DecisionType | None
    payout: float | None
    error_reason: str | None
    attempt_count: int = 0
    thread_id: str | None = None


class ClaimDecisionReview(BaseModel):
    """A decision returned by a handler for another review."""

    review_id: str
    decision: DecisionType
    payout: float | None
    reason: str | None
    policy_section: str | None
    decided_by: str | None
    decided_at: str | None
    handler_id: str
    handler_name: str
    note: str
    created_at: str


class Claim(ClaimSummary):
    """A claim in full."""

    policy_id: str
    customer_id: str
    incident_date: str
    incident_location: str
    story: str
    items: list[ClaimItem]
    documents: list[ClaimDocument]
    reason: str | None
    policy_section: str | None
    decided_at: str | None
    signed_off_by: str | None
    signed_off_at: str | None
    paid_amount: float | None
    paid_at: str | None
    error_reason: str | None
    events: list[Event]
    sources: list[ClaimSource] = []
    sign_off_status: str | None = None
    sign_off_note: str | None = None
    sign_off_requested_at: str | None = None
    dispatch_status: str | None = None
    recovery_status: str | None = None
    last_checkpoint_at: str | None = None
    evaluation_copy: bool = False
    calculation: list[PayoutStepResponse] | None = None
    decided_by: str | None = None
    manual_version: str | None = None
    hold_source: str | None = None
    hold_reason: str | None = None
    decision_history: list[ClaimDecisionReview] = []


class ClaimStarted(Claim):
    """A claim and its newly issued worker-only capability."""

    claim_lease_token: str = Field(min_length=1)


class ClaimReset(Claim):
    """A reset claim whose memory cleanup remains pending."""

    memory_cleanup: str = "pending"


class MemoryCleanupStatus(BaseModel):
    """A claim reset's pending physical memory cleanup."""

    cleanup_id: str
    status: str
    created_at: str
    attempts: int = 0
    last_error: str | None = None


class Plan(BaseModel):
    """The limits of one plan."""

    model_config = ConfigDict(extra="ignore")

    plan: str
    name: str
    trip_cancellation_max: float
    trip_delay_waiting_hours: int
    trip_delay_max: float
    baggage_delay_waiting_hours: int
    baggage_delay_max: float
    baggage_max: float
    per_item_limit: float
    passport_max: float
    emergency_medical_max: float
    deductible: float


class AddOn(BaseModel):
    """An add-on a customer can buy with a policy."""

    model_config = ConfigDict(extra="ignore")

    add_on: str
    name: str
    effect: str
    electronics_per_item_limit: float | None = None


class Trip(BaseModel):
    """The trip a policy covers."""

    destination: str
    departs_on: str
    returns_on: str
    trip_cost: float


class PolicyDetail(BaseModel):
    """A policy with its plan and add-ons."""

    model_config = ConfigDict(extra="ignore")

    policy_id: str
    customer_id: str
    plan: Plan
    add_ons: list[AddOn]
    purchased_on: str
    trip: Trip
    travelers: list[str]
    status: str


class ClaimHistoryEntry(BaseModel):
    """An earlier claim of a customer."""

    model_config = ConfigDict(extra="ignore")

    claim_id: str
    filed_on: str
    incident_date: str
    claim_type: str
    summary: str
    outcome: str
    amount_paid: float


class Handler(BaseModel):
    """A claims handler."""

    model_config = ConfigDict(extra="ignore")

    handler_id: str
    name: str
    role: str
    can_approve_over_limit: bool
    email: str = ""


class ConfigurationVersion(BaseModel):
    """One immutable claim-agent configuration."""

    version: int = Field(ge=1)
    instructions: str = Field(min_length=1)
    model: str = Field(min_length=1)
    reasoning_effort: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)
    proposed_by: str | None
    approved_by: str | None
    created_at: str
    approved_at: str | None
    is_current: bool
    diff: str | None = None
    scores: dict[str, dict[str, float]] = Field(default_factory=dict)


class ClaimRunConfiguration(BaseModel):
    """What the claim agent needs to run: no scores and no history."""

    version: int = Field(ge=1)
    instructions: str = Field(min_length=1)
    model: str = Field(min_length=1)
    reasoning_effort: str = Field(min_length=1)


class RecipeVersion(BaseModel):
    """One immutable improver recipe."""

    version: int = Field(ge=1)
    recipe: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)
    proposed_by: str | None
    approved_by: str | None
    created_at: str
    approved_at: str | None
    is_current: bool
    diff: str | None = None


class ModelOption(BaseModel):
    """One model the platform permits."""

    model: str = Field(min_length=1)
    reasoning_efforts: list[str] = Field(min_length=1)
    input_price: float = Field(ge=0)
    output_price: float = Field(ge=0)


class PlatformSettings(BaseModel):
    """Settings governing claims and improvement rounds."""

    approval_limit: float = Field(ge=0)
    minimum_accuracy: float = Field(ge=0, le=1)
    minimum_grade: float = Field(ge=0, le=3)
    accuracy_noise: float = Field(ge=0, le=1)
    grade_noise: float = Field(ge=0, le=3)
    cost_noise: float = Field(ge=0)
    time_noise: float = Field(ge=0)
    accuracy_tolerance: float = Field(ge=0, le=1)
    grade_tolerance: float = Field(ge=0, le=3)
    cost_tolerance: float = Field(ge=0)
    time_tolerance: float = Field(ge=0)
    round_budget: float = Field(gt=0)
    evaluation_concurrency: int = Field(ge=1, le=25)


class SettingsAuditEntry(BaseModel):
    """One change to a platform setting."""

    audit_id: int
    setting_key: str
    old_value: str | None
    new_value: str
    handler_id: str | None
    changed_at: str


class SettingsResponse(BaseModel):
    """Settings, allowed models and change history."""

    settings: PlatformSettings
    models: list[ModelOption]
    audit: list[SettingsAuditEntry]


class ImprovementRound(BaseModel):
    """A durable improver round and its current lifecycle state."""

    round_id: str
    status: Literal[
        "running",
        "waiting_for_change_approval",
        "evaluating",
        "waiting_for_recipe_approval",
        "finished",
        "stopped",
        "error",
    ]
    recipe_version: int
    recipe_snapshot: str | None = None
    settings_snapshot: PlatformSettings
    current_version: int
    tried_version: int | None = None
    reason: str | None = None
    before_scores: dict[str, float] = Field(default_factory=dict)
    after_scores: dict[str, float] = Field(default_factory=dict)
    verdict: str | None = None
    verdict_reason: str | None = None
    cost: float = 0
    progress: str | None = None
    error_reason: str | None = None
    started_by: str | None = None
    thread_id: str | None = None
    created_at: str
    updated_at: str


class ImprovementProposal(BaseModel):
    """A version or recipe proposal awaiting handler approval."""

    proposal_id: str
    round_id: str
    kind: Literal["configuration", "recipe"]
    status: Literal["pending", "approved", "rejected"]
    change_summary: str
    instructions: str | None = None
    recipe: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    diff: str | None = None
    proposer_reason: str
    handler_id: str | None = None
    handler_reason: str | None = None
    created_at: str
    decided_at: str | None = None


class ImprovementStartRequest(BaseModel):
    """Inputs for starting an improvement round."""

    reason: str = Field(min_length=1)


class ImprovementRecipeProposalRequest(BaseModel):
    """A recipe proposal produced by the improver."""

    recipe: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class ImprovementEvaluationRequest(BaseModel):
    """An evaluation the improver wants run for its round."""

    set_label: Literal["evaluation", "held_out"]
    tiny: bool
    concurrency: int = Field(ge=1, le=25)
    configuration_version: int = Field(ge=1)
    lease_token: str = Field(min_length=1)


class ImprovementRecordedDecisionRequest(BaseModel):
    """A handler decision relayed by the agent service."""

    handler_id: str = Field(min_length=1)
    approved: bool
    reason: str


class EvaluationStopRequest(BaseModel):
    """Why an evaluation was stopped early."""

    reason: str = Field(min_length=1)


class AgentEvaluationStopRequest(EvaluationStopRequest):
    """An evaluation stop reported by its owning agent."""

    kind: Literal["evaluation", "round"]
    work_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class ImprovementProgressRequest(BaseModel):
    """What the improver is doing right now."""

    progress: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class ImprovementFailureRequest(BaseModel):
    """An unexpected failure reported by the improver service."""

    reason: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class ImprovementCostRequest(BaseModel):
    """The improver's own model cost for a stretch of work."""

    cost: float = Field(ge=0)
    lease_token: str = Field(min_length=1)


class ImprovementDecisionRequest(BaseModel):
    """A handler decision on an improver proposal."""

    approved: bool
    reason: str = Field(min_length=1)


class ImprovementConfigurationProposalRequest(BaseModel):
    """A configuration proposal produced by the improver."""

    instructions: str = Field(min_length=1)
    model: str = Field(min_length=1)
    reasoning_effort: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class SettingsUpdateRequest(PlatformSettings):
    """Replacement values for all editable platform settings."""


class ConfigurationVersionRequest(BaseModel):
    """A handler-authored configuration version, approved on creation."""

    instructions: str = Field(min_length=1)
    model: str = Field(min_length=1)
    reasoning_effort: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)


class RecipeVersionRequest(BaseModel):
    """A handler-authored recipe version, approved on creation."""

    recipe: str = Field(min_length=1)
    change_summary: str = Field(min_length=1)


class Company(BaseModel):
    """The company settings the backend uses."""

    model_config = ConfigDict(extra="ignore")

    payout_approval_limit: float


class ApprovalLimit(BaseModel):
    """The payout above which a handler must sign off."""

    limit: float


class PayoutRequest(BaseModel):
    """Inputs for the policy payout calculation."""

    claim_id: str = Field(min_length=1)
    policy_id: str = Field(min_length=1)
    benefit: Literal[
        "trip_cancellation",
        "trip_interruption",
        "trip_delay",
        "baggage_delay",
        "baggage",
        "passport",
        "emergency_medical",
    ]
    lines: list["PayoutLineRequest"]
    paid_by_others: float = Field(ge=0, allow_inf_nan=False)
    claim_lease_token: str = Field(min_length=1)


class PayoutLineRequest(BaseModel):
    """One item or expense supplied to the payout operation."""

    description: str = Field(min_length=1)
    amount: float = Field(ge=0, allow_inf_nan=False)
    quantity: int = Field(default=1, ge=1)
    kind: Literal[
        "item",
        "electronics",
        "cash",
        "expense",
        "hotel",
        "meals_without_receipts",
    ]
    nights: int = Field(default=0, ge=0)
    hours: float = Field(default=0, ge=0, allow_inf_nan=False)


class PayoutResponse(BaseModel):
    """The payout and the calculation behind it."""

    calculation: list[PayoutStepResponse]
    payout: float
    needs_sign_off: bool


class RunStarted(BaseModel):
    """A started agent run."""

    claim_id: str
    thread_id: str


class ClaimErrorRequest(BaseModel):
    """A model or inference-provider failure for a claim."""

    reason: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


class ResetClaimsRequest(BaseModel):
    """Claims to reset, or an empty list for every resettable claim."""

    claim_ids: list[str]


class ResetClaimsResponse(BaseModel):
    """Claims returned to their initial waiting state."""

    reset_claim_ids: list[str]
    memory_cleanup: str = "pending"


class RecoveryRequest(BaseModel):
    """A durable graph checkpoint state for a claim."""

    status: str = Field(min_length=1)
    checkpoint_at: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


class TextDocument(BaseModel):
    """A document returned as text."""

    text: str


class DecisionRequest(BaseModel):
    """The agent's decision on a claim."""

    decision: DecisionType
    payout: Money
    reason: str
    policy_section: str
    decided_by: str
    claim_lease_token: str = Field(min_length=1)


class EventRequest(BaseModel):
    """A step to log on a claim."""

    kind: str = Field(min_length=1)
    message: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


class ClaimSourceRequest(BaseModel):
    """A policy wording or claims-manual section read for a claim."""

    source: str = Field(min_length=1)
    section_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    tool: str
    file: str
    system: str
    owner: str
    reviewed: str
    claim_lease_token: str = Field(min_length=1)


class HoldRequest(BaseModel):
    """Why the Gateway refused a payment the claim's own rules allow."""

    reason: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


class SignOffRequest(BaseModel):
    """A handler signing off a payout."""

    handler_id: str


class SignOffRejectionRequest(BaseModel):
    """A handler's reason for rejecting a proposed payout."""

    handler_id: str
    note: str = Field(min_length=1, max_length=1000)

    @field_validator("note")
    @classmethod
    def note_has_content(cls, value: str) -> str:
        """Require a note containing non-whitespace characters."""
        if not value.strip():
            raise ValueError("A note is required")
        return value


class ClaimLeaseRequest(BaseModel):
    """Opaque owner token for taking or renewing a sent-back claim."""

    token: str = Field(min_length=1, max_length=128)


class PaymentRequest(BaseModel):
    """A payment of a claim."""

    amount: Money
    claim_lease_token: str = Field(min_length=1)


class Payment(BaseModel):
    """A recorded payment."""

    claim_id: str
    amount: float
    paid_at: str


class QueueRunRequest(BaseModel):
    """The maximum number of claims a queue run may work."""

    claim_cap: int = Field(ge=1)


class RunResumeRequest(BaseModel):
    """The concurrency used to resume a paused queue run."""

    concurrency: int = Field(ge=1, le=25)


class DispatchRequest(BaseModel):
    """Concurrency requested for one model-free dispatch."""

    concurrency: int = Field(ge=1, le=25)


class DispatchResponse(BaseModel):
    """The agent service's dispatch acknowledgement."""

    status: str
    run_id: str | None = None


class BulkRetryResponse(BaseModel):
    """The result of retrying failed claims through a bounded dispatch."""

    status: str
    retried_count: int = Field(ge=0)
    run_id: str | None = None


class EvaluationRequest(BaseModel):
    """Inputs for one isolated evaluation of a labelled set."""

    set_label: Literal["evaluation", "held_out"]
    tiny: bool
    concurrency: int = Field(ge=1, le=25)

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_labels(cls, data: Any) -> Any:  # noqa: ANN401
        """Map the earlier whole and tiny labels onto the two labelled sets."""
        if isinstance(data, dict) and data.get("set_label") == "whole":
            return {**data, "set_label": "evaluation", "tiny": False}
        if isinstance(data, dict) and data.get("set_label") == "tiny":
            return {**data, "set_label": "held_out", "tiny": True}
        return data


class EvaluationResultRequest(BaseModel):
    """The isolated agent result for one evaluation copy."""

    decision: DecisionType | None
    payout: Money | None
    reason: str | None
    status: str = Field(min_length=1)
    cost: float = Field(ge=0, allow_inf_nan=False)
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    kind: Literal["evaluation", "round"]
    work_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class EvaluationStatus(StrEnum):
    """Where an evaluation stands."""

    PLANNED = "planned"
    RUNNING = "running"
    COMPLETED = "completed"
    STOPPED = "stopped"


class EvaluationMetric(BaseModel):
    """A persisted evaluation measure."""

    decision_accuracy: float | None
    accuracy: float | None
    mistake_cost: float | None
    straight_through_rate: float | None
    model_cost_per_claim: float | None
    time_per_claim: float | None
    whole_run_time: float | None
    average_grade: float | None = None
    grade_coverage: float = 0
    judge_cost: float = 0


class EvaluationClaim(BaseModel):
    """One isolated evaluation result."""

    evaluation_id: str
    copy_claim_id: str
    source_claim_id: str
    handler_decision: DecisionType
    handler_payout: float
    agent_decision: DecisionType | None
    agent_payout: float | None
    agent_reason: str | None
    status: str
    cost: float
    duration_seconds: float
    miss_classification: str | None
    agent_section: str | None = None
    grade: float | None = None
    grade_letter: str | None = None
    same_grounds: float | None = None
    same_section: float | None = None
    judge_cost: float = 0


class Evaluation(BaseModel):
    """An evaluation run and its scoreboard measures."""

    evaluation_id: str
    set_label: str
    concurrency: int
    model: str
    reasoning_effort: str
    status: EvaluationStatus
    created_at: str
    started_at: str | None
    completed_at: str | None
    summary: str | None
    metrics: EvaluationMetric
    claims: list[EvaluationClaim]
    configuration_version: int = 1
    tiny: bool = False
    round_id: str | None = None


class HarnessTodo(BaseModel):
    """One claim planned in a harness run."""

    claim_id: str
    status: TodoStatus
    outcome: str | None
    created_at: str
    updated_at: str


class HarnessActivity(BaseModel):
    """One observable coordinator or claim-worker step."""

    activity_id: int
    run_id: str
    claim_id: str | None
    source: str
    kind: str
    message: str
    created_at: str


class HarnessActivityRequest(BaseModel):
    """A trace entry emitted by a coordinator or claim worker."""

    claim_id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    message: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class HarnessRun(BaseModel):
    """A persisted queue run and the claims it plans to work."""

    run_id: str
    status: RunStatus
    claim_cap: int
    summary: str | None
    created_at: str
    updated_at: str
    todos: list[HarnessTodo]
    configuration_version: int = 1
    concurrency: int = 1


class WorkLeaseRequest(BaseModel):
    """The owner identity for one global work lease."""

    kind: Literal["dispatch", "evaluation", "round"]
    work_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class WorkFailureRequest(WorkLeaseRequest):
    """The owner identity and reason for failed global work."""

    reason: str = Field(min_length=1)


class ClaimRetryRequest(BaseModel):
    """A retryable claim-worker failure."""

    reason: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class ClaimEscalationRequest(BaseModel):
    """Why automatic claim handling stopped."""

    reason: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)


class BreakerState(BaseModel):
    """A persisted circuit breaker for one failing dependency."""

    category: Literal["backend", "model"]
    state: Literal["closed", "open", "half_open"]
    consecutive_failures: int
    opened_at: str | None
    reason: str | None
    retry_after: str | None


class BreakerFailureRequest(BaseModel):
    """A retryable dependency failure."""

    reason: str = Field(min_length=1)


class BreakerAdmission(BaseModel):
    """Whether new work may start against a dependency."""

    allowed: bool
    probe: bool
    breaker: BreakerState


class RunCompletionRequest(BaseModel):
    """The handler-facing summary of a completed queue run."""

    summary: str = Field(min_length=1)


class OwnedRunCompletionRequest(RunCompletionRequest):
    """The final run summary and the worker's ownership token."""

    lease_token: str = Field(min_length=1)


class AvailableClaim(BaseModel):
    """A waiting claim that the harness may schedule."""

    claim_id: str
    next_attempt_at: str | None
    status: ClaimStatus = ClaimStatus.WAITING
    submitted_on: str = ""
    thread_id: str | None = None

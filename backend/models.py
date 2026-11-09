"""The data shapes the API accepts and returns."""

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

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


class ClaimStatus(StrEnum):
    """Where a claim stands."""

    WAITING = "waiting"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_SIGN_OFF = "waiting_for_sign_off"
    DECIDED = "decided"


class DecisionType(StrEnum):
    """What the agent decides about a claim."""

    APPROVE = "approve"
    DECLINE = "decline"
    REFER = "refer"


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
    events: list[Event]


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


class Company(BaseModel):
    """The company settings the backend uses."""

    model_config = ConfigDict(extra="ignore")

    payout_approval_limit: float


class ApprovalLimit(BaseModel):
    """The payout above which a handler must sign off."""

    limit: float


class RunStarted(BaseModel):
    """A started agent run."""

    claim_id: str
    thread_id: str


class TextDocument(BaseModel):
    """A document returned as text."""

    text: str


class DecisionRequest(BaseModel):
    """The agent's decision on a claim."""

    decision: DecisionType
    payout: Money
    reason: str = Field(min_length=1)
    policy_section: str = Field(min_length=1)


class EventRequest(BaseModel):
    """A step to log on a claim."""

    kind: str = Field(min_length=1)
    message: str = Field(min_length=1)


class SignOffRequest(BaseModel):
    """A handler signing off a payout."""

    handler_id: str


class PaymentRequest(BaseModel):
    """A payment of a claim."""

    amount: Money


class Payment(BaseModel):
    """A recorded payment."""

    claim_id: str
    amount: float
    paid_at: str

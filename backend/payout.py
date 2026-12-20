"""UnderCover payout rules for approved claims."""

from math import ceil, inf
from typing import Any, Literal, TypedDict, cast

from pydantic import BaseModel, Field

PLANS: dict[str, dict[str, Any]] = {}
ADD_ONS: dict[str, dict[str, Any]] = {}
DEDUCTIBLE_BENEFITS: list[str] = []
ELECTRONICS_PLUS = "electronics_plus"
CASH_LIMIT = 100.0
HOTEL_NIGHT_LIMIT = 350.0
MEALS_PER_TRAVELER_PER_DAY = 35.0
APPROVAL_LIMIT = 1000.0

Benefit = Literal[
    "trip_cancellation",
    "trip_interruption",
    "trip_delay",
    "baggage_delay",
    "baggage",
    "passport",
    "emergency_medical",
]

BENEFIT_MAXIMUM = {
    "trip_cancellation": "trip_cancellation_max",
    "trip_interruption": "trip_cancellation_max",
    "trip_delay": "trip_delay_max",
    "baggage_delay": "baggage_delay_max",
    "baggage": "baggage_max",
    "passport": "passport_max",
    "emergency_medical": "emergency_medical_max",
}


class PayoutLine(BaseModel):
    """One covered item or expense in a payout calculation."""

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


def load_plan_rules(
    plans: list[dict[str, Any]],
    add_ons: list[dict[str, Any]],
    deductible_benefits: list[str],
) -> None:
    """Replace the payout rules in place with the plans the store holds."""
    PLANS.clear()
    PLANS.update({str(plan["plan"]): plan for plan in plans})
    ADD_ONS.clear()
    ADD_ONS.update({str(add_on["add_on"]): add_on for add_on in add_ons})
    DEDUCTIBLE_BENEFITS[:] = deductible_benefits


class PayoutStep(TypedDict):
    """One line in a payout calculation."""

    step: str
    amount: float


class PayoutResult(TypedDict):
    """A payout calculation and its approval requirement."""

    calculation: list[PayoutStep]
    payout: float
    needs_sign_off: bool


def _step(description: str, amount: float) -> PayoutStep:
    return {"step": description, "amount": round(amount, 2)}


def _limit_for(line: PayoutLine, policy: dict[str, object]) -> float:
    """Return the maximum payable amount for one line."""
    plan_name = str(policy["plan"])
    plan = PLANS[plan_name]
    travelers = len(cast(list[object], policy["travelers"]))
    match line.kind:
        case "item":
            return float(plan["per_item_limit"]) * line.quantity
        case "electronics":
            per_item = (
                float(ADD_ONS[ELECTRONICS_PLUS]["electronics_per_item_limit"])
                if "electronics_plus" in cast(list[str], policy["add_ons"])
                else plan["per_item_limit"]
            )
            return float(per_item) * line.quantity
        case "hotel":
            rooms = ceil(travelers / 2)
            return HOTEL_NIGHT_LIMIT * rooms * line.nights
        case "meals_without_receipts":
            days = ceil(line.hours / 24)
            return MEALS_PER_TRAVELER_PER_DAY * travelers * days
        case _:
            return inf


def _eligible_amount(line: PayoutLine, policy: dict[str, object]) -> PayoutStep:
    limit = _limit_for(line, policy)
    if line.amount > limit:
        return _step(f"{line.description}, limited to ${limit:,.2f}", limit)
    return _step(line.description, line.amount)


def _benefit_maximum(policy: dict[str, object], benefit: Benefit) -> float:
    plan = PLANS[str(policy["plan"])]
    maximum = float(plan[BENEFIT_MAXIMUM[benefit]])
    if benefit in ("trip_cancellation", "trip_interruption"):
        trip = cast(dict[str, object], policy["trip"])
        return min(maximum, float(cast(float, trip["trip_cost"])))
    return maximum


def work_out_payout(
    policy: dict[str, object],
    benefit: Benefit,
    lines: list[PayoutLine],
    paid_by_others: float = 0.0,
) -> PayoutResult:
    """Work out an approved claim payout from the policy rules."""
    calculation = [
        _eligible_amount(line, policy) for line in lines if line.kind != "cash"
    ]
    cash = sum(line.amount for line in lines if line.kind == "cash")
    if cash:
        calculation.append(
            _step(f"Cash, up to ${CASH_LIMIT:,.0f} in all", min(cash, CASH_LIMIT))
        )
    total = sum(entry["amount"] for entry in calculation)

    if paid_by_others:
        calculation.append(
            _step("Less what others have paid or refunded", -paid_by_others)
        )
        total -= paid_by_others

    if benefit in DEDUCTIBLE_BENEFITS and total > 0:
        deductible = min(float(PLANS[str(policy["plan"])]["deductible"]), total)
        if deductible:
            calculation.append(_step("Less the deductible", -deductible))
            total -= deductible

    maximum = _benefit_maximum(policy, benefit)
    if total > maximum:
        calculation.append(
            _step(
                f"Less the amount over the maximum of ${maximum:,.0f}",
                maximum - total,
            )
        )
        total = maximum

    if total < 0:
        calculation.append(_step("Nothing is left to pay", -total))
        total = 0.0

    payout = round(total, 2)
    return {
        "calculation": calculation,
        "payout": payout,
        "needs_sign_off": payout > APPROVAL_LIMIT,
    }

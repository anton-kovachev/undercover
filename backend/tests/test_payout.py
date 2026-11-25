import json
from pathlib import Path
from typing import cast

from backend.payout import PayoutLine, work_out_payout


def policy() -> dict[str, object]:
    records = json.loads(
        (Path(__file__).parents[2] / "data" / "policies.json").read_text()
    )
    plans = json.loads((Path(__file__).parents[2] / "data" / "plans.json").read_text())
    record = records[0]
    return {
        "plan": record["plan"],
        "add_ons": record["add_ons"],
        "travelers": record["travelers"],
        "trip": {
            "trip_cost": record["trip"]["trip_cost"],
        },
        "_plans": plans,
    }


def test_payout_applies_item_limit_and_deductible() -> None:
    result = work_out_payout(
        policy(),
        "baggage",
        [PayoutLine(description="Suitcase", amount=900, kind="item")],
    )
    assert result["payout"] > 0
    assert result["needs_sign_off"] is False
    assert any("limited" in step["step"] for step in result["calculation"])


def test_payout_caps_cash_and_subtracts_other_refund() -> None:
    result = work_out_payout(
        policy(),
        "baggage",
        [PayoutLine(description="Cash", amount=200, kind="cash")],
        paid_by_others=25,
    )
    assert result["payout"] == 25
    assert result["calculation"][-1]["step"] == "Less the deductible"


def test_payout_handles_hotel_and_meals_limits() -> None:
    result = work_out_payout(
        policy(),
        "trip_delay",
        [
            PayoutLine(description="Hotel", amount=1000, kind="hotel", nights=2),
            PayoutLine(
                description="Meals", amount=500, kind="meals_without_receipts", hours=25
            ),
        ],
    )
    assert result["payout"] > 0
    assert all(
        step["amount"] == round(step["amount"], 2) for step in result["calculation"]
    )


def test_payout_caps_trip_benefit_at_trip_cost() -> None:
    result = work_out_payout(
        policy(),
        "trip_cancellation",
        [PayoutLine(description="Trip", amount=10000, kind="expense")],
    )
    trip = cast(dict[str, object], policy()["trip"])
    assert result["payout"] <= float(cast(float, trip["trip_cost"]))


def test_payout_can_need_sign_off() -> None:
    result = work_out_payout(
        policy(),
        "emergency_medical",
        [PayoutLine(description="Hospital", amount=5000, kind="expense")],
    )
    assert result["needs_sign_off"] is True

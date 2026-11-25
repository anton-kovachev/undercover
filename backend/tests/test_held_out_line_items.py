import json
from decimal import Decimal
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.mark.parametrize(
    ("claims_file", "decisions_file"),
    [
        ("claims.json", "evals/decisions.json"),
        ("evals/held_out_claims.json", "evals/held_out_decisions.json"),
        ("evals/harder/claims.json", "evals/harder/decisions.json"),
        ("evals/even_harder/claims.json", "evals/even_harder/decisions.json"),
    ],
)
def test_line_items_reconcile_with_claims_and_decisions(
    claims_file: str, decisions_file: str
) -> None:
    claims = json.loads(
        (DATA / claims_file).read_text(encoding="utf-8"),
        parse_float=Decimal,
    )
    decisions = json.loads(
        (DATA / decisions_file).read_text(encoding="utf-8"),
        parse_float=Decimal,
    )
    claims_by_id = {claim["claim_id"]: claim for claim in claims}
    assert len(claims_by_id) == len(claims)
    assert {decision["claim_id"] for decision in decisions} == claims_by_id.keys()
    assert len(decisions) == len(claims)

    for decision in decisions:
        items = claims_by_id[decision["claim_id"]]["items"]
        details = decision["reasons_per_line_item"]
        assert len(details) == len(items), decision["claim_id"]
        for item, detail in zip(items, details, strict=True):
            assert detail["description"] == item["description"]
            assert detail["claimed_amount"] == item["amount"]
            assert 0 <= detail["approved_amount"] <= item["amount"]
            assert detail["outcome"] in {"covered", "not_covered", "pending"}
            assert detail["reason"].strip()
            if detail["outcome"] != "covered":
                assert detail["approved_amount"] == 0
            if decision["decision"] == "refer":
                assert detail["outcome"] == "pending"
            if decision["decision"] == "decline":
                assert detail["outcome"] == "not_covered"
        assert (
            sum(detail["approved_amount"] for detail in details) == decision["payout"]
        )


@pytest.mark.parametrize(
    ("folder", "claim_id", "expected"),
    [
        ("harder", "CLM-1204", {0: "579", 2: "232", 3: "162.40", 5: "609.60"}),
        ("harder", "CLM-1207", {0: "89", 1: "50", 2: "100", 3: "0", 7: "32.50"}),
        ("harder", "CLM-1218", {0: "979.80", 3: "1224", 6: "79.50", 9: "112.50"}),
        ("even_harder", "CLM-1302", {0: "1710", 3: "45"}),
        ("even_harder", "CLM-1313", {0: "187.60", 4: "150"}),
        ("even_harder", "CLM-1321", {0: "284", 1: "118.40", 2: "258"}),
        ("even_harder", "CLM-1322", {0: "115.70", 5: "0"}),
    ],
)
def test_item_specific_offsets_and_shared_limits(
    folder: str, claim_id: str, expected: dict[int, str]
) -> None:
    decisions = json.loads(
        (DATA / "evals" / folder / "decisions.json").read_text(encoding="utf-8"),
        parse_float=Decimal,
    )
    decision = next(item for item in decisions if item["claim_id"] == claim_id)
    for index, amount in expected.items():
        assert decision["reasons_per_line_item"][index]["approved_amount"] == Decimal(
            amount
        )

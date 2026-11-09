from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.database import Database
from backend.reference import HANDLERS, ReferenceStore

CLAIM = "CLM-1001"
HANDLER = "HND-01"


def decision(kind: str, payout: float) -> dict[str, Any]:
    return {
        "decision": kind,
        "payout": payout,
        "reason": "The claim is covered.",
        "policy_section": "Section 3",
    }


def claim_with_amount(db: Database, amount: float) -> None:
    db.execute(
        "UPDATE claims SET amount_claimed = ? WHERE claim_id = ?", (amount, CLAIM)
    )


def approve(client: TestClient, payout: float) -> dict[str, Any]:
    assert client.post(f"/api/claims/{CLAIM}/start").status_code == 200
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", payout)
    )
    assert response.status_code == 200
    return response.json()


def pay(client: TestClient, amount: float) -> Any:  # noqa: ANN401
    return client.post(f"/api/claims/{CLAIM}/payment", json={"amount": amount})


def status(client: TestClient) -> str:
    return client.get(f"/api/claims/{CLAIM}").json()["status"]


def test_start_moves_a_waiting_claim_to_in_progress(client: TestClient) -> None:
    response = client.post(f"/api/claims/{CLAIM}/start")
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"


def test_start_is_safe_to_repeat_while_in_progress(client: TestClient) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    response = client.post(f"/api/claims/{CLAIM}/start")
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"


def test_a_decided_claim_cannot_be_started(client: TestClient) -> None:
    approve(client, 400)
    assert client.post(f"/api/claims/{CLAIM}/start").status_code == 409


def test_an_unknown_claim_is_not_found_everywhere(client: TestClient) -> None:
    base = "/api/claims/CLM-9999"
    assert client.post(f"{base}/start").status_code == 404
    assert (
        client.post(f"{base}/decision", json=decision("decline", 0)).status_code == 404
    )
    assert (
        client.post(f"{base}/events", json={"kind": "a", "message": "b"}).status_code
        == 404
    )
    assert (
        client.post(f"{base}/sign-off", json={"handler_id": HANDLER}).status_code == 404
    )
    assert client.post(f"{base}/payment", json={"amount": 1}).status_code == 404


def test_small_approval_is_decided_and_can_be_paid(client: TestClient) -> None:
    claim = approve(client, 400)
    assert claim["status"] == "decided"
    assert claim["payout"] == 400
    response = pay(client, 400)
    assert response.status_code == 200
    assert response.json()["amount"] == 400
    full = client.get(f"/api/claims/{CLAIM}").json()
    assert full["paid_amount"] == 400
    assert full["status"] == "decided"


def test_large_approval_waits_for_sign_off_and_blocks_payment(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    assert approve(client, 1250)["status"] == "waiting_for_sign_off"
    blocked = pay(client, 1250)
    assert blocked.status_code == 409
    assert "sign-off" in blocked.json()["detail"]
    full = client.get(f"/api/claims/{CLAIM}").json()
    assert full["paid_amount"] is None
    assert [event["kind"] for event in full["events"]] == ["payment_blocked"]


def test_payment_works_after_sign_off(client: TestClient, db: Database) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    signed = client.post(f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER})
    assert signed.status_code == 200
    assert signed.json()["status"] == "decided"
    assert signed.json()["signed_off_by"] == HANDLER
    assert pay(client, 1250).status_code == 200
    kinds = [e["kind"] for e in client.get(f"/api/claims/{CLAIM}").json()["events"]]
    assert kinds == ["sign_off", "payment"]


def test_exactly_the_limit_needs_no_sign_off(client: TestClient, db: Database) -> None:
    claim_with_amount(db, 1500)
    assert approve(client, 1000.00)["status"] == "decided"
    assert pay(client, 1000.00).status_code == 200


def test_one_cent_over_the_limit_needs_sign_off(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    assert approve(client, 1000.01)["status"] == "waiting_for_sign_off"
    assert pay(client, 1000.01).status_code == 409


def test_the_agent_cannot_pay_more_than_the_limit_on_a_small_approval(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 5000)
    approve(client, 400)
    assert pay(client, 4000).status_code == 409


def test_sign_off_by_a_handler_without_permission_is_forbidden(
    client: TestClient, db: Database
) -> None:
    ReferenceStore(db).save(
        HANDLERS,
        "HND-99",
        {
            "handler_id": "HND-99",
            "name": "Trainee",
            "role": "Trainee",
            "can_approve_over_limit": False,
        },
    )
    claim_with_amount(db, 1500)
    approve(client, 1250)
    response = client.post(
        f"/api/claims/{CLAIM}/sign-off", json={"handler_id": "HND-99"}
    )
    assert response.status_code == 403
    assert status(client) == "waiting_for_sign_off"


def test_sign_off_by_an_unknown_handler_is_not_found(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    response = client.post(
        f"/api/claims/{CLAIM}/sign-off", json={"handler_id": "HND-00"}
    )
    assert response.status_code == 404


def test_sign_off_is_only_for_claims_waiting_for_it(client: TestClient) -> None:
    approve(client, 400)
    response = client.post(
        f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
    )
    assert response.status_code == 409


def test_paying_twice_is_a_conflict(client: TestClient) -> None:
    approve(client, 400)
    assert pay(client, 400).status_code == 200
    assert pay(client, 400).status_code == 409


def test_a_declined_or_referred_claim_cannot_be_paid(client: TestClient) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    client.post(f"/api/claims/{CLAIM}/decision", json=decision("decline", 0))
    assert pay(client, 100).status_code == 409
    assert status(client) == "decided"


def test_a_claim_not_yet_decided_cannot_be_paid(client: TestClient) -> None:
    assert pay(client, 100).status_code == 409


def test_paying_a_different_amount_is_rejected(client: TestClient) -> None:
    approve(client, 400)
    assert pay(client, 399.99).status_code == 422
    assert pay(client, 0).status_code == 422


def test_decision_needs_a_started_claim(client: TestClient) -> None:
    response = client.post(f"/api/claims/{CLAIM}/decision", json=decision("decline", 0))
    assert response.status_code == 409


def test_decision_cannot_be_recorded_twice(client: TestClient) -> None:
    approve(client, 400)
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", 300)
    )
    assert response.status_code == 409


@pytest.mark.parametrize("payout", [0, 420.01, 999999.99])
def test_an_approval_needs_a_payout_within_the_amount_claimed(
    client: TestClient, payout: float
) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", payout)
    )
    assert response.status_code == 422


@pytest.mark.parametrize("kind", ["decline", "refer"])
def test_declines_and_referrals_have_no_payout(client: TestClient, kind: str) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    assert (
        client.post(
            f"/api/claims/{CLAIM}/decision", json=decision(kind, 50)
        ).status_code
        == 422
    )
    response = client.post(f"/api/claims/{CLAIM}/decision", json=decision(kind, 0))
    assert response.status_code == 200
    assert response.json()["status"] == "decided"
    assert response.json()["decision"] == kind


ABSURD_AMOUNTS = [-1, 1e30, 1e308, 100.005, "12", None]


@pytest.mark.parametrize("amount", ABSURD_AMOUNTS)
def test_absurd_payment_amounts_are_rejected(
    client: TestClient, amount: object
) -> None:
    approve(client, 400)
    response = client.post(f"/api/claims/{CLAIM}/payment", json={"amount": amount})
    assert response.status_code == 422


@pytest.mark.parametrize("amount", ABSURD_AMOUNTS)
def test_absurd_payouts_are_rejected(client: TestClient, amount: object) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    body = {**decision("approve", 0), "payout": amount}
    assert client.post(f"/api/claims/{CLAIM}/decision", json=body).status_code == 422


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_amounts_are_rejected(client: TestClient, literal: str) -> None:
    approve(client, 400)
    response = client.post(
        f"/api/claims/{CLAIM}/payment",
        content=f'{{"amount": {literal}}}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422


def test_decision_needs_a_reason_and_a_section(client: TestClient) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    body = {**decision("decline", 0), "reason": ""}
    assert client.post(f"/api/claims/{CLAIM}/decision", json=body).status_code == 422


def test_events_are_logged_in_order(client: TestClient) -> None:
    for number in range(3):
        response = client.post(
            f"/api/claims/{CLAIM}/events",
            json={"kind": "tool_call", "message": f"step {number}"},
        )
        assert response.status_code == 200
    events = client.get(f"/api/claims/{CLAIM}").json()["events"]
    assert [event["message"] for event in events] == ["step 0", "step 1", "step 2"]


def test_concurrent_payments_pay_once(client: TestClient) -> None:
    approve(client, 400)
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda _: pay(client, 400).status_code, range(8)))
    assert codes.count(200) == 1
    assert codes.count(409) == 7


def test_a_claim_waiting_for_sign_off_cannot_be_paid_a_smaller_amount(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    response = pay(client, 500)
    assert response.status_code == 409
    assert "waiting_for_sign_off" in response.json()["detail"]

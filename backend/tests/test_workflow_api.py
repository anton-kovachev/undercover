from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.database import Database
from backend.reference import HANDLERS, ReferenceStore
from backend.testing import record_calculation
from backend.tests.claim_helpers import (
    claim_token,
    owned,
    start_claim,
    start_evaluation_claim,
)

CLAIM = "CLM-1001"
HANDLER = "HND-01"


def decision(kind: str, payout: float) -> dict[str, Any]:
    return {
        "decision": kind,
        "payout": payout,
        "reason": "The claim is covered.",
        "policy_section": "Section 3",
        "decided_by": "UnderCover Agent v1",
    }


def claim_with_amount(db: Database, amount: float) -> None:
    db.execute(
        "UPDATE claims SET amount_claimed = ? WHERE claim_id = ?", (amount, CLAIM)
    )


def approve(client: TestClient, payout: float) -> dict[str, Any]:
    assert start_claim(client, CLAIM).status_code == 200
    record_calculation(client, CLAIM, payout, claim_token(client, CLAIM))
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", payout)),
    )
    assert response.status_code == 200
    return response.json()


def pay(client: TestClient, amount: float) -> Any:  # noqa: ANN401
    return client.post(
        f"/api/claims/{CLAIM}/payment", json=owned(client, CLAIM, {"amount": amount})
    )


def status(client: TestClient) -> str:
    return client.get(f"/api/claims/{CLAIM}").json()["status"]


def review_checkpoint_saved(client: TestClient) -> Any:  # noqa: ANN401
    return client.post(
        f"/api/claims/{CLAIM}/recovery",
        json=owned(
            client,
            CLAIM,
            {
                "status": "waiting_for_sign_off",
                "checkpoint_at": "2026-01-01T00:00:00+00:00",
            },
        ),
    )


@pytest.mark.parametrize("action", ["sign-off", "reject-sign-off"])
def test_review_waits_for_checkpoint(durable_client: TestClient, action: str) -> None:
    app: Any = durable_client.app
    claim_with_amount(app.state.db, 1500)
    approve(durable_client, 1250)
    body = {"handler_id": HANDLER}
    if action == "reject-sign-off":
        body["note"] = "Review the policy."

    blocked = durable_client.post(f"/api/claims/{CLAIM}/{action}", json=body)
    assert blocked.status_code == 409
    assert "saving the review checkpoint" in blocked.json()["detail"]
    assert status(durable_client) == "waiting_for_sign_off"
    assert durable_client.get(f"/api/claims/{CLAIM}").json()["paid_amount"] is None

    assert review_checkpoint_saved(durable_client).status_code == 200
    assert (
        durable_client.post(f"/api/claims/{CLAIM}/{action}", json=body).status_code
        == 200
    )


def test_review_lock_survives_worker_loss_and_is_reset_with_claim(
    durable_client: TestClient,
) -> None:
    app: Any = durable_client.app
    claim_with_amount(app.state.db, 1500)
    approve(durable_client, 1250)
    old_token = claim_token(durable_client, CLAIM)
    app.state.db.execute(
        "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
        (CLAIM,),
    )
    recovered = durable_client.post(f"/api/claims/{CLAIM}/start-direct")
    assert recovered.status_code == 200
    assert recovered.json()["thread_id"] == CLAIM
    stale = durable_client.post(
        f"/api/claims/{CLAIM}/recovery",
        json={
            "status": "waiting_for_sign_off",
            "checkpoint_at": "2026-01-01T00:00:00+00:00",
            "claim_lease_token": old_token,
        },
    )
    assert stale.status_code == 409
    assert (
        durable_client.post(
            f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
        ).status_code
        == 409
    )
    assert durable_client.post(f"/api/claims/{CLAIM}/reset").status_code == 200
    assert (
        app.state.db.fetch_one(
            "SELECT claim_id FROM claim_review_locks WHERE claim_id = ?", (CLAIM,)
        )
        is None
    )


def test_gateway_hold_also_waits_for_checkpoint(durable_client: TestClient) -> None:
    approve(durable_client, 400)
    held = durable_client.post(
        f"/api/claims/{CLAIM}/gateway-hold",
        json=owned(durable_client, CLAIM, {"reason": "Gateway refused"}),
    )
    assert held.status_code == 200
    assert (
        durable_client.post(
            f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
        ).status_code
        == 409
    )
    assert review_checkpoint_saved(durable_client).status_code == 200
    assert (
        durable_client.post(
            f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
        ).status_code
        == 200
    )


def test_start_moves_a_waiting_claim_to_in_progress(client: TestClient) -> None:
    response = start_claim(client, CLAIM)
    assert response.status_code == 200
    assert response.json()["status"] == "in_progress"


def test_second_direct_worker_cannot_take_an_owned_claim(client: TestClient) -> None:
    first = start_claim(client, CLAIM)
    response = start_claim(client, CLAIM)
    assert response.status_code == 409
    assert (
        client.get(f"/api/claims/{CLAIM}").json()["thread_id"]
        == first.json()["thread_id"]
    )


def test_a_decided_claim_cannot_be_started(client: TestClient) -> None:
    approve(client, 400)
    assert start_claim(client, CLAIM).status_code == 409


def test_an_unknown_claim_is_not_found_everywhere(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    base = "/api/claims/CLM-9999"
    assert client.post(f"{base}/start-direct").status_code == 404
    assert (
        client.post(
            f"{base}/decision", json=owned(client, CLAIM, decision("decline", 0))
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"{base}/events", json=owned(client, CLAIM, {"kind": "a", "message": "b"})
        ).status_code
        == 404
    )
    assert (
        client.post(f"{base}/sign-off", json={"handler_id": HANDLER}).status_code == 404
    )
    assert (
        client.post(
            f"{base}/payment", json=owned(client, CLAIM, {"amount": 1})
        ).status_code
        == 404
    )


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
    assert blocked.status_code == 403
    assert "sign-off" in blocked.json()["detail"]
    full = client.get(f"/api/claims/{CLAIM}").json()
    assert full["paid_amount"] is None
    assert full["events"] == []


def test_over_limit_payment_is_rejected_before_claim_lookup(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    response = client.post(
        "/api/claims/CLM-9999/payment",
        json=owned(client, CLAIM, {"amount": 1250}),
    )
    assert response.status_code == 403
    assert "1,000.00" in response.json()["detail"]


def test_payment_works_after_sign_off(client: TestClient, db: Database) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    signed = client.post(f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER})
    assert signed.status_code == 200
    assert signed.json()["status"] == "decided"
    assert signed.json()["signed_off_by"] == HANDLER
    assert signed.json()["paid_amount"] == 1250
    kinds = [e["kind"] for e in client.get(f"/api/claims/{CLAIM}").json()["events"]]
    assert kinds == ["sign_off", "payment"]


def test_sign_off_rejection_preserves_note_for_re_review(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    rejected = client.post(
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": HANDLER, "note": "Please review the hotel receipts."},
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "sent_back"
    assert rejected.json()["sign_off_status"] == "rejected"
    assert rejected.json()["sign_off_note"] == "Please review the hotel receipts."
    assert rejected.json()["decision"] is None
    assert rejected.json()["decision_history"][0]["payout"] == 1250
    assert (
        rejected.json()["decision_history"][0]["note"]
        == "Please review the hotel receipts."
    )
    events = client.get(f"/api/claims/{CLAIM}").json()["events"]
    assert events[-1]["kind"] == "sign_off_rejected"


def test_sent_back_claim_take_heartbeat_and_recovery(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    assert (
        client.post(
            f"/api/claims/{CLAIM}/reject-sign-off",
            json={
                "handler_id": HANDLER,
                "note": "Review the receipts.\nCheck the policy.",
            },
        ).status_code
        == 200
    )
    assert CLAIM in [
        item["claim_id"] for item in client.get("/api/claims/available").json()
    ]
    assert (
        client.post(f"/api/claims/{CLAIM}/take", json={"token": "one"}).status_code
        == 200
    )
    assert (
        client.post(f"/api/claims/{CLAIM}/take", json={"token": "two"}).status_code
        == 409
    )
    assert (
        client.post(f"/api/claims/{CLAIM}/heartbeat", json={"token": "two"}).status_code
        == 409
    )
    assert (
        client.post(f"/api/claims/{CLAIM}/heartbeat", json={"token": "one"}).status_code
        == 200
    )
    assert CLAIM not in [
        item["claim_id"] for item in client.get("/api/claims/available").json()
    ]
    db.execute(
        "UPDATE claim_resume_leases SET heartbeat_at = ? WHERE claim_id = ?",
        ("2000-01-01T00:00:00+00:00", CLAIM),
    )
    db.execute(
        "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
        (CLAIM,),
    )
    assert CLAIM in [
        item["claim_id"] for item in client.get("/api/claims/available").json()
    ]
    assert (
        client.post(f"/api/claims/{CLAIM}/take", json={"token": "two"}).status_code
        == 200
    )
    assert (
        client.post(f"/api/claims/{CLAIM}/heartbeat", json={"token": "one"}).status_code
        == 409
    )


def test_concurrent_takes_have_one_winner(client: TestClient, db: Database) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    assert (
        client.post(
            f"/api/claims/{CLAIM}/reject-sign-off",
            json={"handler_id": HANDLER, "note": "Check the policy."},
        ).status_code
        == 200
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(
            pool.map(
                lambda token: (
                    client.post(
                        f"/api/claims/{CLAIM}/take", json={"token": token}
                    ).status_code
                ),
                ["resume", "dispatch"],
            )
        )
    assert sorted(codes) == [200, 409]


def test_sign_off_and_send_back_have_one_winner(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    with ThreadPoolExecutor(max_workers=2) as pool:
        approved = pool.submit(
            client.post, f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
        )
        rejected = pool.submit(
            client.post,
            f"/api/claims/{CLAIM}/reject-sign-off",
            json={"handler_id": HANDLER, "note": "Review the policy."},
        )
        assert sorted(
            [approved.result().status_code, rejected.result().status_code]
        ) == [
            200,
            409,
        ]
    claim = client.get(f"/api/claims/{CLAIM}").json()
    if claim["status"] == "decided":
        assert claim["paid_amount"] == 1250
        assert not claim["decision_history"]
    else:
        assert claim["status"] == "sent_back"
        assert claim["paid_amount"] is None
        assert claim["decision_history"][0]["payout"] == 1250


@pytest.mark.parametrize("note", ["", "  \n ", "x" * 1001])
def test_send_back_rejects_empty_or_overlong_notes(
    client: TestClient, db: Database, note: str
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    response = client.post(
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": HANDLER, "note": note},
    )
    assert response.status_code == 422
    assert status(client) == "waiting_for_sign_off"


def test_send_back_accepts_a_thousand_character_note(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    note = "x" * 1000
    response = client.post(
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": HANDLER, "note": note},
    )
    assert response.status_code == 200
    assert response.json()["decision_history"][0]["note"] == note


def test_exactly_the_limit_needs_no_sign_off(client: TestClient, db: Database) -> None:
    claim_with_amount(db, 1500)
    assert approve(client, 1000.00)["status"] == "decided"
    assert pay(client, 1000.00).status_code == 200


def test_one_cent_over_the_limit_needs_sign_off(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    assert approve(client, 1000.01)["status"] == "waiting_for_sign_off"
    assert pay(client, 1000.01).status_code == 403


def test_the_agent_cannot_pay_more_than_the_limit_on_a_small_approval(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 5000)
    approve(client, 400)
    assert pay(client, 4000).status_code == 403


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


def test_send_back_by_a_handler_without_permission_is_forbidden(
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
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": "HND-99", "note": "Check the limit."},
    )
    assert response.status_code == 403
    assert status(client) == "waiting_for_sign_off"


def test_send_back_refuses_evaluation_copies(client: TestClient, db: Database) -> None:
    db.execute(
        "INSERT INTO evaluations "
        "(evaluation_id, set_label, concurrency, model, reasoning_effort, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("EVAL-1", "evaluation", 1, "test-model", "low", "planned", "created"),
    )
    db.execute(
        "INSERT INTO evaluation_claims "
        "(evaluation_id, copy_claim_id, source_claim_id) VALUES (?, ?, ?)",
        ("EVAL-1", "CLM-1002", CLAIM),
    )
    response = client.post(
        "/api/claims/CLM-1002/reject-sign-off",
        json={"handler_id": HANDLER, "note": "Check the limit."},
    )
    assert response.status_code == 409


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


def test_paying_twice_is_idempotent(client: TestClient) -> None:
    approve(client, 400)
    assert pay(client, 400).status_code == 200
    assert pay(client, 400).status_code == 200


def test_payment_table_keeps_one_record_for_duplicate_requests(
    client: TestClient, db: Database
) -> None:
    approve(client, 400)
    assert pay(client, 400).status_code == 200
    assert pay(client, 400).status_code == 200
    payments = db.fetch_all(
        "SELECT claim_id, amount FROM payments WHERE claim_id = ?", (CLAIM,)
    )
    assert [dict(payment) for payment in payments] == [
        {"claim_id": CLAIM, "amount": 400.0}
    ]


def test_a_declined_or_referred_claim_cannot_be_paid(client: TestClient) -> None:
    start_claim(client, CLAIM)
    client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("decline", 0)),
    )
    assert pay(client, 100).status_code == 409
    assert status(client) == "decided"


def test_a_claim_not_yet_decided_cannot_be_paid(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    assert pay(client, 100).status_code == 409


def test_paying_a_different_amount_is_rejected(client: TestClient) -> None:
    approve(client, 400)
    assert pay(client, 399.99).status_code == 422
    assert pay(client, 0).status_code == 422


def test_reset_claim_rejects_the_previous_workers_decision(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    assert client.post(f"/api/claims/{CLAIM}/reset").status_code == 200
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("decline", 0)),
    )
    assert response.status_code == 409


def test_decision_cannot_be_recorded_twice(client: TestClient) -> None:
    approve(client, 400)
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", 300)),
    )
    assert response.status_code == 409


@pytest.mark.parametrize("payout", [0, 420.01, 999999.99])
def test_an_approval_needs_a_payout_within_the_amount_claimed(
    client: TestClient, payout: float
) -> None:
    start_claim(client, CLAIM)
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", payout)),
    )
    assert response.status_code == 422


@pytest.mark.parametrize("kind", ["decline", "refer"])
def test_declines_and_referrals_have_no_payout(client: TestClient, kind: str) -> None:
    start_claim(client, CLAIM)
    assert (
        client.post(
            f"/api/claims/{CLAIM}/decision",
            json=owned(client, CLAIM, decision(kind, 50)),
        ).status_code
        == 422
    )
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=owned(client, CLAIM, decision(kind, 0))
    )
    assert response.status_code == 200
    assert response.json()["status"] == "decided"
    assert response.json()["decision"] == kind


ABSURD_AMOUNTS = [-1, 1e30, 1e308, 100.005, "12", None]


@pytest.mark.parametrize("amount", ABSURD_AMOUNTS)
def test_absurd_payment_amounts_are_rejected(
    client: TestClient, amount: object
) -> None:
    approve(client, 400)
    response = client.post(
        f"/api/claims/{CLAIM}/payment", json=owned(client, CLAIM, {"amount": amount})
    )
    assert response.status_code == 422


@pytest.mark.parametrize("amount", ABSURD_AMOUNTS)
def test_absurd_payouts_are_rejected(client: TestClient, amount: object) -> None:
    start_claim(client, CLAIM)
    body = {**decision("approve", 0), "payout": amount}
    assert (
        client.post(
            f"/api/claims/{CLAIM}/decision", json=owned(client, CLAIM, body)
        ).status_code
        == 422
    )


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_amounts_are_rejected(client: TestClient, literal: str) -> None:
    approve(client, 400)
    token = claim_token(client, CLAIM)
    response = client.post(
        f"/api/claims/{CLAIM}/payment",
        content=f'{{"amount": {literal}, "claim_lease_token": "{token}"}}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("field", ["reason", "policy_section", "decided_by"])
def test_decision_needs_a_reason_a_section_and_a_maker(
    client: TestClient, field: str
) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    body = {**decision("decline", 0), field: " "}
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=owned(client, CLAIM, body)
    )
    assert response.status_code == 422
    assert "section 14" in response.json()["detail"]


def test_an_approval_needs_the_calculation_it_pays(client: TestClient) -> None:
    start_claim(client, CLAIM)
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", 300)),
    )
    assert response.status_code == 422
    assert "calculate the payout" in response.json()["detail"]
    record_calculation(client, CLAIM, 200, claim_token(client, CLAIM))
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", 300)),
    )
    assert response.status_code == 422
    assert "calculated $200.00" in response.json()["detail"]
    response = client.post(
        f"/api/claims/{CLAIM}/decision",
        json=owned(client, CLAIM, decision("approve", 200)),
    )
    record = response.json()
    assert record["decided_by"] == "UnderCover Agent v1"
    assert record["manual_version"] == "2026.2"
    assert record["calculation"][-1]["amount"] is not None


def test_a_gateway_refused_payment_is_held_for_sign_off_and_paid_once(
    client: TestClient,
) -> None:
    approve(client, 400)
    held = client.post(
        f"/api/claims/{CLAIM}/gateway-hold",
        json=owned(client, CLAIM, {"reason": "Policy refused"}),
    )
    assert held.status_code == 200
    assert held.json()["status"] == "waiting_for_sign_off"
    assert held.json()["hold_source"] == "gateway"
    signed = client.post(f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER})
    assert signed.json()["paid_amount"] == 400


def test_events_are_logged_in_order(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    for number in range(3):
        response = client.post(
            f"/api/claims/{CLAIM}/events",
            json=owned(
                client, CLAIM, {"kind": "tool_call", "message": f"step {number}"}
            ),
        )
        assert response.status_code == 200
    events = client.get(f"/api/claims/{CLAIM}").json()["events"]
    assert [event["message"] for event in events] == ["step 0", "step 1", "step 2"]


def test_concurrent_payments_pay_once(client: TestClient, db: Database) -> None:
    approve(client, 400)
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda _: pay(client, 400).status_code, range(8)))
    assert codes.count(200) == 8
    payment_count = db.fetch_one(
        "SELECT COUNT(*) AS count FROM payments WHERE claim_id = ?", (CLAIM,)
    )
    assert payment_count is not None
    assert payment_count["count"] == 1


def test_a_claim_waiting_for_sign_off_cannot_be_paid_a_smaller_amount(
    client: TestClient, db: Database
) -> None:
    claim_with_amount(db, 1500)
    approve(client, 1250)
    response = pay(client, 500)
    assert response.status_code == 409
    assert "waiting_for_sign_off" in response.json()["detail"]


def test_reset_clears_decision_payment_and_related_claim_state(
    client: TestClient, db: Database
) -> None:
    approve(client, 400)
    assert pay(client, 400).status_code == 200
    db.execute(
        "INSERT INTO claim_harness "
        "(claim_id, attempt_count, retry_disabled, failure_reason) "
        "VALUES (?, ?, ?, ?)",
        (CLAIM, 2, 1, "failed"),
    )
    db.execute(
        "INSERT INTO model_usage "
        "(usage_id, claim_id, model, reasoning_effort, input_tokens, "
        "output_tokens, cost, started_at, completed_at, attempt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("usage-1", CLAIM, "test-model", "low", 1, 1, 0, "start", "end", 1),
    )
    db.execute(
        "INSERT INTO claim_timing "
        "(timing_id, claim_id, attempt, status, duration_seconds, started_at, "
        "completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("timing-1", CLAIM, 1, "done", 1.5, "start", "end"),
    )

    response = client.post(f"/api/claims/{CLAIM}/reset")

    assert response.status_code == 200
    claim = response.json()
    assert claim["status"] == "waiting"
    assert claim["decision"] is None
    assert claim["payout"] is None
    assert claim["paid_amount"] is None
    assert claim["attempt_count"] == 0
    assert claim["thread_id"] is None
    assert claim["events"] == []
    assert db.fetch_one("SELECT 1 FROM payments WHERE claim_id = ?", (CLAIM,)) is None
    assert (
        db.fetch_one("SELECT 1 FROM claim_harness WHERE claim_id = ?", (CLAIM,)) is None
    )
    assert (
        db.fetch_one("SELECT 1 FROM model_usage WHERE claim_id = ?", (CLAIM,)) is None
    )
    assert (
        db.fetch_one("SELECT 1 FROM claim_timing WHERE claim_id = ?", (CLAIM,)) is None
    )


def test_reset_returns_an_error_claim_to_waiting(client: TestClient) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    assert (
        client.post(
            f"/api/claims/{CLAIM}/error",
            json=owned(client, CLAIM, {"reason": "Provider unavailable"}),
        ).status_code
        == 200
    )

    response = client.post(f"/api/claims/{CLAIM}/reset")

    assert response.status_code == 200
    assert response.json()["status"] == "waiting"
    assert response.json()["error_reason"] is None


def test_reset_records_pending_cleanup_and_previous_generations(
    client: TestClient, db: Database
) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    customer_id = client.get(f"/api/claims/{CLAIM}").json()["customer_id"]
    for task_id in ("MEM-old-1", "MEM-old-2"):
        db.execute(
            "INSERT INTO memory_tasks "
            "(task_id, claim_id, customer_id, status, payload, created_at, updated_at) "
            "VALUES (?, ?, ?, 'pending', '{}', 'time', 'time')",
            (task_id, CLAIM, customer_id),
        )
    db.execute(
        "INSERT INTO item_memory_tasks "
        "(claim_id, customer_id, revision, status, payload, created_at, updated_at) "
        "VALUES (?, ?, 7, 'done', '[]', 'time', 'time')",
        (CLAIM, customer_id),
    )

    response = client.post(f"/api/claims/{CLAIM}/reset")
    assert response.status_code == 200
    assert response.json()["memory_cleanup"] == "pending"
    row = db.fetch_one(
        "SELECT * FROM memory_cleanup_tasks WHERE claim_id = ?", (CLAIM,)
    )
    assert row is not None
    assert row["customer_id"] == customer_id
    assert row["summary_task_ids"] == '["MEM-old-1", "MEM-old-2"]'
    assert row["item_revision"] == 7
    assert row["status"] == "pending"
    assert (
        db.fetch_one("SELECT 1 FROM memory_tasks WHERE claim_id = ?", (CLAIM,)) is None
    )
    status_response = client.get(f"/api/claims/{CLAIM}/memory-cleanup")
    assert status_response.status_code == 200
    assert status_response.json()[0]["cleanup_id"] == row["cleanup_id"]
    assert status_response.json()[0]["status"] == "pending"

    assert start_claim(client, CLAIM).status_code == 200
    assert client.post(f"/api/claims/{CLAIM}/reset").status_code == 200
    assert len(client.get(f"/api/claims/{CLAIM}/memory-cleanup").json()) == 2


def test_invalid_bulk_reset_does_not_queue_cleanup(
    client: TestClient, db: Database
) -> None:
    assert start_claim(client, CLAIM).status_code == 200
    response = client.post("/api/claims/reset", json={"claim_ids": [CLAIM, "CLM-1002"]})
    assert response.status_code == 409
    assert client.get(f"/api/claims/{CLAIM}").json()["status"] == "in_progress"
    assert db.fetch_one("SELECT 1 FROM memory_cleanup_tasks") is None


def test_reset_returns_an_in_progress_claim_to_waiting(
    client: TestClient, db: Database
) -> None:
    response = start_claim(client, CLAIM)
    assert response.status_code == 200
    db.execute(
        "INSERT INTO claim_timing "
        "(timing_id, claim_id, attempt, status, duration_seconds, started_at, "
        "completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("timing-active", CLAIM, 1, "running", 1.5, "start", "end"),
    )

    response = client.post(f"/api/claims/{CLAIM}/reset")

    assert response.status_code == 200
    claim = response.json()
    assert claim["status"] == "waiting"
    assert claim["attempt_count"] == 0
    assert claim["thread_id"] is None
    assert claim["recovery_status"] is None
    assert claim["events"] == []
    assert (
        db.fetch_one("SELECT 1 FROM claim_timing WHERE claim_id = ?", (CLAIM,)) is None
    )


def test_global_reset_returns_active_decided_and_error_claims_to_waiting(
    client: TestClient,
) -> None:
    approve(client, 400)
    second_claim = "CLM-1002"
    assert start_claim(client, second_claim).status_code == 200
    assert (
        client.post(
            f"/api/claims/{second_claim}/error",
            json=owned(client, second_claim, {"reason": "Provider unavailable"}),
        ).status_code
        == 200
    )
    active_claim = "CLM-1003"
    assert start_claim(client, active_claim).status_code == 200

    response = client.post("/api/claims/reset", json={"claim_ids": []})

    assert response.status_code == 200
    assert response.json()["reset_claim_ids"] == [CLAIM, second_claim, active_claim]
    assert client.get(f"/api/claims/{CLAIM}").json()["status"] == "waiting"
    assert client.get(f"/api/claims/{active_claim}").json()["status"] == "waiting"
    assert client.get(f"/api/claims/{second_claim}").json()["status"] == "waiting"


def test_reset_rejects_claims_that_are_not_decided_or_live(
    client: TestClient,
) -> None:
    response = client.post(f"/api/claims/{CLAIM}/reset")

    assert response.status_code == 409
    assert "not active, decided or errored" in response.json()["detail"]


def test_reset_rejects_evaluation_copies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim_id = start_evaluation_claim(client, monkeypatch)
    assert (
        client.post(
            f"/api/claims/{claim_id}/decision",
            json=owned(client, claim_id, decision("decline", 0)),
        ).status_code
        == 200
    )

    response = client.post(f"/api/claims/{claim_id}/reset")

    assert response.status_code == 409
    assert response.json()["detail"] == "Evaluation claims cannot be reset"


def test_a_failed_post_sign_off_dispatch_leaves_payment_and_logs_warning(
    durable_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed resume leaves the signed-off payment intact and logs a warning."""
    app: Any = durable_client.app
    claim_with_amount(app.state.db, 1500)
    approve(durable_client, 1250)
    review_checkpoint_saved(durable_client)

    def failing_runner(
        claim_id: str, thread_id: str, status: str, handler_id: str, note: str
    ) -> None:
        raise RuntimeError("agent service unreachable")

    app.state.resume_runner = failing_runner
    signed = durable_client.post(
        f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
    )

    assert signed.status_code == 200
    assert signed.json()["status"] == "decided"
    full = durable_client.get(f"/api/claims/{CLAIM}").json()
    assert full["status"] == "decided"
    assert full["paid_amount"] == 1250
    assert "agent service unreachable" in caplog.text


def test_failed_send_back_resume_stays_available_for_dispatch(
    durable_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    app: Any = durable_client.app
    claim_with_amount(app.state.db, 1500)
    approve(durable_client, 1250)
    review_checkpoint_saved(durable_client)

    def failing_runner(
        claim_id: str, thread_id: str, status: str, handler_id: str, note: str
    ) -> None:
        raise TimeoutError("agent service timed out")

    app.state.resume_runner = failing_runner
    response = durable_client.post(
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": HANDLER, "note": "Check the limit."},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "sent_back"
    assert response.json()["paid_amount"] is None
    assert CLAIM in [
        item["claim_id"] for item in durable_client.get("/api/claims/available").json()
    ]
    assert "agent service timed out" in caplog.text


def test_memory_is_queued_once_for_an_agent_decision_only_when_enabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve(client, 400)
    assert client.get("/api/memory-tasks").json() == []
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")
    start_claim(client, "CLM-1002")
    body = decision("decline", 0)
    client.post("/api/claims/CLM-1002/decision", json=owned(client, "CLM-1002", body))
    client.post("/api/claims/CLM-1002/decision", json=owned(client, "CLM-1002", body))
    tasks = client.get("/api/memory-tasks").json()
    assert [task["claim_id"] for task in tasks] == ["CLM-1002"]
    assert tasks[0]["payload"]["decision"] == "decline"
    done = client.post(f"/api/memory-tasks/{tasks[0]['task_id']}/done")
    assert done.status_code == 200
    assert client.get("/api/memory-tasks").json() == []

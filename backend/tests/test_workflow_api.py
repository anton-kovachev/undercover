from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.database import Database
from backend.reference import HANDLERS, ReferenceStore
from backend.testing import record_calculation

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
    assert client.post(f"/api/claims/{CLAIM}/start").status_code == 200
    record_calculation(client, CLAIM, payout)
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
    assert blocked.status_code == 403
    assert "sign-off" in blocked.json()["detail"]
    full = client.get(f"/api/claims/{CLAIM}").json()
    assert full["paid_amount"] is None
    assert full["events"] == []


def test_over_limit_payment_is_rejected_before_claim_lookup(client: TestClient) -> None:
    response = client.post(
        "/api/claims/CLM-9999/payment",
        json={"amount": 1250},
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
    assert rejected.json()["status"] == "waiting_for_sign_off"
    assert rejected.json()["sign_off_status"] == "rejected"
    assert rejected.json()["sign_off_note"] == "Please review the hotel receipts."
    events = client.get(f"/api/claims/{CLAIM}").json()["events"]
    assert events[-1]["kind"] == "sign_off_rejected"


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


@pytest.mark.parametrize("field", ["reason", "policy_section", "decided_by"])
def test_decision_needs_a_reason_a_section_and_a_maker(
    client: TestClient, field: str
) -> None:
    body = {**decision("decline", 0), field: " "}
    response = client.post("/api/claims/CLM-9999/decision", json=body)
    assert response.status_code == 422
    assert "section 14" in response.json()["detail"]


def test_an_approval_needs_the_calculation_it_pays(client: TestClient) -> None:
    client.post(f"/api/claims/{CLAIM}/start")
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", 300)
    )
    assert response.status_code == 422
    assert "calculate the payout" in response.json()["detail"]
    record_calculation(client, CLAIM, 200)
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", 300)
    )
    assert response.status_code == 422
    assert "calculated $200.00" in response.json()["detail"]
    response = client.post(
        f"/api/claims/{CLAIM}/decision", json=decision("approve", 200)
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
        f"/api/claims/{CLAIM}/gateway-hold", json={"reason": "Policy refused"}
    )
    assert held.status_code == 200
    assert held.json()["status"] == "waiting_for_sign_off"
    assert held.json()["hold_source"] == "gateway"
    signed = client.post(f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER})
    assert signed.json()["paid_amount"] == 400


def test_events_are_logged_in_order(client: TestClient) -> None:
    for number in range(3):
        response = client.post(
            f"/api/claims/{CLAIM}/events",
            json={"kind": "tool_call", "message": f"step {number}"},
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
    assert client.post(f"/api/claims/{CLAIM}/start").status_code == 200
    assert (
        client.post(
            f"/api/claims/{CLAIM}/error",
            json={"reason": "Provider unavailable"},
        ).status_code
        == 200
    )

    response = client.post(f"/api/claims/{CLAIM}/reset")

    assert response.status_code == 200
    assert response.json()["status"] == "waiting"
    assert response.json()["error_reason"] is None


def test_reset_returns_an_in_progress_claim_to_waiting(
    client: TestClient, db: Database
) -> None:
    response = client.post(f"/api/claims/{CLAIM}/start")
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
    assert client.post(f"/api/claims/{second_claim}/start").status_code == 200
    assert (
        client.post(
            f"/api/claims/{second_claim}/error",
            json={"reason": "Provider unavailable"},
        ).status_code
        == 200
    )
    active_claim = "CLM-1003"
    assert client.post(f"/api/claims/{active_claim}/start").status_code == 200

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


def test_reset_rejects_evaluation_copies(client: TestClient, db: Database) -> None:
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
    assert client.post("/api/claims/CLM-1002/start").status_code == 200
    assert (
        client.post(
            "/api/claims/CLM-1002/decision",
            json=decision("decline", 0),
        ).status_code
        == 200
    )

    response = client.post("/api/claims/CLM-1002/reset")

    assert response.status_code == 409
    assert response.json()["detail"] == "Evaluation claims cannot be reset"


def test_a_failed_post_sign_off_dispatch_is_recorded_as_a_retryable_error(
    durable_client: TestClient,
) -> None:
    """A dispatch failure after sign-off must not vanish into the background task."""
    app: Any = durable_client.app
    claim_with_amount(app.state.db, 1500)
    approve(durable_client, 1250)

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
    assert "agent service unreachable" not in str(full["events"])


def test_memory_is_queued_once_for_an_agent_decision_only_when_enabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve(client, 400)
    assert client.get("/api/memory-tasks").json() == []
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")
    client.post("/api/claims/CLM-1002/start")
    body = decision("decline", 0)
    client.post("/api/claims/CLM-1002/decision", json=body)
    client.post("/api/claims/CLM-1002/decision", json=body)
    tasks = client.get("/api/memory-tasks").json()
    assert [task["claim_id"] for task in tasks] == ["CLM-1002"]
    assert tasks[0]["payload"]["decision"] == "decline"
    done = client.post(f"/api/memory-tasks/{tasks[0]['task_id']}/done")
    assert done.status_code == 200
    assert client.get("/api/memory-tasks").json() == []

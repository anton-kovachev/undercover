from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.claim_context import current_claim
from agent.context import Route
from backend import invocation
from backend.claim_coordination import ClaimCoordinator
from backend.claims import EventRepository
from backend.database import Database
from backend.item_memory import screening_fingerprint
from backend.testing import record_calculation
from backend.workflow import ClaimWorkflow, WorkflowError


def _decision(token: str) -> dict[str, object]:
    return {
        "decision": "approve",
        "payout": 100,
        "reason": "Covered",
        "policy_section": "Section 3",
        "decided_by": "Agent",
        "claim_lease_token": token,
    }


def test_direct_worker_receives_capability_and_can_decide_and_pay(
    app: FastAPI, client: TestClient
) -> None:
    tokens: list[str] = []

    def runner(claim_id: str, thread_id: str) -> None:
        context = current_claim.get()
        assert context is not None
        assert context.claim_id == claim_id
        assert thread_id
        tokens.append(context.token)

    app.state.runner = runner
    response = client.post("/api/claims/CLM-1001/run")
    assert response.status_code == 200
    assert len(tokens) == 1
    record_calculation(client, "CLM-1001", 100, tokens[0])
    endpoint = "/api/claims/CLM-1001"
    assert (
        client.post(f"{endpoint}/decision", json=_decision(tokens[0])).status_code
        == 200
    )
    assert (
        client.post(
            f"{endpoint}/payment",
            json={"amount": 100, "claim_lease_token": tokens[0]},
        ).status_code
        == 200
    )


def test_direct_claim_recovery_reuses_thread_and_fences_old_owner(
    client: TestClient, db: Database
) -> None:
    endpoint = "/api/claims/CLM-1001"
    first = client.post(f"{endpoint}/start-direct")
    assert first.status_code == 200
    old = first.json()["claim_lease_token"]
    assert client.post(f"{endpoint}/start-direct").status_code == 409
    db.execute(
        "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
        ("CLM-1001",),
    )
    db.execute(
        "INSERT INTO claim_resume_leases (claim_id, token, heartbeat_at) "
        "VALUES (?, ?, ?)",
        ("CLM-1001", "expired-resume", "1970-01-01T00:00:00+00:00"),
    )
    recovered = client.post(f"{endpoint}/start-direct")
    assert recovered.status_code == 200
    assert recovered.json()["thread_id"] == first.json()["thread_id"]
    current = recovered.json()["claim_lease_token"]
    assert (
        db.fetch_one(
            "SELECT 1 FROM claim_resume_leases WHERE claim_id = ?", ("CLM-1001",)
        )
        is None
    )
    assert client.post(f"{endpoint}/decision", json=_decision(old)).status_code == 409
    record_calculation(client, "CLM-1001", 100, current)
    assert (
        client.post(f"{endpoint}/decision", json=_decision(current)).status_code == 200
    )


def test_payment_and_audit_event_roll_back_together(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = "/api/claims/CLM-1001"
    token = client.post(f"{endpoint}/start-direct").json()["claim_lease_token"]
    record_calculation(client, "CLM-1001", 100, token)
    assert client.post(f"{endpoint}/decision", json=_decision(token)).status_code == 200
    add = EventRepository.add

    def fail_payment(self: EventRepository, claim_id: str, kind: str, message: str):
        if kind == "payment":
            raise RuntimeError("audit unavailable")
        return add(self, claim_id, kind, message)

    monkeypatch.setattr(EventRepository, "add", fail_payment)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        client.post(
            f"{endpoint}/payment",
            json={"amount": 100, "claim_lease_token": token},
        )
    assert client.get(endpoint).json()["paid_amount"] is None


def test_blocked_payment_does_not_log_after_ownership_changes(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = "/api/claims/CLM-1001"
    token = client.post(f"{endpoint}/start-direct").json()["claim_lease_token"]
    original = ClaimWorkflow._pay

    def lose_ownership(self: ClaimWorkflow, claim_id: str, request: Any):
        try:
            return original(self, claim_id, request)
        except WorkflowError:
            with db.transaction():
                ClaimCoordinator(db).invalidate(claim_id)
            raise

    monkeypatch.setattr(ClaimWorkflow, "_pay", lose_ownership)
    response = client.post(
        f"{endpoint}/payment", json={"amount": 100, "claim_lease_token": token}
    )
    assert response.status_code == 409
    assert (
        db.fetch_one(
            "SELECT 1 FROM events WHERE claim_id = ? AND kind = 'payment_blocked'",
            ("CLM-1001",),
        )
        is None
    )


def test_stale_item_failure_cannot_reopen_completed_revision(
    client: TestClient,
) -> None:
    claim_id = "CLM-1001"
    token = client.post(f"/api/claims/{claim_id}/start-direct").json()[
        "claim_lease_token"
    ]
    claim = client.get(f"/api/claims/{claim_id}").json()
    queued = client.post(
        f"/api/item-memory-tasks/{claim_id}/queue",
        json={
            "fingerprint": screening_fingerprint(claim),
            "claim_lease_token": token,
        },
    )
    assert queued.status_code == 200
    revision = queued.json()["revision"]
    path = f"/api/item-memory-tasks/{claim_id}/{revision}"
    assert client.post(f"{path}/done").status_code == 200
    assert (
        client.post(f"{path}/failed", json={"error": "late failure"}).status_code == 409
    )
    assert client.get("/api/item-memory-tasks").json() == []


def test_stale_dispatch_decision_and_payment_are_fenced(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads: list[dict[str, Any]] = []

    def accept(payload: dict[str, Any]) -> dict[str, bool]:
        payloads.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(invocation, "invoke_agent", accept)

    def dispatch() -> tuple[str, str, str]:
        result = client.post("/api/dispatches", json={"concurrency": 1})
        assert result.status_code == 200, result.text
        run_id = result.json()["run_id"]
        owner = {
            "kind": "dispatch",
            "work_id": run_id,
            "lease_token": payloads[-1]["lease_token"],
        }
        claim_id = client.get(f"/api/runs/{run_id}").json()["todos"][0]["claim_id"]
        started = client.post(f"/api/claims/{claim_id}/start", json=owner)
        assert started.status_code == 200, started.text
        assert (
            client.post(
                f"/api/runs/{run_id}/claims/{claim_id}/start", json=owner
            ).status_code
            == 200
        )
        return run_id, claim_id, started.json()["claim_lease_token"]

    _, claim_id, old = dispatch()
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    _, new_claim_id, current = dispatch()
    assert new_claim_id == claim_id
    endpoint = f"/api/claims/{claim_id}"
    record_calculation(client, claim_id, 100, current)
    assert client.post(f"{endpoint}/decision", json=_decision(old)).status_code == 409
    assert client.get(endpoint).json()["decision"] is None
    for action, payload in (
        ("events", {"kind": "old", "message": "old"}),
        ("error", {"reason": "old"}),
        ("recovery", {"status": "active", "checkpoint_at": "now"}),
    ):
        response = client.post(
            f"{endpoint}/{action}", json={**payload, "claim_lease_token": old}
        )
        assert response.status_code == 409
    assert (
        client.post(f"{endpoint}/decision", json=_decision(current)).status_code == 200
    )
    assert (
        client.post(
            f"{endpoint}/payment", json={"amount": 100, "claim_lease_token": old}
        ).status_code
        == 409
    )
    assert client.get(endpoint).json()["paid_amount"] is None
    assert (
        client.post(
            f"{endpoint}/payment", json={"amount": 100, "claim_lease_token": current}
        ).status_code
        == 200
    )


@pytest.mark.parametrize("approved", [True, False])
def test_handler_review_issues_an_independent_resume_capability(
    app: FastAPI, client: TestClient, approved: bool
) -> None:
    tokens: list[str] = []

    def runner(_claim_id: str, _thread_id: str) -> None:
        context = current_claim.get()
        assert context is not None
        tokens.append(context.token)

    app.state.runner = runner
    claim_id = "CLM-1003"
    endpoint = f"/api/claims/{claim_id}"
    assert client.post(f"{endpoint}/run").status_code == 200
    old = tokens[0]
    record_calculation(client, claim_id, 1250, old)
    original = {**_decision(old), "payout": 1250}
    assert client.post(f"{endpoint}/decision", json=original).status_code == 200
    if approved:
        reviewed = client.post(f"{endpoint}/sign-off", json={"handler_id": "HND-01"})
        assert reviewed.status_code == 200
        assert reviewed.json()["paid_amount"] == 1250
        resumed = client.post(f"{endpoint}/resume-lease")
    else:
        reviewed = client.post(
            f"{endpoint}/reject-sign-off",
            json={"handler_id": "HND-01", "note": "Review this again"},
        )
        assert reviewed.status_code == 200
        resumed = client.post(f"{endpoint}/take", json={"token": "resume-worker"})
    assert resumed.status_code == 200, resumed.text
    current = resumed.json()["claim_lease_token"]
    assert current != old
    for token, status in ((old, 409), (current, 200)):
        response = client.post(
            f"{endpoint}/events",
            json={"kind": "resume", "message": "resumed", "claim_lease_token": token},
        )
        assert response.status_code == status
    if not approved:
        decision = {**_decision(current), "decision": "decline", "payout": 0}
        assert client.post(f"{endpoint}/decision", json=decision).status_code == 200


def test_gateway_payment_contract_carries_claim_capability(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = client.get("/api/agent/openapi.json").json()
    request = schema["paths"]["/api/claims/{claim_id}/payment"]["post"]["requestBody"]
    reference = request["content"]["application/json"]["schema"]["$ref"]
    payment_schema = schema["components"]["schemas"][reference.split("/")[-1]]
    assert "claim_lease_token" in payment_schema["required"]

    calls: list[tuple[str, dict[str, Any]]] = []

    class Bridge:
        def call(self, name: str, arguments: dict[str, Any]) -> str:
            calls.append((name, arguments))
            return ""

    monkeypatch.setenv("UNDERCOVER_GATEWAY_URL", "https://gateway.invalid/mcp")
    route = Route()
    route._bridge = Bridge()  # type: ignore[assignment]
    route.pay("CLM-1001", 100, "claim-capability")
    assert calls == [
        (
            "undercover-app___pay_claim",
            {
                "claim_id": "CLM-1001",
                "amount": 100,
                "claim_lease_token": "claim-capability",
            },
        )
    ]

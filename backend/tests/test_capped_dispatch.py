"""Backend-owned dispatches with an explicit claim cap."""

import pytest
from starlette.testclient import TestClient

from backend import invocation
from backend.database import Database


@pytest.mark.parametrize(("cap", "expected"), [(1, 1), (5, 5), (25, 25), (30, 25)])
def test_capped_dispatch_reserves_only_the_requested_batch(
    client: TestClient,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    cap: int,
    expected: int,
) -> None:
    for index in range(30):
        db.execute(
            "INSERT INTO claims (claim_id, policy_id, customer_id, claim_type, "
            "submitted_on, incident_date, incident_location, summary, story, items, "
            "amount_claimed, documents) SELECT ?, policy_id, customer_id, claim_type, "
            "submitted_on, incident_date, incident_location, summary, story, items, "
            "amount_claimed, documents FROM claims WHERE claim_id = ?",
            (f"TEST-{index}", "CLM-1001"),
        )
    payloads: list[dict[str, object]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: payloads.append(payload) or {"accepted": True},
    )
    response = client.post("/api/dispatches/capped", json={"claim_cap": cap})
    assert response.status_code == 200
    run_id = response.json()["run_id"]
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["claim_cap"] == expected
    assert len(run["todos"]) == expected
    assert run["concurrency"] == 1
    assert payloads[0]["operation"] == "work_run"
    assert payloads[0]["run_id"] == run_id
    owner = {
        "kind": "dispatch",
        "work_id": run_id,
        "lease_token": payloads[0]["lease_token"],
    }
    assert client.post("/api/work/heartbeat", json=owner).status_code == 200
    assert (
        client.post("/api/dispatches/capped", json={"claim_cap": 1}).status_code == 409
    )
    assert len(payloads) == 1


def test_empty_queue_does_not_invoke_agent(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("UPDATE claims SET status = 'paid'")
    monkeypatch.setattr(
        invocation, "invoke_agent", lambda _: pytest.fail("No agent should be invoked")
    )
    response = client.post("/api/dispatches/capped", json={"claim_cap": 5})
    assert response.status_code == 200
    assert response.json() == {"status": "empty", "run_id": None}
    db.execute("UPDATE claims SET status = 'waiting' WHERE claim_id = 'CLM-1001'")
    monkeypatch.setattr(invocation, "invoke_agent", lambda _: {"accepted": True})
    assert (
        client.post("/api/dispatches/capped", json={"claim_cap": 1}).status_code == 200
    )


@pytest.mark.parametrize("body", [{}, {"claim_cap": 0}, {"claim_cap": -1}])
def test_capped_dispatch_requires_positive_cap(
    client: TestClient, body: object
) -> None:
    assert client.post("/api/dispatches/capped", json=body).status_code == 422


def test_original_dispatch_contract_is_unchanged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invocation, "invoke_agent", lambda _: {"accepted": True})
    response = client.post("/api/dispatches", json={"concurrency": 3})
    assert response.status_code == 200
    assert (
        client.get(f"/api/runs/{response.json()['run_id']}").json()["concurrency"] == 3
    )


def test_capped_dispatch_openapi_requires_cap(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"]
    assert schema["CappedDispatchRequest"]["required"] == ["claim_cap"]


def test_snapshot_dispatch_only_schedules_requested_eligible_claims(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads: list[dict[str, object]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: payloads.append(payload) or {"accepted": True},
    )
    db.execute("UPDATE claims SET status = 'paid' WHERE claim_id = 'CLM-1001'")
    response = client.post(
        "/api/dispatches/snapshot-batch",
        json={"claim_ids": ["CLM-1001", "CLM-1002"]},
    )
    assert response.status_code == 200
    run_id = response.json()["run_id"]
    run = client.get(f"/api/runs/{run_id}").json()
    assert [todo["claim_id"] for todo in run["todos"]] == ["CLM-1002"]
    assert payloads[0]["run_id"] == run_id
    owner = {
        "kind": "dispatch",
        "work_id": run_id,
        "lease_token": payloads[0]["lease_token"],
    }
    assert client.post("/api/work/heartbeat", json=owner).status_code == 200


def test_snapshot_dispatch_skips_now_ineligible_claims(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("UPDATE claims SET status = 'paid' WHERE claim_id = 'CLM-1001'")
    monkeypatch.setattr(
        invocation, "invoke_agent", lambda _: pytest.fail("No agent should be invoked")
    )
    response = client.post(
        "/api/dispatches/snapshot-batch", json={"claim_ids": ["CLM-1001"]}
    )
    assert response.json() == {"status": "empty", "run_id": None}


@pytest.mark.parametrize(
    "body", [{}, {"claim_ids": []}, {"claim_ids": ["A", "A"]}, {"claim_ids": [""]}]
)
def test_snapshot_dispatch_requires_valid_claim_ids(
    client: TestClient, body: object
) -> None:
    assert client.post("/api/dispatches/snapshot-batch", json=body).status_code == 422

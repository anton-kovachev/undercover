import json

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from backend.database import Database
from backend.item_memory import ItemMemoryRepository, screening_fingerprint
from backend.tests.claim_helpers import claim_token, start_claim, start_evaluation_claim


def queue(client: TestClient, claim_id: str) -> Response:
    claim = client.get(f"/api/claims/{claim_id}").json()
    return client.post(
        f"/api/item-memory-tasks/{claim_id}/queue",
        json={
            "fingerprint": screening_fingerprint(claim),
            "claim_lease_token": claim_token(client, claim_id),
        },
    )


def test_queue_is_idempotent_and_preserves_a_newer_revision(
    client: TestClient, db: Database
) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    first = queue(client, "CLM-1001")
    assert first.status_code == 200
    snapshot = first.json()
    assert snapshot["customer_id"] == "CUS-3001"
    assert snapshot["revision"] == 1
    assert snapshot["items"]
    assert queue(client, "CLM-1001").json() == snapshot
    db.execute(
        "UPDATE claims SET items = ? WHERE claim_id = ?",
        (
            json.dumps([{"description": "Bag", "category": "luggage", "amount": 30}]),
            "CLM-1001",
        ),
    )
    updated = queue(client, "CLM-1001").json()
    assert updated["revision"] == 2
    assert client.post("/api/item-memory-tasks/CLM-1001/1/done").status_code == 409
    assert client.get("/api/item-memory-tasks").json()[0]["revision"] == 2
    assert client.post("/api/item-memory-tasks/CLM-1001/2/done").status_code == 200
    assert client.get("/api/item-memory-tasks").json() == []
    assert queue(client, "CLM-1001").json()["status"] == "done"


def test_empty_item_changes_are_queued_but_initially_empty_claims_are_not(
    client: TestClient, db: Database
) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    assert start_claim(client, "CLM-1002").status_code == 200
    db.execute("UPDATE claims SET items = '[]' WHERE claim_id = ?", ("CLM-1002",))
    assert queue(client, "CLM-1002").json() is None
    queue(client, "CLM-1001")
    db.execute("UPDATE claims SET items = '[]' WHERE claim_id = ?", ("CLM-1001",))
    task = queue(client, "CLM-1001").json()
    assert task["revision"] == 2
    assert task["items"] == []


@pytest.mark.parametrize("published", [False, True])
def test_reset_fences_old_item_snapshot_and_allows_a_new_one(
    client: TestClient, db: Database, published: bool
) -> None:
    claim_id = "CLM-1001"
    assert start_claim(client, claim_id).status_code == 200
    old = queue(client, claim_id).json()
    if published:
        assert (
            client.post(f"/api/item-memory-tasks/{claim_id}/1/done").status_code == 200
        )
        assert ItemMemoryRepository(db).current(claim_id) is not None
    assert client.post(f"/api/claims/{claim_id}/reset").status_code == 200
    assert ItemMemoryRepository(db).current(claim_id) is None
    assert ItemMemoryRepository(db).pending() == []
    assert client.post(f"/api/item-memory-tasks/{claim_id}/1/done").status_code == 409
    invalidated = ItemMemoryRepository(db).get(claim_id)
    assert invalidated is not None
    assert (
        client.post(
            f"/api/item-memory-tasks/{claim_id}/{invalidated.revision}/done"
        ).status_code
        == 409
    )

    assert start_claim(client, claim_id).status_code == 200
    new = queue(client, claim_id).json()
    assert new["revision"] > old["revision"]
    assert new["status"] == "pending"
    assert client.post(f"/api/item-memory-tasks/{claim_id}/1/done").status_code == 409
    assert (
        client.post(
            f"/api/item-memory-tasks/{claim_id}/{new['revision']}/done"
        ).status_code
        == 200
    )
    assert ItemMemoryRepository(db).current(claim_id) is not None


def test_failed_task_is_invalidated_by_reset(client: TestClient, db: Database) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    queue(client, "CLM-1001")
    response = client.post(
        "/api/item-memory-tasks/CLM-1001/1/failed", json={"error": "unavailable"}
    )
    assert response.status_code == 200
    pending = ItemMemoryRepository(db).pending()
    assert pending[0].last_error == "unavailable"
    assert pending[0].attempts == 1
    assert client.post("/api/claims/CLM-1001/reset").status_code == 200
    saved = ItemMemoryRepository(db).get("CLM-1001")
    assert saved is not None
    assert saved.status == "invalidated"
    assert ItemMemoryRepository(db).pending() == []


def test_bulk_reset_only_invalidates_selected_item_snapshots(
    client: TestClient, db: Database
) -> None:
    for claim_id in ("CLM-1001", "CLM-1002"):
        assert start_claim(client, claim_id).status_code == 200
        assert queue(client, claim_id).status_code == 200
        assert (
            client.post(f"/api/item-memory-tasks/{claim_id}/1/done").status_code == 200
        )

    failed = client.post(
        "/api/claims/reset", json={"claim_ids": ["CLM-1001", "missing"]}
    )
    assert failed.status_code == 404
    assert ItemMemoryRepository(db).current("CLM-1001") is not None

    response = client.post("/api/claims/reset", json={"claim_ids": ["CLM-1001"]})
    assert response.status_code == 200
    assert ItemMemoryRepository(db).current("CLM-1001") is None
    assert ItemMemoryRepository(db).current("CLM-1002") is not None


def test_unknown_claim_and_missing_agent_key_are_rejected(client: TestClient) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    assert (
        client.post(
            "/api/item-memory-tasks/not-found/queue",
            json={
                "fingerprint": "0" * 64,
                "claim_lease_token": claim_token(client, "CLM-1001"),
            },
        ).status_code
        == 404
    )
    assert (
        client.get("/api/item-memory-tasks", headers={"X-API-Key": ""}).status_code
        == 401
    )


def test_changed_claim_cannot_queue_the_previously_screened_snapshot(
    client: TestClient, db: Database
) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    claim = client.get("/api/claims/CLM-1001").json()
    fingerprint = screening_fingerprint(claim)
    db.execute(
        "UPDATE claims SET story = ? WHERE claim_id = ?",
        ("Changed after screening", "CLM-1001"),
    )
    response = client.post(
        "/api/item-memory-tasks/CLM-1001/queue",
        json={
            "fingerprint": fingerprint,
            "claim_lease_token": claim_token(client, "CLM-1001"),
        },
    )
    assert response.status_code == 409
    assert client.get("/api/item-memory-tasks").json() == []


def test_evaluation_copy_cannot_be_queued(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim_id = start_evaluation_claim(client, monkeypatch)
    assert queue(client, claim_id).status_code == 404
    assert client.get("/api/item-memory-tasks").json() == []

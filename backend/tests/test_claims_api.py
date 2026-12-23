from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.database import Database
from backend.evaluations import EvaluationRepository


def test_customer_identities_use_one_query_and_keep_missing_names(db: Database) -> None:
    claims = ClaimRepository(db, EventRepository(db), SourceRepository(db))
    db.execute(
        "UPDATE claims SET customer_id = ? WHERE claim_id = ?",
        ("CUS-3001", "CLM-1002"),
    )
    with patch.object(db, "fetch_all", wraps=db.fetch_all) as fetch_all:
        identities = claims.list_customer_identities()
    assert fetch_all.call_count == 1
    assert identities[0].model_dump() == {
        "claim_id": "CLM-1001",
        "customer_id": "CUS-3001",
        "customer_name": "Maya Patel",
    }
    assert identities[1].customer_name == "Maya Patel"
    db.execute(
        "UPDATE reference SET data = ? WHERE kind = ? AND key = ?",
        ('{"name": ""}', "customers", "CUS-3001"),
    )
    missing_name = claims.customer_identity("CLM-1001")
    assert missing_name is not None
    assert missing_name.customer_name is None
    db.execute(
        "DELETE FROM reference WHERE kind = ? AND key = ?", ("customers", "CUS-3001")
    )
    identity = claims.customer_identity("CLM-1001")
    assert identity is not None
    assert identity.customer_id == "CUS-3001"
    assert identity.customer_name is None
    assert claims.customer_identity("CLM-9999") is None


def test_customer_identities_exclude_evaluation_copies_from_queue(db: Database) -> None:
    claims = ClaimRepository(db, EventRepository(db), SourceRepository(db))
    evaluation = EvaluationRepository(db).create("held_out", 5, True)
    copy_id = evaluation.claims[0].copy_claim_id
    assert claims.customer_identity(copy_id) is not None
    assert copy_id not in {
        identity.claim_id for identity in claims.list_customer_identities()
    }
    assert len(claims.list_customer_identities()) == len(claims.list_summaries())


def test_customer_identity_routes_return_only_identity(
    client: TestClient, db: Database
) -> None:
    expected = {
        "claim_id": "CLM-1001",
        "customer_id": "CUS-3001",
        "customer_name": "Maya Patel",
    }
    queue = client.get("/api/claims/customer-identities")
    assert queue.status_code == 200
    assert queue.json()[0] == expected
    assert len(queue.json()) == len(client.get("/api/claims").json())
    assert client.get("/api/claims/CLM-1001/customer-identity").json() == expected
    assert client.get("/api/claims/CLM-9999/customer-identity").status_code == 404
    db.execute(
        "DELETE FROM reference WHERE kind = ? AND key = ?", ("customers", "CUS-3001")
    )
    assert client.get("/api/claims/CLM-1001/customer-identity").json() == {
        **expected,
        "customer_name": None,
    }


def test_queue_lists_every_claim_as_waiting(client: TestClient) -> None:
    claims = client.get("/api/claims").json()
    assert len(claims) == 26
    assert {claim["status"] for claim in claims} == {"waiting"}
    assert claims[0]["claim_id"] == "CLM-1001"
    assert claims[0]["decision"] is None
    assert claims[0]["amount_claimed"] == 420.0


def test_claim_in_full(client: TestClient) -> None:
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["policy_id"] == "POL-2001"
    assert "Meridian Air" in claim["story"]
    assert [item["category"] for item in claim["items"]] == [
        "accommodation",
        "meals",
        "transport",
    ]
    assert len(claim["documents"]) == 4
    assert claim["decision"] is None
    assert claim["events"] == []


def test_unknown_claim_is_not_found(client: TestClient) -> None:
    response = client.get("/api/claims/CLM-9999")
    assert response.status_code == 404


def test_every_seeded_claim_can_be_read(client: TestClient) -> None:
    for summary in client.get("/api/claims").json():
        assert client.get(f"/api/claims/{summary['claim_id']}").status_code == 200

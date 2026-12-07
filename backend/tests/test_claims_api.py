from fastapi.testclient import TestClient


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

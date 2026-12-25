from backend.tests.claim_helpers import claim_token, start_claim


def test_payout_operation_returns_calculation(client) -> None:
    policy = client.get("/api/policies/POL-2001").json()
    assert start_claim(client, "CLM-1001").status_code == 200
    response = client.post(
        "/api/payout",
        json={
            "claim_id": "CLM-1001",
            "policy_id": policy["policy_id"],
            "benefit": "baggage",
            "lines": [
                {
                    "description": "Suitcase",
                    "amount": 420,
                    "quantity": 1,
                    "kind": "item",
                    "nights": 0,
                    "hours": 0,
                }
            ],
            "paid_by_others": 0,
            "claim_lease_token": claim_token(client, "CLM-1001"),
        },
    )
    assert response.status_code == 200
    assert response.json()["payout"] > 0


def test_payout_operation_rejects_unknown_claim(client) -> None:
    assert start_claim(client, "CLM-1001").status_code == 200
    response = client.post(
        "/api/payout",
        json={
            "claim_id": "CLM-9999",
            "policy_id": "POL-9999",
            "benefit": "baggage",
            "lines": [],
            "paid_by_others": 0,
            "claim_lease_token": claim_token(client, "CLM-1001"),
        },
    )
    assert response.status_code == 404

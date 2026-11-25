def test_payout_operation_returns_calculation(client) -> None:
    policy = client.get("/api/policies/POL-2001").json()
    response = client.post(
        "/api/payout",
        json={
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
        },
    )
    assert response.status_code == 200
    assert response.json()["payout"] > 0


def test_payout_operation_rejects_unknown_policy(client) -> None:
    response = client.post(
        "/api/payout",
        json={
            "policy_id": "POL-9999",
            "benefit": "baggage",
            "lines": [],
            "paid_by_others": 0,
        },
    )
    assert response.status_code == 404

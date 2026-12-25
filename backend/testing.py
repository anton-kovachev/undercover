from fastapi.testclient import TestClient


def record_calculation(
    client: TestClient, claim_id: str, payout: float, claim_lease_token: str = ""
) -> None:
    """Record the calculation a decision needs: an expense that pays out `payout`."""  # noqa: E501
    claim = client.get(f"/api/claims/{claim_id}").json()
    policy = client.get(f"/api/policies/{claim['policy_id']}").json()
    deductible = policy["plan"]["deductible"]
    response = client.post(
        "/api/payout",
        json={
            "claim_id": claim_id,
            "policy_id": claim["policy_id"],
            "benefit": "emergency_medical",
            "lines": [
                {
                    "description": "Expense",
                    "amount": round(payout + deductible, 2),
                    "quantity": 1,
                    "kind": "expense",
                    "nights": 0,
                    "hours": 0,
                }
            ],
            "paid_by_others": 0,
            "claim_lease_token": claim_lease_token,
        },
    )
    response.raise_for_status()

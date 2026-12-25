from collections import Counter

from fastapi.testclient import TestClient

from backend.testing import record_calculation
from backend.tests.claim_helpers import claim_token, owned, start_claim

LIMIT = 1000


def test_the_whole_queue_goes_through_the_workflow(client: TestClient) -> None:
    claims = client.get("/api/claims").json()
    for claim in claims:
        base = f"/api/claims/{claim['claim_id']}"
        assert start_claim(client, claim["claim_id"]).status_code == 200
        approved = claim["amount_claimed"] > 0 and claim["claim_id"] != "CLM-1002"
        body = {
            "decision": "approve" if approved else "refer",
            "payout": claim["amount_claimed"] if approved else 0,
            "reason": "Checked against the wording.",
            "policy_section": "Section 1",
            "decided_by": "UnderCover Agent v1",
        }
        if approved:
            record_calculation(
                client,
                claim["claim_id"],
                body["payout"],
                claim_token(client, claim["claim_id"]),
            )
        client.post(f"{base}/decision", json=owned(client, claim["claim_id"], body))

    queue = client.get("/api/claims").json()
    counts = Counter(claim["status"] for claim in queue)
    needing_sign_off = [c for c in queue if c["status"] == "waiting_for_sign_off"]
    assert counts["waiting"] == 0
    assert counts["in_progress"] == 0
    assert all(c["payout"] > LIMIT for c in needing_sign_off)

    for claim in needing_sign_off:
        base = f"/api/claims/{claim['claim_id']}"
        assert (
            client.post(
                f"{base}/payment",
                json=owned(client, claim["claim_id"], {"amount": claim["payout"]}),
            ).status_code
            == 403
        )
        assert (
            client.post(f"{base}/sign-off", json={"handler_id": "HND-01"}).status_code
            == 200
        )
        assert client.get(base).json()["paid_amount"] == claim["payout"]

    final = client.get("/api/claims").json()
    assert {claim["status"] for claim in final} == {"decided"}

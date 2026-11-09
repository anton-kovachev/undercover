from typing import Any

from fastapi.testclient import TestClient

PERSONAL_FIELDS = {"email", "phone", "date_of_birth", "address", "name"}


def full_claims(client: TestClient) -> list[dict[str, Any]]:
    return [
        client.get(f"/api/claims/{summary['claim_id']}").json()
        for summary in client.get("/api/claims").json()
    ]


def test_policy_comes_with_its_plan(client: TestClient) -> None:
    policy = client.get("/api/policies/POL-2001").json()
    assert policy["plan"]["plan"] == "premium"
    assert policy["plan"]["trip_delay_waiting_hours"] == 6
    assert policy["add_ons"] == []
    assert policy["trip"]["destination"] == "Rome, Italy"


def test_policy_resolves_add_ons(client: TestClient) -> None:
    policies = [
        client.get(f"/api/policies/{claim['policy_id']}").json()
        for claim in full_claims(client)
    ]
    with_add_ons = [policy for policy in policies if policy["add_ons"]]
    assert with_add_ons
    assert all(add_on["name"] for p in with_add_ons for add_on in p["add_ons"])


def test_unknown_policy_is_not_found(client: TestClient) -> None:
    assert client.get("/api/policies/POL-0").status_code == 404


def test_claim_history_has_no_personal_data(client: TestClient) -> None:
    history = client.get("/api/customers/CUS-3001/claim-history").json()
    assert history[0]["claim_id"] == "CLM-0412"
    assert history[0]["amount_paid"] == 140.0
    assert PERSONAL_FIELDS.isdisjoint(history[0])


def test_claim_history_can_be_empty(client: TestClient) -> None:
    histories = [
        client.get(f"/api/customers/{claim['customer_id']}/claim-history").json()
        for claim in full_claims(client)
    ]
    assert [] in histories


def test_unknown_customer_is_not_found(client: TestClient) -> None:
    assert client.get("/api/customers/CUS-0/claim-history").status_code == 404


def test_policy_wording(client: TestClient) -> None:
    text = client.get("/api/policy-wording").json()["text"]
    assert text.startswith("# UnderCover Travel Insurance: Policy Wording")


def test_instructions(client: TestClient) -> None:
    assert client.get("/api/instructions").json()["text"]


def test_handlers(client: TestClient) -> None:
    handlers = client.get("/api/handlers").json()
    assert [handler["handler_id"] for handler in handlers] == [
        "HND-01",
        "HND-02",
        "HND-03",
    ]
    assert handlers[0]["name"] == "Dana Whitfield"


def test_approval_limit(client: TestClient) -> None:
    assert client.get("/api/approval-limit").json() == {"limit": 1000.0}

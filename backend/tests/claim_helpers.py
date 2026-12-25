"""Helpers for exercising claim APIs with backend-issued worker capabilities."""

from typing import Any
from weakref import WeakKeyDictionary

import pytest
from fastapi.testclient import TestClient

from backend import invocation

_tokens: WeakKeyDictionary[TestClient, dict[str, str]] = WeakKeyDictionary()


def start_claim(client: TestClient, claim_id: str) -> Any:  # noqa: ANN401
    """Start a direct worker and retain only the capability returned by the API."""
    response = client.post(f"/api/claims/{claim_id}/start-direct")
    if response.status_code == 200:
        _tokens.setdefault(client, {})[claim_id] = response.json()["claim_lease_token"]
    return response


def claim_token(client: TestClient, claim_id: str) -> str:
    """Return a capability acquired through start_claim."""
    return _tokens[client][claim_id]


def start_evaluation_claim(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
    """Create an evaluation and start one copy under its real global lease."""
    deliveries: list[dict[str, Any]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: deliveries.append(payload) or {"accepted": True},
    )
    response = client.post(
        "/api/evaluations/run",
        json={"set_label": "held_out", "tiny": True, "concurrency": 1},
    )
    assert response.status_code == 200
    evaluation_id = response.json()["evaluation_id"]
    evaluation = client.get(f"/api/evaluations/{evaluation_id}").json()
    claim_id = evaluation["claims"][0]["copy_claim_id"]
    started = client.post(
        f"/api/claims/{claim_id}/start",
        json={
            "kind": "evaluation",
            "work_id": evaluation_id,
            "lease_token": deliveries[0]["lease_token"],
        },
    )
    assert started.status_code == 200
    _tokens.setdefault(client, {})[claim_id] = started.json()["claim_lease_token"]
    return str(claim_id)


def owned(client: TestClient, claim_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Attach the current worker capability to a claim mutation."""
    return {**body, "claim_lease_token": claim_token(client, claim_id)}

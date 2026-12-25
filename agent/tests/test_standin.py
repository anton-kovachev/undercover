"""Tests for the end-to-end stand-in agent service."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent import standin

CLAIM = "CLM-1003"
HANDLER = "HND-01"


class _NonClosingClient:
    """Wraps the shared test client so the service's `close()` call is a no-op."""

    def __init__(self, client: TestClient) -> None:
        self._client = client

    def __getattr__(self, name: str) -> object:
        return getattr(self._client, name)

    def close(self) -> None:
        """Ignore closing: the test client is reused across both calls."""


def test_an_over_limit_claim_waits_then_pays_once_approved(
    durable_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stand-in dispatches without blocking, then pays once signed off."""
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(
        standin, "backend_client", lambda: _NonClosingClient(durable_client)
    )
    thread_id = "standin-approve-test"

    app: Any = durable_client.app
    app.state.db.execute(
        "UPDATE claims SET amount_claimed = ? WHERE claim_id = ?", (1500, CLAIM)
    )

    started = durable_client.post(f"/api/claims/{CLAIM}/start-direct")
    assert started.status_code == 200
    result = standin.run(
        standin.RunRequest(
            claim_id=CLAIM,
            thread_id=thread_id,
            claim_lease_token=started.json()["claim_lease_token"],
        )
    )
    assert result == {"result": "Waiting for handler sign-off."}
    assert durable_client.get(f"/api/claims/{CLAIM}").json()["status"] == (
        "waiting_for_sign_off"
    )

    signed = durable_client.post(
        f"/api/claims/{CLAIM}/sign-off", json={"handler_id": HANDLER}
    )
    assert signed.status_code == 200
    assert signed.json()["status"] == "decided"

    resumed = standin.resume(
        standin.ResumeRequest(
            claim_id=CLAIM, thread_id=thread_id, status="approved", handler_id=HANDLER
        )
    )
    assert resumed == {"result": "The claim was approved and paid."}
    claim = durable_client.get(f"/api/claims/{CLAIM}").json()
    assert claim["status"] == "decided"
    assert claim["paid_amount"] == 1450


def test_a_rejected_sign_off_goes_back_to_waiting_rather_than_paying(
    durable_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejection must send the claim back for sign-off, not pay it."""
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(
        standin, "backend_client", lambda: _NonClosingClient(durable_client)
    )
    thread_id = "standin-reject-test"

    app: Any = durable_client.app
    app.state.db.execute(
        "UPDATE claims SET amount_claimed = ? WHERE claim_id = ?", (1500, CLAIM)
    )

    started = durable_client.post(f"/api/claims/{CLAIM}/start-direct")
    assert started.status_code == 200
    standin.run(
        standin.RunRequest(
            claim_id=CLAIM,
            thread_id=thread_id,
            claim_lease_token=started.json()["claim_lease_token"],
        )
    )
    rejected = durable_client.post(
        f"/api/claims/{CLAIM}/reject-sign-off",
        json={"handler_id": HANDLER, "note": "Please check the policy limit."},
    )
    assert rejected.status_code == 200
    assert rejected.json()["sign_off_note"] == "Please check the policy limit."

    resumed = standin.resume(
        standin.ResumeRequest(
            claim_id=CLAIM,
            thread_id=thread_id,
            status="rejected",
            handler_id=HANDLER,
            rejection_note="Please check the policy limit.",
        )
    )
    assert resumed == {"result": "Waiting for handler sign-off."}
    claim = durable_client.get(f"/api/claims/{CLAIM}").json()
    assert claim["status"] == "waiting_for_sign_off"
    assert claim["paid_amount"] is None

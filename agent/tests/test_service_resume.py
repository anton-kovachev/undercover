"""Idempotency tests for the standalone service's `/resume` endpoint."""

from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import service
from agent.api import BackendApi
from agent.graph import run_durable
from agent.tests.test_graph import GraphStub, decision_message

CLAIM = "CLM-1003"
THREAD = "service-resume-test"


class _NonClosingClient:
    """Wraps the shared test client so the service's `close()` call is a no-op."""

    def __init__(self, client: TestClient) -> None:
        self._client = client

    def __getattr__(self, name: str) -> object:
        return getattr(self._client, name)

    def close(self) -> None:
        """Ignore closing: the test client is reused across both resume calls."""


def test_replaying_resume_after_sign_off_does_not_pay_twice(
    durable_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A duplicated `/resume` delivery (e.g. a retried webhook) must be a no-op."""
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", durable_client))
    api.start_claim(CLAIM)

    first_run = run_durable(
        api,
        CLAIM,
        THREAD,
        GraphStub(messages=iter([decision_message(CLAIM, 1250)])),
    )
    assert first_run == "Waiting for handler sign-off."
    assert (
        durable_client.post(
            f"/api/claims/{CLAIM}/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )

    wrapped = _NonClosingClient(durable_client)
    monkeypatch.setattr(service, "backend_client", lambda: wrapped)
    models = iter(
        [
            GraphStub(messages=iter([])),
            GraphStub(messages=iter([])),
        ]
    )
    monkeypatch.setattr(service, "current_model", lambda: next(models))

    request = service.ResumeRequest(
        claim_id=CLAIM, thread_id=THREAD, status="approved", handler_id="HND-01"
    )
    first = service.resume(request)
    assert first == {"result": "The claim was approved and paid."}
    assert durable_client.get(f"/api/claims/{CLAIM}").json()["paid_amount"] == 1250

    second = service.resume(request)
    assert second == {"result": "The claim was approved and paid."}
    claim = durable_client.get(f"/api/claims/{CLAIM}").json()
    assert claim["paid_amount"] == 1250

"""Idempotency tests for the standalone service's `/resume` endpoint."""

from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import service
from agent.api import BackendApi, BackendError
from agent.graph import run_durable
from agent.tests.helpers import start_direct_claim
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
    api = start_direct_claim(api, CLAIM)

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
    monkeypatch.setattr(service, "screening_model", lambda: None)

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


def test_resume_claim_uses_saved_answer_and_refuses_unpaused_claim(
    durable_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", durable_client))
    api = start_direct_claim(api, CLAIM)
    thread = str(api.get_claim(CLAIM)["thread_id"])
    run_durable(
        api,
        CLAIM,
        thread,
        GraphStub(messages=iter([decision_message(CLAIM, 1250)])),
    )
    assert (
        durable_client.post(
            f"/api/claims/{CLAIM}/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )
    monkeypatch.setattr(
        service, "backend_client", lambda: _NonClosingClient(durable_client)
    )
    monkeypatch.setattr(service, "current_model", lambda: GraphStub(messages=iter([])))
    monkeypatch.setattr(service, "screening_model", lambda: None)
    submitted: list[tuple[service.ResumeRequest, str | None, str | None]] = []
    monkeypatch.setattr(
        service._resume_pool,
        "submit",
        lambda _fn, request, token, capability: submitted.append(
            (request, token, capability)
        ),
    )
    assert service.resume_claim(service.ClaimResumeRequest(claim_id=CLAIM)) == {
        "status": "accepted"
    }
    resume_request, token, capability = submitted[0]
    assert resume_request.status == "approved"
    assert resume_request.handler_id == "HND-01"
    assert resume_request.thread_id == thread
    assert token is None
    assert capability
    with pytest.raises(service.HTTPException, match="already being resumed"):
        service.resume_claim(service.ClaimResumeRequest(claim_id=CLAIM))
    service._resuming_claims.discard(CLAIM)
    with pytest.raises(service.HTTPException, match="no saved handler answer"):
        service.resume_claim(service.ClaimResumeRequest(claim_id="CLM-1001"))
    api.release_claim_capability(CLAIM, capability)
    service.resume(resume_request)
    with pytest.raises(service.HTTPException, match="not paused"):
        service.resume_claim(service.ClaimResumeRequest(claim_id=CLAIM))


def test_release_failure_diagnostic_keeps_status_without_error_detail() -> None:
    assert (
        service._release_failure_context(BackendError(403, "lease-secret"))
        == "backend HTTP 403"
    )
    assert (
        service._release_failure_context(RuntimeError("private response"))
        == "RuntimeError"
    )

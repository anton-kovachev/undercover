from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agent.api import BackendApi
from agent.graph import DispatchControlError, run_durable


class GraphStub(GenericFakeChatModel):
    """A model that returns one decision tool call."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "GraphStub":
        return self


def decision_message(claim_id: str, payout: float) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "submit_decision",
                "args": {
                    "claim_id": claim_id,
                    "decision": "approve",
                    "payout": payout,
                    "reason": "Covered by the policy.",
                    "policy_section": "Section 1",
                },
                "id": "decision-1",
            }
        ],
    )


def test_graph_interrupts_and_resumes_for_sign_off(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api.start_claim("CLM-1003")
    first = run_durable(
        api,
        "CLM-1003",
        "graph-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
    )
    assert first == "Waiting for handler sign-off."
    assert (
        client.post(
            "/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )
    result = run_durable(
        api,
        "CLM-1003",
        "graph-test",
        GraphStub(messages=iter([])),
        {"status": "approved", "handler": "HND-01"},
    )
    assert result == "The claim was approved and paid."
    assert client.get("/api/claims/CLM-1003").json()["paid_amount"] == 1250


def test_graph_control_interrupts_a_running_claim_without_marking_it_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api.start_claim("CLM-1001")

    def pause() -> None:
        raise DispatchControlError("paused")

    with pytest.raises(DispatchControlError, match="paused"):
        run_durable(
            api,
            "CLM-1001",
            "graph-control-test",
            GraphStub(messages=iter([])),
            control=pause,
        )

    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "in_progress"
    assert claim["error_reason"] is None


def test_rejected_sign_off_resumes_review_and_pays_revised_decision(
    durable_client: TestClient, monkeypatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", durable_client))
    api.start_claim("CLM-1003")
    first = run_durable(
        api,
        "CLM-1003",
        "graph-rejection-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
    )
    assert first == "Waiting for handler sign-off."

    rejected = durable_client.post(
        "/api/claims/CLM-1003/reject-sign-off",
        json={"handler_id": "HND-01", "note": "Use the documented hotel limit."},
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "in_progress"
    assert rejected.json()["decision"] is None

    result = run_durable(
        api,
        "CLM-1003",
        "graph-rejection-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 900)])),
        {
            "status": "rejected",
            "handler": "HND-01",
            "rejection_note": "Use the documented hotel limit.",
        },
    )
    assert result == "The claim was approved and paid."
    claim = durable_client.get("/api/claims/CLM-1003").json()
    assert claim["decision"] == "approve"
    assert claim["payout"] == 900
    assert claim["paid_amount"] == 900
    assert claim["sign_off_note"] == "Use the documented hotel limit."

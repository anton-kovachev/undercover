from collections.abc import Callable
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agent import graph as graph_module
from agent.api import BackendApi
from agent.context import Route, ToolRefusal
from agent.graph import DispatchControlError, run_durable
from agent.tests.helpers import (
    start_direct_claim,
    take_sent_back_claim,
    take_signed_off_claim,
)


class GraphStub(GenericFakeChatModel):
    """A model that returns one decision tool call."""

    def bind_tools(self, tools: Any, **kwargs: Any) -> "GraphStub":
        return self


def decision_message(
    claim_id: str, payout: float, decision: str = "approve"
) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "submit_decision",
                "args": {
                    "claim_id": claim_id,
                    "decision": decision,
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
    api = start_direct_claim(api, "CLM-1003")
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
    api = take_signed_off_claim(api, "CLM-1003")
    monkeypatch.setattr(
        api,
        "pay_claim",
        lambda *_args, **_kwargs: pytest.fail("resume must not pay again"),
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
    api = start_direct_claim(api, "CLM-1001")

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
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")
    saved_memory: list[str] = []

    class MemoryStub:
        def save(
            self,
            customer_id: str,
            claim_id: str,
            text: str,
            task_id: str,
            *,
            before_write: Callable[[], None] | None = None,
        ) -> None:
            del customer_id, claim_id, task_id
            if before_write is not None:
                before_write()
            saved_memory.append(text)

    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: MemoryStub())
    api = BackendApi(cast("httpx.Client", durable_client))
    api = start_direct_claim(api, "CLM-1003")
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
    assert rejected.json()["status"] == "sent_back"
    assert rejected.json()["decision"] is None
    api = take_sent_back_claim(api, "CLM-1003", "graph-test")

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
    assert len(saved_memory) == 1
    assert "900" in saved_memory[0]
    assert claim["decision_history"][0]["note"] == "Use the documented hotel limit."
    assert claim["sign_off_note"] is None


def test_repeated_send_backs_keep_history_and_reset_model_allowance(
    durable_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    prompts: list[str] = []
    invoke = GraphStub.invoke

    def capture(self: GraphStub, messages: Any, *args: Any, **kwargs: Any) -> Any:
        prompts.append(str(messages[0].content))
        return invoke(self, messages, *args, **kwargs)

    monkeypatch.setattr(GraphStub, "invoke", capture)
    api = BackendApi(cast("httpx.Client", durable_client))
    claim_id = "CLM-1003"
    thread_id = "graph-repeated-review"
    api = start_direct_claim(api, claim_id)
    assert (
        run_durable(
            api,
            claim_id,
            thread_id,
            GraphStub(messages=iter([decision_message(claim_id, 1250)])),
        )
        == "Waiting for handler sign-off."
    )
    monkeypatch.setattr(graph_module, "MODEL_CALL_LIMIT", 1)

    for index, payout in enumerate((1300, 900), start=1):
        note = f"Review {index}"
        response = durable_client.post(
            f"/api/claims/{claim_id}/reject-sign-off",
            json={"handler_id": "HND-01", "note": note},
        )
        assert response.status_code == 200
        api = take_sent_back_claim(api, claim_id, f"lease-{index}")
        result = run_durable(
            api,
            claim_id,
            thread_id,
            GraphStub(messages=iter([decision_message(claim_id, payout)])),
            {"status": "rejected", "handler": "HND-01", "rejection_note": note},
        )
        assert result == (
            "Waiting for handler sign-off."
            if index == 1
            else "The claim was approved and paid."
        )

    claim = durable_client.get(f"/api/claims/{claim_id}").json()
    assert [entry["payout"] for entry in claim["decision_history"]] == [1250, 1300]
    assert [entry["note"] for entry in claim["decision_history"]] == [
        "Review 1",
        "Review 2",
    ]
    assert claim["paid_amount"] == 900
    assert "Review 1" in prompts[1]
    assert "Dana Whitfield" in prompts[1]
    assert "policy wording" in prompts[1]
    assert "claims manual" in prompts[1]
    assert "Refer the claim" in prompts[1]
    assert "Review 2" in prompts[2]


class TraceStub:
    """Records every trace started, so tests can check trace continuity."""

    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.events: list[tuple[str, str, str]] = []
        self.closed: list[tuple[str, str, Any]] = []

    def start(
        self,
        claim_id: str,
        thread_id: str,
        run_id: Any,
        evaluation_id: Any,
        round_id: Any = None,
    ):
        del run_id, evaluation_id, round_id
        self.started.append((claim_id, thread_id))
        return _RecordedTrace(self, claim_id, thread_id)


class _RecordedTrace:
    def __init__(self, stub: TraceStub, claim_id: str, thread_id: str) -> None:
        self._stub = stub
        self._claim_id = claim_id
        self._thread_id = thread_id

    def event(self, name: str, output: Any) -> None:
        del output
        self._stub.events.append((self._claim_id, self._thread_id, name))

    def close(self, output: Any = None, error: Exception | None = None) -> None:
        del error
        self._stub.closed.append((self._claim_id, self._thread_id, output))


def test_one_trace_spans_an_interrupt_and_its_resume(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    stub = TraceStub()
    monkeypatch.setattr(graph_module, "start_trace", stub.start)
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1003")

    run_durable(
        api,
        "CLM-1003",
        "graph-trace-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
    )
    client.post("/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"})
    api = take_signed_off_claim(api, "CLM-1003")
    run_durable(
        api,
        "CLM-1003",
        "graph-trace-test",
        GraphStub(messages=iter([])),
        {"status": "approved", "handler": "HND-01"},
    )

    assert stub.started == [
        ("CLM-1003", "graph-trace-test"),
        ("CLM-1003", "graph-trace-test"),
    ]
    assert len(stub.closed) == 2


def test_paid_interrupted_claim_finishes_pending_memory_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")
    saved: list[tuple[str, str, str]] = []

    class MemoryStub:
        def save(
            self,
            customer_id: str,
            claim_id: str,
            text: str,
            task_id: str,
            *,
            before_write: Callable[[], None] | None = None,
        ) -> None:
            del task_id
            if before_write is not None:
                before_write()
            saved.append((customer_id, claim_id, text))

    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: MemoryStub())
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1003")
    run_durable(
        api,
        "CLM-1003",
        "paid-memory-resume-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
    )
    assert saved == []
    assert api.memory_tasks() == []
    assert (
        client.post(
            "/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )
    api = take_signed_off_claim(api, "CLM-1003")
    assert len(api.memory_tasks()) == 1
    answer: dict[str, object] = {"status": "approved", "handler": "HND-01"}
    for _ in range(2):
        assert (
            run_durable(
                api,
                "CLM-1003",
                "paid-memory-resume-test",
                GraphStub(messages=iter([])),
                answer,
            )
            == "The claim was approved and paid."
        )
    assert len(saved) == 1
    assert saved[0][1] == "CLM-1003"
    assert api.memory_tasks() == []


def test_graph_declines_a_claim_without_interrupting_or_paying(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")

    result = run_durable(
        api,
        "CLM-1001",
        "graph-decline-test",
        GraphStub(messages=iter([decision_message("CLM-1001", 0, decision="decline")])),
    )

    assert result == "Decision recorded. The claim is now decided."
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["decision"] == "decline"
    assert claim["paid_amount"] is None


def test_evaluation_approval_finishes_without_sign_off_or_payment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1003")
    result = run_durable(
        api,
        "CLM-1003",
        "evaluation-approval-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
        evaluation_id="EVAL-1",
    )
    assert result != "Waiting for handler sign-off."
    assert api.get_claim("CLM-1003")["paid_amount"] is None


def test_graph_refers_a_claim_without_interrupting_or_paying(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")

    result = run_durable(
        api,
        "CLM-1001",
        "graph-refer-test",
        GraphStub(messages=iter([decision_message("CLM-1001", 0, decision="refer")])),
    )

    assert result == "Decision recorded. The claim is now decided."
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "decided"
    assert claim["decision"] == "refer"
    assert claim["paid_amount"] is None


def test_restart_after_the_decision_node_pays_exactly_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate a process restart right after the decision is recorded.

    LangGraph checkpoints state after each node, so a run_durable call that
    is killed between the agent node (which recorded the decision) and the
    pay node resumes straight into "pay" rather than replaying the decision.
    """
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")

    killed_after_decision = {"seen": 0, "done": False}

    def kill_once() -> None:
        if killed_after_decision["done"]:
            return
        claim = api.get_claim("CLM-1001")
        if claim["decision"] is None:
            return
        killed_after_decision["seen"] += 1
        # Raise on the pay node's own control() call, not the router right
        # after the decision is recorded - LangGraph does not propagate
        # exceptions raised from conditional-edge router functions the same
        # way it does from node bodies.
        if killed_after_decision["seen"] >= 2:
            killed_after_decision["done"] = True
            raise DispatchControlError("paused")

    with pytest.raises(DispatchControlError):
        run_durable(
            api,
            "CLM-1001",
            "graph-restart-test",
            GraphStub(messages=iter([decision_message("CLM-1001", 350)])),
            control=kill_once,
        )

    claim = api.get_claim("CLM-1001")
    assert claim["decision"] == "approve"
    assert claim["paid_amount"] is None

    result = run_durable(
        api,
        "CLM-1001",
        "graph-restart-test",
        GraphStub(messages=iter([])),
    )

    assert result == "The claim was approved and paid."
    claim = api.get_claim("CLM-1001")
    assert claim["paid_amount"] == 350


def test_resuming_an_already_paid_thread_does_not_pay_twice(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retried worker call against an already-finished thread is a no-op."""
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")

    run_durable(
        api,
        "CLM-1001",
        "graph-duplicate-test",
        GraphStub(messages=iter([decision_message("CLM-1001", 350)])),
    )
    first = api.get_claim("CLM-1001")
    assert first["paid_amount"] == 350

    result = run_durable(
        api,
        "CLM-1001",
        "graph-duplicate-test",
        GraphStub(messages=iter([decision_message("CLM-1001", 350)])),
    )

    assert result == "The claim was approved and paid."
    second = api.get_claim("CLM-1001")
    assert second["paid_amount"] == 350


def test_restart_right_before_the_sign_off_interrupt_resumes_into_approval(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate a process restart right as a claim reaches sign-off.

    The decision tool call already marks the claim waiting_for_sign_off
    before the approval node itself runs, so killing the process there must
    not lose the decision, double-record it, or skip straight past sign-off
    on restart.
    """
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1003")

    killed = {"seen": 0, "done": False}

    def kill_at_sign_off() -> None:
        if killed["done"]:
            return
        claim = api.get_claim("CLM-1003")
        if claim["status"] != "waiting_for_sign_off":
            return
        killed["seen"] += 1
        # The after_tools router also observes waiting_for_sign_off before
        # the approval node's own control() call runs; raising from a router
        # breaks exception propagation (see the restart test above), so wait
        # for the node body's turn.
        if killed["seen"] >= 2:
            killed["done"] = True
            raise DispatchControlError("paused")

    with pytest.raises(DispatchControlError):
        run_durable(
            api,
            "CLM-1003",
            "graph-sign-off-restart-test",
            GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
            control=kill_at_sign_off,
        )

    claim = api.get_claim("CLM-1003")
    assert claim["status"] == "waiting_for_sign_off"
    assert claim["decision"] == "approve"
    assert claim["paid_amount"] is None

    assert (
        client.post(
            "/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )
    api = take_signed_off_claim(api, "CLM-1003")
    result = run_durable(
        api,
        "CLM-1003",
        "graph-sign-off-restart-test",
        GraphStub(messages=iter([])),
        {"status": "approved", "handler": "HND-01"},
    )

    assert result == "The claim was approved and paid."
    paid = api.get_claim("CLM-1003")
    assert paid["paid_amount"] == 1250


def test_restart_right_after_sign_off_is_resumed_pays_exactly_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate a process restart during the resume that follows sign-off.

    A handler's approval can be recorded and the worker can still die before
    the pay node runs; the next resume must pay exactly once rather than
    re-running approval or paying twice.
    """
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1003")
    first = run_durable(
        api,
        "CLM-1003",
        "graph-resume-restart-test",
        GraphStub(messages=iter([decision_message("CLM-1003", 1250)])),
    )
    assert first == "Waiting for handler sign-off."
    assert (
        client.post(
            "/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 200
    )
    api = take_signed_off_claim(api, "CLM-1003")

    calls = {"seen": 0}

    def kill_before_payment() -> None:
        # The resumed invoke re-enters the approval node (control call #1)
        # before after_approval routes straight to pay (control call #2),
        # since after_approval itself never calls control().
        calls["seen"] += 1
        if calls["seen"] >= 2:
            raise DispatchControlError("paused")

    run_durable(
        api,
        "CLM-1003",
        "graph-resume-restart-test",
        GraphStub(messages=iter([])),
        {"status": "approved", "handler": "HND-01"},
        control=kill_before_payment,
    )

    claim = api.get_claim("CLM-1003")
    assert claim["decision"] == "approve"
    assert claim["paid_amount"] == 1250

    result = run_durable(
        api,
        "CLM-1003",
        "graph-resume-restart-test",
        GraphStub(messages=iter([])),
    )

    assert result == "The claim was approved and paid."
    paid = api.get_claim("CLM-1003")
    assert paid["paid_amount"] == 1250


def test_a_gateway_refused_payment_is_held_for_a_handler(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setenv("UNDERCOVER_GATEWAY_URL", "http://gateway.invalid/mcp")

    def refuse(_: Route, claim_id: str, amount: float, claim_token: str) -> None:
        assert claim_id == "CLM-1001"
        assert claim_token
        raise ToolRefusal("pay_claim", "Tool Execution Denied: over the limit")

    monkeypatch.setattr(Route, "pay", refuse)
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    result = run_durable(
        api,
        "CLM-1001",
        "gateway-hold",
        GraphStub(messages=iter([decision_message("CLM-1001", 350)])),
    )
    assert result == "Waiting for handler sign-off."
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "waiting_for_sign_off"
    assert claim["hold_source"] == "gateway"
    assert claim["paid_amount"] is None
    assert "gateway_refusal" in [event["kind"] for event in claim["events"]]

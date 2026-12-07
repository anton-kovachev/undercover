"""Tests for the capped queue coordinator's durable worker path."""

from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel

from agent import queue
from agent.api import BackendApi


def test_work_claim_runs_the_claim_through_the_durable_claim_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default worker calls agent.graph.run_durable, not the legacy agent."""
    calls: list[tuple[str, str]] = []

    def fake_run_durable(
        api: BackendApi, claim_id: str, thread_id: str, llm: BaseChatModel
    ) -> str:
        del api, llm
        calls.append((claim_id, thread_id))
        return "done"

    monkeypatch.setattr(queue, "run_durable", fake_run_durable)
    llm = cast(BaseChatModel, object())
    api = cast(BackendApi, object())

    reply = queue._work_claim(api, "CLM-1", "RUN-1-CLM-1", llm)

    assert reply == "done"
    assert calls == [("CLM-1", "RUN-1-CLM-1")]


def test_work_queue_drives_the_default_worker_through_the_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end, a capped run calls run_durable once per claim it processes."""
    calls: list[str] = []

    def fake_run_durable(
        api: BackendApi, claim_id: str, thread_id: str, llm: BaseChatModel
    ) -> str:
        del api, thread_id, llm
        calls.append(claim_id)
        return "done"

    monkeypatch.setattr(queue, "run_durable", fake_run_durable)

    class FakeHttpApi:
        def start_queue_run(self, claim_cap: int) -> dict[str, Any]:
            claims = [{"claim_id": "CLM-1"}][:claim_cap]
            return {"run_id": "RUN-1", "todos": claims}

        def start_run_claim(self, run_id: str, claim_id: str) -> None:
            del run_id, claim_id

        def get_claim(self, claim_id: str) -> dict[str, Any]:
            del claim_id
            return {
                "status": "in_progress",
                "thread_id": "persisted-thread",
                "decision": "approved",
                "payout": 100.0,
            }

        def start_claim(self, claim_id: str) -> dict[str, Any]:
            del claim_id
            return {"thread_id": "new-persisted-thread"}

        def complete_run_claim(self, run_id: str, claim_id: str, summary: str) -> None:
            del run_id, claim_id, summary

        def complete_queue_run(self, run_id: str, summary: str) -> None:
            del run_id, summary

    monkeypatch.setattr(queue, "BackendApi", lambda client: FakeHttpApi())

    summary = queue.work_queue(
        1,
        llm_factory=lambda: cast(BaseChatModel, object()),
        client=cast(Any, object()),
    )

    assert calls == ["CLM-1"]
    assert "Worked 1 claims" in summary

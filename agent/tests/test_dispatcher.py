"""Tests for bounded, model-free claim dispatch."""

import threading
import time
from typing import Any, cast

from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi
from agent.dispatcher import build_dispatcher


class FakeApi:
    """Small backend stand-in for dispatcher tests."""

    def __init__(self) -> None:
        self.claims = [
            {"claim_id": f"CLM-{index}", "status": "waiting", "thread_id": None}
            for index in range(5)
        ]

    def list_available_claims(self) -> list[dict[str, Any]]:
        return self.claims

    def get_queue_run(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "todos": self.claims}

    def start_claim(self, claim_id: str) -> None:
        del claim_id

    def start_run_claim(self, run_id: str, claim_id: str) -> None:
        del run_id, claim_id

    def complete_run_claim(self, run_id: str, claim_id: str, summary: str) -> None:
        del run_id, claim_id, summary

    def retry_run_claim(self, run_id: str, claim_id: str, reason: str) -> None:
        raise AssertionError(f"unexpected retry for {run_id}/{claim_id}: {reason}")


def test_dispatcher_respects_max_concurrency() -> None:
    """Fan-out never has more active workers than the requested bound."""
    fake = FakeApi()
    lock = threading.Lock()
    active = 0
    maximum = 0

    def worker(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        del claim_id, thread_id, model
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return "done"

    def fake_model() -> BaseChatModel:
        return cast(BaseChatModel, object())

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=fake_model,
        worker=worker,
    )
    result = graph.invoke(
        {"run_id": "RUN-1", "concurrency": 2, "claims": [], "results": []},
        config={"max_concurrency": 2},
    )

    assert maximum <= 2
    assert len(result["results"]) == 5

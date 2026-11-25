from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import demo, main, worker


def http(client: TestClient) -> httpx.Client:
    return cast("httpx.Client", client)


def test_demo_agent_pays_a_small_claim(client: TestClient) -> None:
    main.run("CLM-1001", "d1", demo.DemoModel(), http(client), 0)
    result = client.get("/api/claims/CLM-1001").json()
    assert result["status"] == "decided"
    assert result["paid_amount"] == 420


def test_demo_agent_is_stopped_on_a_large_claim(client: TestClient) -> None:
    main.run("CLM-1003", "d2", demo.DemoModel(), http(client), 0)
    result = client.get("/api/claims/CLM-1003").json()
    assert result["status"] == "waiting_for_sign_off"
    assert result["paid_amount"] is None


def test_demo_runner_uses_the_demo_model(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[tuple[str, str, object]] = []
    monkeypatch.setattr(
        demo, "run", lambda claim, thread, llm: runs.append((claim, thread, llm))
    )
    demo.demo_runner("CLM-1001", "t")
    assert isinstance(runs[0][2], demo.DemoModel)


def test_worker_carries_on_past_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []

    def fake_run(claim_id: str, thread_id: str) -> str:
        if claim_id == "CLM-1":
            raise RuntimeError("boom")
        done.append(claim_id)
        return thread_id

    monkeypatch.setattr(
        worker,
        "waiting_claims",
        lambda: [{"claim_id": "CLM-1"}, {"claim_id": "CLM-2"}],
    )
    monkeypatch.setattr(worker, "run", fake_run)
    assert worker.work_queue() == 1
    assert done == ["CLM-2"]


def test_worker_lists_waiting_and_recoverable_claims(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/claims/CLM-1001/start")
    monkeypatch.setattr(worker, "backend_client", lambda: http(client))
    ids = worker.waiting_claim_ids()
    assert "CLM-1001" in ids
    assert "CLM-1002" in ids


def test_full_lifecycle_of_a_large_claim(client: TestClient) -> None:
    main.run("CLM-1003", "d3", demo.DemoModel(), http(client), 0)
    assert (
        client.post("/api/claims/CLM-1003/payment", json={"amount": 3800}).status_code
        == 409
    )
    signed = client.post("/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"})
    assert signed.json()["status"] == "decided"
    paid = client.post("/api/claims/CLM-1003/payment", json={"amount": 3800})
    assert paid.status_code == 200
    result = client.get("/api/claims/CLM-1003").json()
    assert result["paid_amount"] == 3800
    assert result["signed_off_by"] == "HND-01"

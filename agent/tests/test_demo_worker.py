from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import demo, main, worker
from agent.api import WorkOwner
from backend.database import Database
from backend.invocation import AgentRefusal


def http(client: TestClient) -> httpx.Client:
    return cast("httpx.Client", client)


def test_demo_agent_pays_a_small_claim(client: TestClient) -> None:
    main.run("CLM-1001", "d1", demo.DemoModel(), http(client), 0)
    result = client.get("/api/claims/CLM-1001").json()
    assert result["status"] == "decided"
    assert result["paid_amount"] == 370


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


def test_demo_dispatch_runner_uses_the_stand_in_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_dispatch(concurrency: int, llm_factory: object) -> dict[str, object]:
        seen["concurrency"] = concurrency
        seen["llm_factory"] = llm_factory
        return {"status": "empty", "results": []}

    monkeypatch.setattr(demo, "dispatch", fake_dispatch)
    result = demo.demo_dispatch_runner(3)
    assert result == {"status": "empty", "results": []}
    assert seen["concurrency"] == 3
    assert seen["llm_factory"] is demo.StandInModel


def test_demo_invocation_accepts_only_an_owned_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = WorkOwner("dispatch", "RUN-1", "lease")
    started: list[tuple[object, ...]] = []
    monkeypatch.setattr(demo, "prepare_owned_run", lambda run, token: owner)

    class Thread:
        def __init__(
            self, *, target: object, args: tuple[object, ...], daemon: bool
        ) -> None:
            assert daemon
            started.append((target, *args))

        def start(self) -> None:
            pass

    monkeypatch.setattr(demo, "Thread", Thread)
    assert demo.invoke_demo(
        {"operation": "work_run", "run_id": "RUN-1", "lease_token": "lease"}
    ) == {"accepted": True}
    assert started == [(demo._work_demo_dispatch, owner)]
    with pytest.raises(AgentRefusal):
        demo.invoke_demo(
            {"operation": "work_run", "run_id": "EVAL-1", "lease_token": "lease"}
        )


def test_demo_resume_dispatch_runner_uses_the_stand_in_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_run_dispatch(
        api: object, run_id: str, concurrency: int, llm_factory: object
    ) -> dict[str, object]:
        seen["run_id"] = run_id
        seen["concurrency"] = concurrency
        seen["llm_factory"] = llm_factory
        return {"status": "paused", "results": []}

    monkeypatch.setattr(demo, "run_dispatch", fake_run_dispatch)

    class FakeClient:
        def close(self) -> None:
            return None

    monkeypatch.setattr(demo, "backend_client", FakeClient)
    monkeypatch.setattr(demo, "BackendApi", lambda client: "api")
    result = demo.demo_resume_dispatch_runner("RUN-1", 4)
    assert result == {"status": "paused", "results": []}
    assert seen == {
        "run_id": "RUN-1",
        "concurrency": 4,
        "llm_factory": demo.StandInModel,
    }


def test_worker_delegates_the_queue_to_the_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = worker.QueueOutcome("Dispatched 3 claims.", False)
    monkeypatch.setattr(worker, "run_all_queue", lambda: outcome)
    assert worker.work_queue() == outcome


def test_worker_lists_waiting_and_recoverable_claims(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/claims/CLM-1001/start-direct")
    monkeypatch.setattr(worker, "backend_client", lambda: http(client))
    ids = worker.waiting_claim_ids()
    assert "CLM-1001" in ids
    assert "CLM-1002" in ids


def test_full_lifecycle_of_a_large_claim(client: TestClient) -> None:
    main.run("CLM-1003", "d3", demo.DemoModel(), http(client), 0)
    assert (
        client.post(
            "/api/claims/CLM-1003/payment",
            json={"amount": 3750, "claim_lease_token": "not-current"},
        ).status_code
        == 403
    )
    signed = client.post("/api/claims/CLM-1003/sign-off", json={"handler_id": "HND-01"})
    assert signed.json()["status"] == "decided"
    result = client.get("/api/claims/CLM-1003").json()
    assert result["paid_amount"] == 3750
    assert result["signed_off_by"] == "HND-01"


def test_direct_worker_uses_backend_issued_claim_capability(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "backend_client", lambda: http(client))
    monkeypatch.setattr(worker, "model", lambda: None)
    monkeypatch.setattr(worker, "screening_model", lambda: None)

    def decide(api, claim_id, thread_id, _model, **_kwargs):
        assert api.claim_token(claim_id)
        assert thread_id
        api.record_decision(claim_id, "decline", 0, "Not covered", "3", "Agent")
        return "Declined"

    monkeypatch.setattr(worker, "run_durable", decide)
    assert worker.run("CLM-1001", "thread") == "Declined"
    claim = db.fetch_one("SELECT decision FROM claims WHERE claim_id = 'CLM-1001'")
    assert claim is not None
    assert claim["decision"] == "decline"

"""Offline tests of AgentCore's owned-work transport and lifecycle."""

import json
import threading
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from agent import entrypoint, service
from agent.api import WorkLeaseLost


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNDERCOVER_API_KEY", "test-key")
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    entrypoint._initialized.clear()
    service._resuming_claims.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(entrypoint.app, raise_server_exceptions=False)


def wait_healthy(client: TestClient) -> None:
    for _ in range(500):
        if client.get("/ping").json()["status"] == "Healthy":
            return
        threading.Event().wait(0.01)
    pytest.fail("work did not finish")


def invoke(client: TestClient, body: dict[str, Any]) -> Any:
    return client.post(
        "/invocations", json=body, headers={"Authorization": "Bearer test-key"}
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"operation": "work_run", "run_id": "RUN-1"},
        {"operation": "work_round", "round_id": "R", "lease_token": ""},
        {"operation": "carry_round_on", "round_id": "R", "lease_token": "secret"},
        {"operation": "start_dispatch", "agents": 2},
        {"operation": "resume", "claim_id": "C"},
    ],
)
def test_invalid_payloads_refused(client: TestClient, body: dict[str, Any]) -> None:
    response = invoke(client, body)
    assert response.status_code == 400
    assert "secret" not in response.text


def test_copilot_operations_are_served_by_the_separate_copilot_runtime(
    client: TestClient,
) -> None:
    response = client.post(
        "/invocations",
        json={
            "operation": "run_copilot_turn",
            "bearer_token": "ephemeral-handler-token",
            "conversation_id": "00000000-0000-4000-8000-000000000001",
            "turn_id": "turn-1",
            "message": "Read the queue",
        },
    )
    assert response.status_code == 400
    assert "Unknown operation" in response.text


def test_health_initialization_retries(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UNDERCOVER_API_KEY")
    assert client.post("/invocations", json={"operation": "health"}).status_code == 500
    assert not entrypoint._initialized.is_set()
    monkeypatch.setenv("UNDERCOVER_API_KEY", "test-key")
    calls: list[int] = []

    def pool() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("pool unavailable")

    monkeypatch.setattr(entrypoint, "_open_checkpoint_pool", pool)
    assert client.post("/invocations", json={"operation": "health"}).status_code == 500
    assert client.post("/invocations", json={"operation": "health"}).json() == {
        "healthy": True
    }
    assert client.post("/invocations", json={"operation": "health"}).json() == {
        "healthy": True
    }
    assert len(calls) == 2


def test_auth_and_stale_owner_refusal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"operation": "work_run", "run_id": "RUN-1", "lease_token": "bad"}
    assert client.post("/invocations", json=body).status_code == 401

    def stale(_run_id: str, _token: str) -> Any:
        raise service.BackendError(409, "The work lease is not current")

    monkeypatch.setattr(service, "prepare_owned_run", stale)
    assert invoke(client, body).json() == {"refused": "The work lease is not current"}
    assert client.get("/ping").json()["status"] == "Healthy"


def test_real_dispatch_lifetime_and_owned_completion(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish = threading.Event(), threading.Event()
    seen: list[tuple[str, dict[str, Any]]] = []
    owner = {"kind": "dispatch", "work_id": "RUN-1", "lease_token": "TOKEN"}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        assert request.headers["x-api-key"] == "test-key"
        if request.url.path == "/api/runs/RUN-1":
            return httpx.Response(
                200, json={"run_id": "RUN-1", "status": "running", "concurrency": 7}
            )
        if request.url.path == "/api/work/heartbeat":
            assert body == owner
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/api/work/release":
            assert body == owner
            return httpx.Response(409, json={"detail": "already released"})
        if request.url.path == "/api/runs/RUN-1/complete":
            assert body == {"summary": "Done", "lease_token": "TOKEN"}
            return httpx.Response(200, json={})
        raise AssertionError(request.url.path)

    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )

    def dispatch(api: Any, run_id: str, concurrency: int) -> None:
        assert (run_id, concurrency) == ("RUN-1", 7)
        started.set()
        assert finish.wait(5)
        api.complete_queue_run(run_id, "Done")

    monkeypatch.setattr(service, "run_dispatch", dispatch)
    try:
        response = invoke(
            client, {"operation": "work_run", "run_id": "RUN-1", "lease_token": "TOKEN"}
        )
        assert response.json() == {"accepted": True}
        assert started.wait(1)
        assert client.get("/ping").json()["status"] == "HealthyBusy"
    finally:
        finish.set()
    wait_healthy(client)
    paths = [path for path, _ in seen]
    assert paths.count("/api/work/heartbeat") >= 2
    assert "/api/runs/RUN-1/complete" in paths
    assert "/api/work/release" in paths


def test_heartbeat_loss_stops_worker_before_next_api_mutation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, lost, finish = threading.Event(), threading.Event(), threading.Event()
    beats = 0
    mutations: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal beats
        path = request.url.path
        if path == "/api/runs/RUN-1":
            return httpx.Response(200, json={"status": "running", "concurrency": 1})
        if path == "/api/work/heartbeat":
            beats += 1
            if beats > 2:
                lost.set()
                return httpx.Response(409, json={"detail": "lease lost"})
            return httpx.Response(200, json={})
        if path == "/api/work/release":
            return httpx.Response(409, json={"detail": "lease lost"})
        mutations.append(path)
        return httpx.Response(200, json={})

    monkeypatch.setattr(service, "WORK_HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )

    def dispatch(api: Any, _run_id: str, _concurrency: int) -> None:
        entered.set()
        assert lost.wait(5)
        assert finish.wait(5)
        with pytest.raises(WorkLeaseLost):
            api.record_event("C", "step", "must not happen")

    monkeypatch.setattr(service, "run_dispatch", dispatch)
    try:
        assert invoke(
            client, {"operation": "work_run", "run_id": "RUN-1", "lease_token": "T"}
        ).json() == {"accepted": True}
        assert entered.wait(1)
        assert lost.wait(2)
        assert client.get("/ping").json()["status"] == "HealthyBusy"
    finally:
        finish.set()
    wait_healthy(client)
    assert mutations == []


def test_review_runs_under_lease_and_remains_busy(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish = threading.Event(), threading.Event()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/improvement/rounds/R":
            return httpx.Response(200, json={"status": "running"})
        if request.url.path == "/api/improvement/rounds/R/proposals":
            return httpx.Response(
                200, json=[{"proposal_id": "P", "status": "approved"}]
            )
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )

    def work(round_id: str, *, context: Any, proposal_id: str) -> None:
        assert (
            round_id,
            proposal_id,
            context.owner.kind,
            context.owner.lease_token,
        ) == ("R", "P", "round", "T")
        started.set()
        assert finish.wait(5)

    monkeypatch.setattr(service, "_work_round", work)
    try:
        assert invoke(
            client,
            {
                "operation": "carry_round_on",
                "round_id": "R",
                "proposal_id": "P",
                "lease_token": "T",
            },
        ).json() == {"accepted": True}
        assert started.wait(1)
        assert client.get("/ping").json()["status"] == "HealthyBusy"
    finally:
        finish.set()
    wait_healthy(client)
    assert "/api/work/release" in seen


def test_worker_exception_is_logged_and_task_completed(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(service, "prepare_owned_run", lambda *_: object())
    monkeypatch.setattr(service, "release_work", lambda _owner: None)

    def fail(_owner: Any) -> None:
        raise RuntimeError("worker failed")

    monkeypatch.setattr(service, "work_owned_run", fail)
    assert invoke(
        client, {"operation": "work_run", "run_id": "R", "lease_token": "T"}
    ).json() == {"accepted": True}
    wait_healthy(client)
    assert "worker failed" in caplog.text


def test_thread_start_failure_completes_registered_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = object()
    failures: list[tuple[Any, str]] = []

    def fail(_thread: threading.Thread) -> None:
        raise RuntimeError("cannot start")

    monkeypatch.setattr(service, "prepare_owned_run", lambda *_args: owner)
    monkeypatch.setattr(
        service, "fail_work", lambda owned, reason: failures.append((owned, reason))
    )
    work = entrypoint._prepare(
        entrypoint.WorkRun.model_validate(
            {"operation": "work_run", "run_id": "R", "lease_token": "T"}
        )
    )
    monkeypatch.setattr(threading.Thread, "start", fail)
    with pytest.raises(RuntimeError, match="cannot start"):
        entrypoint._start_work("work_run", work)
    assert failures == [(owner, "The agent could not start the work")]
    assert entrypoint.app.get_current_ping_status().value == "Healthy"

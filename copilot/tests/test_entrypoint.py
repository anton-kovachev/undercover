"""Offline tests for the separate Copilot AgentCore app."""

import os
import threading
import uuid
from typing import Any

import pytest
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from copilot import api as api_module
from copilot import entrypoint, graph


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-model-key")
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(entrypoint, "_on_runtime", lambda: False)
    entrypoint._initialized.clear()
    entrypoint._active_conversations.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(entrypoint.app, raise_server_exceptions=False)


def _session_id() -> str:
    return str(uuid.uuid4())


def _turn_payload(conversation_id: str | None = None) -> dict[str, Any]:
    return {
        "operation": "run_copilot_turn",
        "bearer_token": "ephemeral-handler-token",
        "conversation_id": conversation_id or _session_id(),
        "turn_id": str(uuid.uuid4()),
        "message": "Read the queue",
    }


def test_payload_validation_requires_runtime_compatible_session_id() -> None:
    payload = _turn_payload("conversation-too-short")
    with pytest.raises(HTTPException, match="conversation_id"):
        entrypoint._validate(payload)
    with pytest.raises(HTTPException, match="extra"):
        entrypoint._validate({**_turn_payload(), "api_key": "must-not-be-accepted"})

    valid = entrypoint._validate(_turn_payload())
    assert isinstance(valid, entrypoint.CopilotTurn)
    assert "ephemeral-handler-token" not in repr(valid)
    assert "ephemeral-handler-token" not in repr(valid.model_dump())


def test_health_and_local_bind_use_loopback_8081(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.post("/invocations", json={"operation": "health"}).json() == {
        "healthy": True
    }
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(entrypoint.app, "run", lambda **kwargs: calls.append(kwargs))
    entrypoint.run_local()
    assert calls == [{"port": 8081, "host": "127.0.0.1"}]


def test_runtime_fetches_only_model_and_database_identity_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entrypoint, "_on_runtime", lambda: True)
    monkeypatch.setattr(entrypoint, "_open_checkpoint_pool", lambda: None)
    monkeypatch.delenv("UNDERCOVER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UNDERCOVER_GATEWAY_URL", "https://gateway.fixture/mcp")
    providers = {
        "OPENROUTER_API_KEY": "copilot-model-provider",
        "DATABASE_URL": "copilot-database-provider",
        "UNDERCOVER_API_KEY": "agent-only-provider",
    }
    for name, provider in providers.items():
        monkeypatch.setenv(f"AGENTCORE_CREDENTIAL_{name}_NAME", provider)

    requested: list[str] = []

    def requires_api_key(*, provider_name: str) -> Any:
        def decorate(_function: Any) -> Any:
            def invoke():
                requested.append(provider_name)
                return f"retrieved-{provider_name}"

            return invoke

        return decorate

    monkeypatch.setattr(entrypoint, "requires_api_key", requires_api_key)
    entrypoint.initialize()

    assert requested == ["copilot-model-provider", "copilot-database-provider"]
    assert "UNDERCOVER_API_KEY" not in os.environ
    assert os.environ["OPENROUTER_API_KEY"] == "retrieved-copilot-model-provider"
    assert os.environ["DATABASE_URL"] == "retrieved-copilot-database-provider"


def test_failed_initialization_can_be_retried(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = 0

    def open_pool() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("database temporarily unavailable")

    monkeypatch.setattr(entrypoint, "_open_checkpoint_pool", open_pool)
    assert client.post("/invocations", json={"operation": "health"}).status_code == 500
    assert not entrypoint._initialized.is_set()
    assert client.post("/invocations", json={"operation": "health"}).json() == {
        "healthy": True
    }
    assert attempts == 2


def test_turn_runs_as_a_tracked_background_task(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    finish = threading.Event()
    closed = threading.Event()

    class Api:
        def __init__(self, *, trace_id: str) -> None:
            self.trace_id = trace_id

        def close(self) -> None:
            closed.set()

    def run_turn(api: Any, request: Any) -> None:
        assert isinstance(api, Api)
        assert len(api.trace_id) == 32
        assert request.bearer_token == payload["bearer_token"]
        started.set()
        assert finish.wait(5)

    monkeypatch.setattr(api_module, "CopilotApi", Api)
    monkeypatch.setattr(graph, "run_turn", run_turn)
    payload = _turn_payload()
    conversation_id = payload["conversation_id"]
    try:
        response = client.post("/invocations", json=payload)
        assert response.json() == {"accepted": True}
        assert started.wait(1)
        assert client.get("/ping").json()["status"] == "HealthyBusy"
        assert client.post("/invocations", json=payload).json() == {
            "refused": "The conversation already has active work"
        }
    finally:
        finish.set()

    for _ in range(500):
        if client.get("/ping").json()["status"] == "Healthy":
            break
        threading.Event().wait(0.01)
    assert client.get("/ping").json()["status"] == "Healthy"
    assert closed.is_set()
    assert conversation_id not in entrypoint._active_conversations


def test_resume_payload_reaches_saved_graph_without_app_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, Any]] = []

    class Api:
        def __init__(self, *, trace_id: str) -> None:
            self.trace_id = trace_id

        def close(self) -> None:
            pass

    def resume_turn(api: Any, request: Any) -> None:
        calls.append((api, request))

    monkeypatch.setattr(api_module, "CopilotApi", Api)
    monkeypatch.setattr(graph, "resume_turn", resume_turn)
    body = {
        "operation": "resume_copilot",
        "bearer_token": "handler-token",
        "conversation_id": _session_id(),
        "turn_id": str(uuid.uuid4()),
        "confirmation_id": str(uuid.uuid4()),
        "accepted": True,
    }
    payload = entrypoint._validate(body)
    assert isinstance(payload, entrypoint.CopilotResume)

    work = entrypoint._prepare(payload)
    work.run()
    work.release()

    assert len(calls) == 1
    _, request = calls[0]
    assert request.bearer_token == body["bearer_token"]
    assert request.accepted is True


def test_thread_start_failure_releases_conversation_and_task(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_thread: threading.Thread) -> None:
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(threading.Thread, "start", fail)
    response = client.post("/invocations", json=_turn_payload())
    assert response.status_code == 500
    assert not entrypoint._active_conversations
    assert entrypoint.app.get_current_ping_status().value == "Healthy"

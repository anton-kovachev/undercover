"""Tests for persisted harness runs and their visible activity."""

from typing import Any, cast

import httpx
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi
from agent.queue import work_queue


def start(client: TestClient, cap: int = 5) -> dict[str, object]:
    """Start a capped queue run."""
    response = client.post("/api/runs", json={"claim_cap": cap})
    assert response.status_code == 200
    return response.json()


def test_a_capped_run_creates_only_its_todo_items(client: TestClient) -> None:
    """A trial run leaves claims outside its cap waiting."""
    run = start(client)
    todos = cast(list[dict[str, object]], run["todos"])

    assert run["status"] == "running"
    assert run["claim_cap"] == 5
    assert len(todos) == 5
    assert {todo["status"] for todo in todos} == {"to_do"}
    assert len(client.get("/api/claims/available").json()) == 25
    assert len(client.get("/api/claims").json()) == 25


def test_only_one_harness_run_can_be_active(client: TestClient) -> None:
    """Concurrent queue coordinators cannot select the same waiting work."""
    start(client)
    response = client.post("/api/runs", json={"claim_cap": 1})

    assert response.status_code == 409
    assert "already active" in response.json()["detail"]


def test_current_run_and_activity_are_persisted(client: TestClient) -> None:
    """Handlers can read coordinator activity as a durable ordered trace."""
    run = start(client, 1)
    run_id = str(run["run_id"])
    todo = cast(list[dict[str, object]], run["todos"])[0]
    response = client.post(
        f"/api/runs/{run_id}/activity",
        json={
            "claim_id": todo["claim_id"],
            "source": "claim_worker",
            "kind": "tool_call",
            "message": "Read the claim.",
        },
    )

    assert response.status_code == 200
    assert client.get("/api/runs/current").json()["run_id"] == run_id
    activity = client.get(f"/api/runs/{run_id}/activity").json()
    assert [entry["kind"] for entry in activity] == ["run_started", "tool_call"]
    assert activity[1]["source"] == "claim_worker"


def test_run_can_pause_and_resume_from_its_saved_state(
    durable_client: TestClient,
) -> None:
    calls: list[tuple[str, int]] = []
    app: Any = durable_client.app
    app.state.resume_dispatch_runner = lambda run_id, concurrency: (
        calls.append((run_id, concurrency)) or {}
    )
    run = start(durable_client, 1)
    run_id = str(run["run_id"])

    paused = durable_client.post(f"/api/runs/{run_id}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = durable_client.post(f"/api/runs/{run_id}/resume", json={"concurrency": 2})
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "running"
    assert calls == [(run_id, 2)]


def test_cancel_stops_unfinished_run_todos(client: TestClient) -> None:
    run = start(client, 2)
    run_id = str(run["run_id"])
    todo = cast(list[dict[str, object]], run["todos"])[0]
    client.post(f"/api/runs/{run_id}/claims/{todo['claim_id']}/start")

    response = client.post(f"/api/runs/{run_id}/cancel")

    assert response.status_code == 200
    cancelled = response.json()
    assert cancelled["status"] == "cancelled"
    assert {todo["status"] for todo in cancelled["todos"]} == {"cancelled"}
    assert all(todo["outcome"] == "Cancelled by handler" for todo in cancelled["todos"])


def test_invalid_or_excessive_caps_are_rejected(client: TestClient) -> None:
    """The trial cap must be positive and cannot exceed the available queue."""
    assert client.post("/api/runs", json={"claim_cap": 0}).status_code == 422
    response = client.post("/api/runs", json={"claim_cap": 26})
    assert response.status_code == 422
    assert "cannot exceed" in response.json()["detail"]


def test_queue_coordinator_uses_a_fresh_worker_for_each_claim(
    client: TestClient,
) -> None:
    """A capped queue completes every selected claim through the API."""
    workers: list[str] = []

    def worker(api: BackendApi, claim_id: str, _: str, model: BaseChatModel) -> str:
        workers.append(claim_id)
        api.record_decision(
            claim_id, "decline", 0, "Not covered.", "General exclusions"
        )
        return "Declined."

    summary = work_queue(
        2,
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=worker,
        client=cast("httpx.Client", client),
    )

    assert summary == "Worked 2 claims. 0 claims were returned to the queue for retry."
    assert len(workers) == 2
    run = client.get("/api/runs/current").json()
    assert run["status"] == "completed"
    assert {todo["status"] for todo in run["todos"]} == {"done"}


def test_a_run_records_the_configuration_version_it_started_with(
    client: TestClient,
) -> None:
    """The run keeps the version in force when it began."""
    run = start(client, 1)
    assert run["configuration_version"] == 1

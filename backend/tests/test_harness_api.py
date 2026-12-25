"""Tests for persisted harness runs and their visible activity."""

from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi
from agent.queue import work_queue
from backend import invocation
from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.database import Database
from backend.harness import HarnessRepository
from backend.seed import seed
from backend.settings import DATA_DIR
from backend.work_coordination import CoordinatedWork
from backend.workflow import WorkflowError


def start(client: TestClient, cap: int = 5) -> dict[str, object]:
    """Create capped work as the backend does, including its lease."""
    client.get("/api/claims")
    db: Database = cast(Any, client.app).state.db
    with db.transaction():
        lease = CoordinatedWork(db).claim("dispatch", "RUN-TEST")
        run = _harness(db).start_in_transaction("RUN-TEST", cap, 1)
    return {**run.model_dump(mode="json"), "lease_token": lease.token}


def test_a_capped_run_creates_only_its_todo_items(client: TestClient) -> None:
    """A trial run leaves claims outside its cap waiting."""
    run = start(client)
    todos = cast(list[dict[str, object]], run["todos"])

    assert run["status"] == "running"
    assert run["claim_cap"] == 5
    assert len(todos) == 5
    assert {todo["status"] for todo in todos} == {"to_do"}
    assert len(client.get("/api/claims/available").json()) == 26
    assert len(client.get("/api/claims").json()) == 26


def test_only_one_harness_run_can_be_active(client: TestClient) -> None:
    """Concurrent queue coordinators cannot select the same waiting work."""
    start(client)
    response = client.post("/api/dispatches", json={"concurrency": 1})

    assert response.status_code == 409
    assert "dispatch RUN-TEST is already running" in response.json()["detail"]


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
            "lease_token": run["lease_token"],
        },
    )

    assert response.status_code == 200
    assert client.get("/api/runs/current").json()["run_id"] == run_id
    activity = client.get(f"/api/runs/{run_id}/activity").json()
    assert [entry["kind"] for entry in activity] == ["run_started", "tool_call"]
    assert activity[1]["source"] == "claim_worker"


def test_run_can_pause_and_resume_from_its_saved_state(
    durable_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: calls.append(payload) or {"accepted": True},
    )
    run = start(durable_client, 1)
    run_id = str(run["run_id"])

    paused = durable_client.post(f"/api/runs/{run_id}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert (
        durable_client.post(
            "/api/work/release",
            json={
                "kind": "dispatch",
                "work_id": run_id,
                "lease_token": run["lease_token"],
            },
        ).status_code
        == 200
    )

    resumed = durable_client.post(f"/api/runs/{run_id}/resume", json={"concurrency": 2})
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "running"
    assert calls[0]["operation"] == "work_run"
    assert calls[0]["run_id"] == run_id
    assert resumed.json()["concurrency"] == 2


def test_agent_can_pause_only_its_current_run(client: TestClient) -> None:
    run = start(client, 1)
    run_id = str(run["run_id"])
    owner = {"kind": "dispatch", "work_id": run_id, "lease_token": run["lease_token"]}
    assert (
        client.post(
            f"/api/runs/{run_id}/agent-pause",
            json=owner,
            headers={"X-API-Key": ""},
        ).status_code
        == 401
    )
    rejected = client.post(
        f"/api/runs/{run_id}/agent-pause", json={**owner, "lease_token": "wrong"}
    )
    assert rejected.status_code == 409
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "running"

    paused = client.post(f"/api/runs/{run_id}/agent-pause", json=owner)
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert client.post("/api/work/heartbeat", json=owner).status_code == 409


def test_cancel_stops_unfinished_run_todos(client: TestClient) -> None:
    run = start(client, 2)
    run_id = str(run["run_id"])
    todo = cast(list[dict[str, object]], run["todos"])[0]
    client.post(
        f"/api/runs/{run_id}/claims/{todo['claim_id']}/start",
        json={"kind": "dispatch", "work_id": run_id, "lease_token": run["lease_token"]},
    )

    response = client.post(f"/api/runs/{run_id}/cancel")

    assert response.status_code == 200
    cancelled = response.json()
    assert cancelled["status"] == "cancelled"
    assert {todo["status"] for todo in cancelled["todos"]} == {"cancelled"}
    assert all(todo["outcome"] == "Cancelled by handler" for todo in cancelled["todos"])


def test_invalid_or_excessive_caps_are_rejected(client: TestClient) -> None:
    """The trial cap must be positive and cannot exceed the available queue."""
    assert client.post("/api/runs", json={"claim_cap": 0}).status_code == 422
    response = client.post("/api/runs", json={"claim_cap": 27})
    assert response.status_code == 409
    assert "through the backend" in response.json()["detail"]


def test_legacy_queue_coordinator_cannot_create_uncoordinated_work(
    client: TestClient,
) -> None:
    """The old agent-owned start is refused instead of bypassing coordination."""
    workers: list[str] = []

    def worker(api: BackendApi, claim_id: str, _: str, model: BaseChatModel) -> str:
        workers.append(claim_id)
        api.record_decision(
            claim_id,
            "decline",
            0,
            "Not covered.",
            "General exclusions",
            "UnderCover Agent v1",
        )
        return "Declined."

    with pytest.raises(ValueError, match="overrides are not supported"):
        work_queue(
            2,
            llm_factory=lambda: cast(BaseChatModel, object()),
            worker=worker,
            client=cast("httpx.Client", client),
        )
    assert not workers


def test_a_run_records_the_configuration_version_it_started_with(
    client: TestClient,
) -> None:
    """The run keeps the version in force when it began."""
    run = start(client, 1)
    assert run["configuration_version"] == 1


def _harness(
    db: Database, clock: Any = None, max_failures: int | None = None
) -> HarnessRepository:
    events = EventRepository(db)
    sources = SourceRepository(db)
    claims = ClaimRepository(db, events, sources)
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    if max_failures is not None:
        kwargs["max_automatic_failures"] = max_failures
    return HarnessRepository(db, claims, **kwargs)


def test_available_claims_excludes_in_progress_work() -> None:
    """A claim already being worked cannot be picked up again as available work."""
    db = Database(":memory:")
    seed(db, DATA_DIR)
    db.execute("UPDATE claims SET status = 'in_progress' WHERE claim_id = 'CLM-1001'")
    harness = _harness(db)

    available = {claim.claim_id for claim in harness.available_claims()}

    assert "CLM-1001" not in available
    db.close()


def test_retry_uses_the_injected_clock_for_its_backoff() -> None:
    """The next attempt time is computed from the injectable clock, not wall time."""
    db = Database(":memory:")
    seed(db, DATA_DIR)
    frozen = datetime(2030, 1, 1, tzinfo=UTC)
    harness = _harness(db, clock=lambda: frozen)
    run = harness.start(1)
    claim_id = run.todos[0].claim_id
    harness.begin_claim(run.run_id, claim_id)

    harness.retry_claim(run.run_id, claim_id, "Timed out")

    row = db.fetch_one(
        "SELECT next_attempt_at FROM claim_harness WHERE claim_id = ?", (claim_id,)
    )
    assert row is not None
    assert row["next_attempt_at"].startswith("2030-01-01T00:02:00")
    db.close()


def test_retry_leaves_claim_for_handler_once_max_failures_reached() -> None:
    """A configurable failure threshold stops automatic retries."""
    db = Database(":memory:")
    seed(db, DATA_DIR)
    harness = _harness(db, max_failures=1)
    run = harness.start(1)
    claim_id = run.todos[0].claim_id
    harness.begin_claim(run.run_id, claim_id)

    harness.retry_claim(run.run_id, claim_id, "Timed out")

    todo = harness.todos(run.run_id)[0]
    assert todo.status.value == "left_for_handler"
    db.close()


def test_complete_rejects_a_run_with_unprocessed_to_do_items() -> None:
    """A run cannot be completed while claims are still waiting to be worked."""
    db = Database(":memory:")
    seed(db, DATA_DIR)
    harness = _harness(db)
    run = harness.start(2)

    try:
        harness.complete(run.run_id, "Done")
        raised = False
    except WorkflowError:
        raised = True

    assert raised
    db.close()

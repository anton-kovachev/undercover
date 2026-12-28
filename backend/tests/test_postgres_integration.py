"""Opt-in integration tests against a real PostgreSQL instance.

Deliberately gated on `POSTGRES_INTEGRATION_TEST_URL` rather than the
application's own `DATABASE_URL`, so this file can never run by accident
just because a developer's `.env` configures a real (Supabase) database for
the product itself. Point it at a disposable scratch database, for example:

    POSTGRES_INTEGRATION_TEST_URL=postgresql://localhost/undercover_test \
        uv run pytest backend/tests/test_postgres_integration.py
"""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agent import graph as graph_module
from agent.api import BackendApi
from agent.graph import run_durable
from agent.screening import Screening, ScreeningOutcome
from backend import invocation
from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.copilot import CopilotRepository
from backend.database import Database
from backend.item_backfill import BackfillResult, ItemBackfillRepository
from backend.item_memory import ItemMemoryRepository, screening_fingerprint
from backend.main import create_app
from backend.seed import seed
from backend.settings import DATA_DIR, Environment, Settings
from backend.testing import record_calculation
from backend.work_coordination import STALE_REASON, WorkCoordinator, WorkLease

DATABASE_URL = os.getenv("POSTGRES_INTEGRATION_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith(("postgres://", "postgresql://")),
    reason=(
        "Set POSTGRES_INTEGRATION_TEST_URL to a scratch PostgreSQL instance "
        "to run this file."
    ),
)


@pytest.fixture
def postgres_db() -> Database:
    """A real Postgres connection, schema-migrated and seeded."""
    db = Database(DATABASE_URL, durable=True)
    seed(db, DATA_DIR)
    return db


@pytest.fixture
def postgres_client() -> Iterator[TestClient]:
    """A real app client sharing the disposable PostgreSQL database."""
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=DATABASE_URL,
        backend_url="http://testserver",
        log_level="WARNING",
        agent_url="http://agent.test",
        database_url=DATABASE_URL,
        allow_sqlite=False,
        api_key="postgres-test-key",
    )
    app: FastAPI = create_app(
        settings,
        runner=lambda claim_id, thread_id: None,
        resume_runner=lambda claim_id, thread_id, status, handler, note: None,
    )
    with TestClient(app) as client:
        client.headers.update({"X-API-Key": settings.api_key})
        yield client


class GraphStub(GenericFakeChatModel):
    """A deterministic claim model for the PostgreSQL recovery test."""

    def bind_tools(self, tools: object, **kwargs: object) -> "GraphStub":
        del tools, kwargs
        return self


def test_reset_cleanup_record_is_atomic_and_survives_reopen(
    postgres_db: Database,
) -> None:
    claim_id = "CLM-1001"
    claims = ClaimRepository(
        postgres_db, EventRepository(postgres_db), SourceRepository(postgres_db)
    )
    before = len(
        postgres_db.fetch_all(
            "SELECT cleanup_id FROM memory_cleanup_tasks WHERE claim_id = ?",
            (claim_id,),
        )
    )

    def reset_then_fail() -> None:
        with postgres_db.transaction():
            claims.reset([claim_id])
            raise RuntimeError("rollback")

    with pytest.raises(RuntimeError, match="rollback"):
        reset_then_fail()
    assert (
        len(
            postgres_db.fetch_all(
                "SELECT cleanup_id FROM memory_cleanup_tasks WHERE claim_id = ?",
                (claim_id,),
            )
        )
        == before
    )
    with postgres_db.transaction():
        claims.reset([claim_id])
    reopened = Database(DATABASE_URL, durable=True)
    try:
        rows = reopened.fetch_all(
            "SELECT status FROM memory_cleanup_tasks WHERE claim_id = ?", (claim_id,)
        )
        assert len(rows) == before + 1
        assert all(row["status"] == "pending" for row in rows)
    finally:
        reopened.close()


def _decision_message(claim_id: str, payout: float) -> AIMessage:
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
                "id": "postgres-decision",
            }
        ],
    )


def test_seeding_and_reading_claims_round_trips_through_postgres(
    postgres_db: Database,
) -> None:
    claims = ClaimRepository(
        postgres_db, EventRepository(postgres_db), SourceRepository(postgres_db)
    )

    claim = claims.get("CLM-1001")

    assert claim is not None
    assert claim.claim_id == "CLM-1001"
    assert claim.status == "waiting"
    identity = claims.customer_identity("CLM-1001")
    assert identity is not None
    assert identity.customer_id == "CUS-3001"
    assert identity.customer_name == "Maya Patel"
    assert identity in claims.list_customer_identities()


def test_a_durable_dispatch_status_round_trips_through_postgres(
    postgres_db: Database,
) -> None:
    claims = ClaimRepository(
        postgres_db, EventRepository(postgres_db), SourceRepository(postgres_db)
    )

    claims.set_dispatch_status("CLM-1001", "failed")

    claim = claims.get("CLM-1001")
    assert claim is not None
    assert claim.dispatch_status == "failed"


def test_postgres_work_coordination_serializes_starts_and_stale_takeover(
    postgres_db: Database,
) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    coordinator = WorkCoordinator(postgres_db, lambda: now)
    coordinator.initialize()
    barrier = Barrier(2)

    def unexpected_stale(work: WorkLease, reason: str) -> None:
        raise AssertionError(f"Unexpected stale work: {work}, {reason}")

    def start(work_id: str) -> bool:
        barrier.wait()
        with postgres_db.transaction():
            return coordinator.claim("dispatch", work_id, unexpected_stale).acquired

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, ("run-1", "run-2")))
    assert sorted(results) == [False, True]
    original = coordinator.current()
    assert original is not None
    with postgres_db.transaction():
        assert not coordinator.claim("round", "fresh", unexpected_stale).acquired

    now += timedelta(minutes=5)
    stopped: list[tuple[WorkLease, str]] = []
    with postgres_db.transaction():
        replacement = coordinator.claim(
            "round", "replacement", lambda work, reason: stopped.append((work, reason))
        )
        assert replacement.acquired
        assert not coordinator.heartbeat(original)
        assert not coordinator.release(original)
    assert stopped == [(original, STALE_REASON)]
    assert coordinator.current() == replacement.work
    with postgres_db.transaction():
        assert coordinator.release(replacement.work)


def test_postgres_rejects_stale_claim_decisions_and_payments(
    postgres_db: Database,
    postgres_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads: list[dict[str, Any]] = []

    def accept(payload: dict[str, Any]) -> dict[str, bool]:
        payloads.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(invocation, "invoke_agent", accept)

    def start() -> tuple[str, str, dict[str, str]]:
        response = postgres_client.post("/api/dispatches", json={"concurrency": 1})
        assert response.status_code == 200, response.text
        run_id = response.json()["run_id"]
        owner = {
            "kind": "dispatch",
            "work_id": run_id,
            "lease_token": str(payloads[-1]["lease_token"]),
        }
        claim_id = postgres_client.get(f"/api/runs/{run_id}").json()["todos"][0][
            "claim_id"
        ]
        started = postgres_client.post(f"/api/claims/{claim_id}/start", json=owner)
        assert started.status_code == 200, started.text
        claimed = postgres_client.post(
            f"/api/runs/{run_id}/claims/{claim_id}/start", json=owner
        )
        assert claimed.status_code == 200, claimed.text
        return claim_id, started.json()["claim_lease_token"], owner

    claim_id, old, _ = start()
    postgres_db.execute(
        "UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0"
    )
    new_claim, current, owner = start()
    assert new_claim == claim_id
    endpoint = f"/api/claims/{claim_id}"
    record_calculation(postgres_client, claim_id, 100, current)
    decision = {
        "decision": "approve",
        "payout": 100,
        "reason": "Covered",
        "policy_section": "Section 3",
        "decided_by": "Agent",
    }
    assert (
        postgres_client.post(
            f"{endpoint}/decision", json={**decision, "claim_lease_token": old}
        ).status_code
        == 409
    )
    assert (
        postgres_client.post(
            f"{endpoint}/decision", json={**decision, "claim_lease_token": current}
        ).status_code
        == 200
    )
    assert (
        postgres_client.post(
            f"{endpoint}/payment", json={"amount": 100, "claim_lease_token": old}
        ).status_code
        == 409
    )
    assert postgres_client.get(endpoint).json()["paid_amount"] is None
    assert (
        postgres_client.post(
            f"{endpoint}/payment", json={"amount": 100, "claim_lease_token": current}
        ).status_code
        == 200
    )
    postgres_client.post("/api/work/fail", json={**owner, "reason": "Test completed"})


def test_postgres_sign_off_and_send_back_have_one_winner(
    postgres_client: TestClient,
) -> None:
    endpoint = "/api/claims/CLM-1010"
    started = postgres_client.post(f"{endpoint}/start-direct")
    assert started.status_code == 200, started.text
    token = started.json()["claim_lease_token"]
    record_calculation(postgres_client, "CLM-1010", 1250, token)
    decided = postgres_client.post(
        f"{endpoint}/decision",
        json={
            "decision": "approve",
            "payout": 1250,
            "reason": "Covered",
            "policy_section": "Section 3",
            "decided_by": "Agent",
            "claim_lease_token": token,
        },
    )
    assert decided.status_code == 200, decided.text
    ready = postgres_client.post(
        f"{endpoint}/recovery",
        json={
            "status": "waiting_for_sign_off",
            "checkpoint_at": "2026-01-01T00:00:00+00:00",
            "claim_lease_token": token,
        },
    )
    assert ready.status_code == 200, ready.text
    barrier = Barrier(2)

    def review(action: str) -> int:
        barrier.wait()
        body = {"handler_id": "HND-01"}
        if action == "reject-sign-off":
            body["note"] = "Review the policy."
        return postgres_client.post(f"{endpoint}/{action}", json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(review, ("sign-off", "reject-sign-off")))
    assert sorted(statuses) == [200, 409]
    claim = postgres_client.get(endpoint).json()
    if claim["status"] == "decided":
        assert claim["paid_amount"] == 1250
    else:
        assert claim["status"] == "sent_back"
        assert claim["paid_amount"] is None


def test_item_memory_tasks_round_trip_through_postgres(postgres_db: Database) -> None:
    claims = ClaimRepository(
        postgres_db, EventRepository(postgres_db), SourceRepository(postgres_db)
    )
    claim = claims.get("CLM-1001")
    assert claim is not None
    tasks = ItemMemoryRepository(postgres_db)
    task = tasks.queue(
        claim.claim_id, screening_fingerprint(claim.model_dump(mode="json"))
    )
    assert task is not None
    assert task.items == claim.items
    assert tasks.finish(task.claim_id, task.revision, None)
    assert not tasks.finish(task.claim_id, task.revision + 1, None)


def test_item_backfill_lease_and_progress_round_trip_through_postgres(
    postgres_db: Database,
) -> None:
    backfill = ItemBackfillRepository(postgres_db)
    lease = backfill.acquire()
    try:
        with pytest.raises(RuntimeError, match="running"):
            backfill.acquire()
        claim = ClaimRepository(
            postgres_db, EventRepository(postgres_db), SourceRepository(postgres_db)
        ).get("CLM-1001")
        assert claim is not None
        fingerprint = screening_fingerprint(claim.model_dump(mode="json"))
        task = ItemMemoryRepository(postgres_db).queue(
            claim.claim_id, fingerprint, lease.token
        )
        assert task is not None
        backfill.record(
            claim.claim_id,
            BackfillResult(
                token=lease.token, status="queued", fingerprint=fingerprint, error=""
            ),
        )
        assert backfill.progress().queued >= 1
    finally:
        backfill.release(lease.token)


def test_reset_waits_for_backfill_and_fences_its_lease(
    postgres_client: TestClient, postgres_db: Database
) -> None:
    claim_id = "CLM-1025"
    assert (
        postgres_client.post(f"/api/claims/{claim_id}/start-direct").status_code == 200
    )
    backfill = ItemBackfillRepository(postgres_db)
    lease = backfill.acquire()
    locked, release, resetting = Event(), Event(), Event()

    def queue() -> None:
        with postgres_db.transaction():
            WorkCoordinator(postgres_db).lock()
            backfill.require_lease(lease.token)
            locked.set()
            assert release.wait(20)
            assert postgres_db.fetch_one(
                "SELECT claim_id FROM claims WHERE claim_id = ? FOR UPDATE",
                (claim_id,),
            )

    def reset() -> int:
        resetting.set()
        return postgres_client.post(f"/api/claims/{claim_id}/reset").status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        queued = workers.submit(queue)
        try:
            assert locked.wait(20)
            resetting_task = workers.submit(reset)
            assert resetting.wait(20)
        finally:
            release.set()
        queued.result(timeout=20)
        assert resetting_task.result(timeout=20) == 200
    assert ItemMemoryRepository(postgres_db).current(claim_id) is None
    with pytest.raises(RuntimeError, match="expired"):
        backfill.require_lease(lease.token)


def test_a_postgres_checkpointer_can_be_built_and_reused(
    postgres_db: Database,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The durable graph's checkpointer setup must succeed against Postgres."""
    monkeypatch.delenv("DURABLE_CHECKPOINTER", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)

    # Import locally so the memory-checkpointer tests elsewhere are never
    # affected by this module's DATABASE_URL being set at import time.
    from agent.graph import _checkpointer  # noqa: PLC0415

    first = _checkpointer()
    second = _checkpointer()
    assert first is second


def test_postgres_checkpoint_survives_graph_rebuild_and_rejected_sign_off(
    postgres_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rebuilt PostgresSaver resumes the same interrupted claim thread."""
    monkeypatch.delenv("DURABLE_CHECKPOINTER", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("UNDERCOVER_API_KEY", "postgres-test-key")
    graph_module._postgres_savers.clear()
    monkeypatch.setattr(
        graph_module,
        "screen_claim",
        lambda claim, llm: ScreeningOutcome(
            Screening(reason="No instruction.", instructions_found=False),
            [],
        ),
    )
    api = BackendApi(cast(httpx.Client, postgres_client))
    started = api.start_direct_claim("CLM-1003")
    api = api.for_claim("CLM-1003", str(started["claim_lease_token"]))
    thread_id = str(started["thread_id"])
    claim = api.get_claim("CLM-1003")
    deductible = api.get_policy(claim["policy_id"])["plan"]["deductible"]

    def calculate(payout: float) -> None:
        result = api.calculate_payout(
            "CLM-1003",
            claim["policy_id"],
            "emergency_medical",
            [
                {
                    "description": "Expense",
                    "amount": payout + deductible,
                    "kind": "expense",
                }
            ],
            0,
        )
        assert result["payout"] == payout

    calculate(1250)
    first = run_durable(
        api,
        "CLM-1003",
        thread_id,
        GraphStub(messages=iter([_decision_message("CLM-1003", 1250)])),
        screening_llm=GraphStub(messages=iter([])),
    )
    assert first == "Waiting for handler sign-off."
    assert api.get_claim("CLM-1003")["attempt_count"] == 1
    api.release_claim_capability("CLM-1003", str(started["claim_lease_token"]))

    graph_module._postgres_savers.clear()
    state = graph_module.build_graph(
        api,
        GraphStub(messages=iter([])),
        thread_id=thread_id,
        screening_llm=GraphStub(messages=iter([])),
    ).get_state({"configurable": {"thread_id": thread_id}})
    assert state.next == ("approval",)
    assert state.values["claim_id"] == "CLM-1003"

    rejected = postgres_client.post(
        "/api/claims/CLM-1003/reject-sign-off",
        json={"handler_id": "HND-01", "note": "Use the documented hotel limit."},
    )
    assert rejected.status_code == 200

    taken = api.take_sent_back_claim("CLM-1003", "postgres-test-resume")
    api = api.for_claim("CLM-1003", str(taken["claim_lease_token"]))
    calculate(900)
    result = run_durable(
        api,
        "CLM-1003",
        thread_id,
        GraphStub(messages=iter([_decision_message("CLM-1003", 900)])),
        {
            "status": "rejected",
            "handler": "HND-01",
            "rejection_note": "Use the documented hotel limit.",
        },
        screening_llm=GraphStub(messages=iter([])),
    )
    claim = api.get_claim("CLM-1003")
    assert result == "The claim was approved and paid."
    assert claim["attempt_count"] == 1
    assert claim["thread_id"] == thread_id
    assert claim["paid_amount"] == 900

    payments = postgres_client.get("/api/claims/CLM-1003").json()["paid_amount"]
    assert payments == 900


def test_review_cannot_overtake_a_postgres_interrupt(
    postgres_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DURABLE_CHECKPOINTER", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("UNDERCOVER_API_KEY", "postgres-test-key")
    graph_module._postgres_savers.clear()
    claim_id = "CLM-1008"
    api = BackendApi(cast(httpx.Client, postgres_client))
    started = api.start_direct_claim(claim_id)
    api = api.for_claim(claim_id, str(started["claim_lease_token"]))
    thread_id = str(started["thread_id"])
    record_calculation(
        postgres_client, claim_id, 1250, str(started["claim_lease_token"])
    )
    decided, continue_graph = Event(), Event()
    original = api.record_decision

    def pause_after_decision(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        decided.set()
        assert continue_graph.wait(20)
        return result

    monkeypatch.setattr(api, "record_decision", pause_after_decision)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            run_durable,
            api,
            claim_id,
            thread_id,
            GraphStub(messages=iter([_decision_message(claim_id, 1250)])),
        )
        try:
            assert decided.wait(20)
            for action, body in (
                ("sign-off", {"handler_id": "HND-01"}),
                (
                    "reject-sign-off",
                    {"handler_id": "HND-01", "note": "Review the policy."},
                ),
            ):
                response = postgres_client.post(
                    f"/api/claims/{claim_id}/{action}", json=body
                )
                assert response.status_code == 409, response.text
            assert api.get_claim(claim_id)["paid_amount"] is None
        finally:
            continue_graph.set()
        assert future.result(timeout=30) == "Waiting for handler sign-off."

    snapshot = graph_module.build_graph(
        api, GraphStub(messages=iter([])), thread_id=thread_id, claim_id=claim_id
    ).get_state({"configurable": {"thread_id": thread_id}})
    assert snapshot.interrupts
    signed = postgres_client.post(
        f"/api/claims/{claim_id}/sign-off", json={"handler_id": "HND-01"}
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["paid_amount"] == 1250


def test_review_lock_recovers_after_checkpoint_before_acknowledgement(
    postgres_client: TestClient, postgres_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DURABLE_CHECKPOINTER", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("UNDERCOVER_API_KEY", "postgres-test-key")
    graph_module._postgres_savers.clear()
    claim_id = "CLM-1011"
    api = BackendApi(cast(httpx.Client, postgres_client))
    started = api.start_direct_claim(claim_id)
    token = str(started["claim_lease_token"])
    thread_id = str(started["thread_id"])
    api = api.for_claim(claim_id, token)
    record_calculation(postgres_client, claim_id, 1250, token)
    original = api.record_recovery

    def fail_acknowledgement(claim: str, status: str, checkpoint_at: str) -> None:
        if status == "waiting_for_sign_off":
            raise RuntimeError("Acknowledgement interrupted")
        original(claim, status, checkpoint_at)

    monkeypatch.setattr(api, "record_recovery", fail_acknowledgement)
    with pytest.raises(RuntimeError, match="Acknowledgement interrupted"):
        run_durable(
            api,
            claim_id,
            thread_id,
            GraphStub(messages=iter([_decision_message(claim_id, 1250)])),
        )
    assert (
        postgres_client.post(
            f"/api/claims/{claim_id}/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 409
    )
    postgres_db.execute(
        "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
        (claim_id,),
    )
    recovered = postgres_client.post(f"/api/claims/{claim_id}/start-direct")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["thread_id"] == thread_id
    current = BackendApi(cast(httpx.Client, postgres_client)).for_claim(
        claim_id, recovered.json()["claim_lease_token"]
    )
    assert (
        run_durable(current, claim_id, thread_id, GraphStub(messages=iter([])))
        == "Waiting for handler sign-off."
    )
    signed = postgres_client.post(
        f"/api/claims/{claim_id}/sign-off", json={"handler_id": "HND-01"}
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["paid_amount"] == 1250


def test_review_lock_recovers_when_worker_stops_before_interrupt(
    postgres_client: TestClient, postgres_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DURABLE_CHECKPOINTER", raising=False)
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("UNDERCOVER_API_KEY", "postgres-test-key")
    graph_module._postgres_savers.clear()
    claim_id = "CLM-1012"
    api = BackendApi(cast(httpx.Client, postgres_client))
    started = api.start_direct_claim(claim_id)
    token = str(started["claim_lease_token"])
    thread_id = str(started["thread_id"])
    api = api.for_claim(claim_id, token)
    record_calculation(postgres_client, claim_id, 1250, token)
    original = api.record_event

    def fail_before_interrupt(claim: str, kind: str, message: str) -> Any:
        if kind == "tool_result" and "submit_decision" in message:
            raise RuntimeError("Worker interrupted before review checkpoint")
        return original(claim, kind, message)

    monkeypatch.setattr(api, "record_event", fail_before_interrupt)
    with pytest.raises(RuntimeError, match="Worker interrupted"):
        run_durable(
            api,
            claim_id,
            thread_id,
            GraphStub(messages=iter([_decision_message(claim_id, 1250)])),
        )
    assert (
        postgres_client.post(
            f"/api/claims/{claim_id}/sign-off", json={"handler_id": "HND-01"}
        ).status_code
        == 409
    )
    postgres_db.execute(
        "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
        (claim_id,),
    )
    recovered = postgres_client.post(f"/api/claims/{claim_id}/start-direct")
    assert recovered.status_code == 200, recovered.text
    current = BackendApi(cast(httpx.Client, postgres_client)).for_claim(
        claim_id, recovered.json()["claim_lease_token"]
    )
    assert (
        run_durable(current, claim_id, thread_id, GraphStub(messages=iter([])))
        == "Waiting for handler sign-off."
    )
    snapshot = graph_module.build_graph(
        current, GraphStub(messages=iter([])), thread_id=thread_id, claim_id=claim_id
    ).get_state({"configurable": {"thread_id": thread_id}})
    assert snapshot.interrupts
    signed = postgres_client.post(
        f"/api/claims/{claim_id}/sign-off", json={"handler_id": "HND-01"}
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["paid_amount"] == 1250


def test_the_shared_pool_blocks_rather_than_errors_past_its_budget(
    postgres_db: Database,  # noqa: ARG001
) -> None:
    """More concurrent callers than the bounded pool size queue, never error."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    from backend.pg_pool import MAX_POOL_SIZE, get_pool  # noqa: PLC0415

    pool = get_pool(DATABASE_URL, options="-c search_path=undercover")
    concurrency = MAX_POOL_SIZE * 2
    active = 0
    peak = 0
    errors: list[Exception] = []
    lock = threading.Lock()

    def hold_one_connection() -> None:
        nonlocal active, peak
        try:
            with pool.connection() as conn:
                with lock:
                    active += 1
                    peak = max(peak, active)
                conn.execute("SELECT 1")
                time.sleep(0.05)
                with lock:
                    active -= 1
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=hold_one_connection) for _ in range(concurrency)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert peak <= MAX_POOL_SIZE


def test_copilot_conversation_survives_postgres_schema_reapplication(
    postgres_db: Database,
) -> None:
    turn = CopilotRepository(postgres_db).create_conversation(
        "HND-01", "What needs me today?"
    )

    reopened = Database(DATABASE_URL, durable=True)
    conversation = CopilotRepository(reopened).get_conversation(
        "HND-01", turn.conversation_id
    )

    assert conversation.turns[0].turn_id == turn.turn_id
    assert conversation.turns[0].status == "working"

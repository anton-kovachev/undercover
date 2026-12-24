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
from typing import cast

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
from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.database import Database
from backend.item_backfill import BackfillResult, ItemBackfillRepository
from backend.item_memory import ItemMemoryRepository, screening_fingerprint
from backend.main import create_app
from backend.seed import seed
from backend.settings import DATA_DIR, Environment, Settings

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
    app: FastAPI = create_app(settings, runner=lambda claim_id, thread_id: None)
    with TestClient(app) as client:
        client.headers.update({"X-API-Key": settings.api_key})
        yield client


class GraphStub(GenericFakeChatModel):
    """A deterministic claim model for the PostgreSQL recovery test."""

    def bind_tools(self, tools: object, **kwargs: object) -> "GraphStub":
        del tools, kwargs
        return self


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
    started = api.start_claim("CLM-1003")
    thread_id = str(started["thread_id"])

    first = run_durable(
        api,
        "CLM-1003",
        thread_id,
        GraphStub(messages=iter([_decision_message("CLM-1003", 1250)])),
        screening_llm=GraphStub(messages=iter([])),
    )
    assert first == "Waiting for handler sign-off."
    assert api.get_claim("CLM-1003")["attempt_count"] == 1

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

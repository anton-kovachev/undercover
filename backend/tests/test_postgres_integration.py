"""Opt-in integration tests against a real PostgreSQL instance.

Deliberately gated on `POSTGRES_INTEGRATION_TEST_URL` rather than the
application's own `DATABASE_URL`, so this file can never run by accident
just because a developer's `.env` configures a real (Supabase) database for
the product itself. Point it at a disposable scratch database, for example:

    POSTGRES_INTEGRATION_TEST_URL=postgresql://localhost/undercover_test \
        uv run pytest backend/tests/test_postgres_integration.py
"""

import os

import pytest

from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.database import Database
from backend.seed import seed
from backend.settings import DATA_DIR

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

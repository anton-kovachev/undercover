"""Reset cleanup leases coordinate with external memory publishers."""

import json
import time
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.api import BackendApi, BackendError
from backend.claims import now
from backend.database import Database
from backend.memory_cleanup import MemoryCleanupRepository

CLAIM_ID = "CLM-1001"


def _insert_summary_task(db: Database, task_id: str = "MEM-CLEANUP-1") -> None:
    stamp = now()
    db.execute(
        "INSERT INTO memory_tasks "
        "(task_id, claim_id, customer_id, status, payload, attempts, "
        "created_at, updated_at) VALUES (?, ?, ?, 'pending', ?, 0, ?, ?)",
        (
            task_id,
            CLAIM_ID,
            "CUS-3001",
            json.dumps({"claim_id": CLAIM_ID}),
            stamp,
            stamp,
        ),
    )


def _insert_cleanup(
    db: Database,
    cleanup_id: str = "CLEAN-1",
    task_id: str = "MEM-CLEANUP-1",
) -> None:
    db.execute(
        "INSERT INTO memory_cleanup_tasks "
        "(cleanup_id, claim_id, customer_id, summary_task_ids, item_revision, "
        "status, created_at) VALUES (?, ?, ?, ?, NULL, 'pending', ?)",
        (
            cleanup_id,
            CLAIM_ID,
            "CUS-3001",
            json.dumps([task_id]),
            now(),
        ),
    )


def test_reset_cleanup_waits_for_publishers_and_blocks_new_writes(
    client: TestClient, db: Database
) -> None:
    _insert_summary_task(db)
    api = BackendApi(cast("httpx.Client", client))
    publisher = api.acquire_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-1")
    api.renew_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-1", publisher)
    _insert_cleanup(db)

    assert api.memory_cleanup_tasks()[0]["summary_task_ids"] == ["MEM-CLEANUP-1"]
    with pytest.raises(BackendError) as fenced:
        api.renew_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-1", publisher)
    assert fenced.value.status_code == 409
    with pytest.raises(BackendError) as active:
        api.claim_memory_cleanup("CLEAN-1")
    assert active.value.status_code == 409

    db.execute("DELETE FROM memory_tasks WHERE task_id = ?", ("MEM-CLEANUP-1",))
    _insert_summary_task(db, "MEM-CLEANUP-2")
    api.release_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-1", publisher)
    cleanup = api.claim_memory_cleanup("CLEAN-1")
    with pytest.raises(BackendError) as blocked:
        api.acquire_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-2")
    assert blocked.value.status_code == 409

    api.finish_memory_cleanup("CLEAN-1", cleanup)
    with pytest.raises(BackendError) as stale:
        api.renew_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-1", publisher)
    assert stale.value.status_code == 409
    new_publisher = api.acquire_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-2")
    api.release_memory_publisher(CLAIM_ID, "summary", "MEM-CLEANUP-2", new_publisher)
    assert api.memory_cleanup_tasks() == []


def test_cleanup_lease_expiry_and_failure_remain_retryable(
    client: TestClient, db: Database
) -> None:
    _insert_cleanup(db)
    api = BackendApi(cast("httpx.Client", client))
    expired = api.claim_memory_cleanup("CLEAN-1")
    db.execute(
        "UPDATE memory_cleanup_tasks SET lease_until = ? WHERE cleanup_id = ?",
        (time.time() - 1, "CLEAN-1"),
    )

    recovered = api.claim_memory_cleanup("CLEAN-1")
    stale_response = client.post(
        "/api/memory-cleanups/CLEAN-1/done", json={"token": expired}
    )
    assert stale_response.status_code == 409

    api.finish_memory_cleanup("CLEAN-1", recovered, "ClientError: AccessDenied")
    status = api.memory_cleanup_tasks()[0]
    assert status["status"] == "pending"
    assert status["attempts"] == 2
    assert status["last_error"] == "ClientError: AccessDenied"

    final_lease = api.claim_memory_cleanup("CLEAN-1")
    api.finish_memory_cleanup("CLEAN-1", final_lease)
    response = client.get(f"/api/claims/{CLAIM_ID}/memory-cleanup")
    assert response.status_code == 200
    assert response.json()[0]["status"] == "completed"
    assert response.json()[0]["last_error"] is None


def test_cleanup_failure_rejects_raw_diagnostics(
    client: TestClient, db: Database
) -> None:
    _insert_cleanup(db)
    api = BackendApi(cast("httpx.Client", client))
    token = api.claim_memory_cleanup("CLEAN-1")
    response = client.post(
        "/api/memory-cleanups/CLEAN-1/failed",
        json={"token": token, "error": "authorization=secret"},
    )
    assert response.status_code == 422


def test_existing_cleanup_records_gain_retry_and_payload_columns(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "existing.sqlite")
    database = Database(path)
    database.execute("DROP TABLE memory_cleanup_tasks")
    database.execute(
        "CREATE TABLE memory_cleanup_tasks ("
        "cleanup_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, "
        "customer_id TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    database.execute(
        "INSERT INTO memory_cleanup_tasks "
        "(cleanup_id, claim_id, customer_id, status, created_at) "
        "VALUES (?, ?, ?, 'pending', ?)",
        ("CLEAN-REOPEN", "CLM-1001", "CUS-3001", now()),
    )
    database.close()

    migrated = Database(path)
    columns = {
        str(row["name"])
        for row in migrated.fetch_all("PRAGMA table_info(memory_cleanup_tasks)")
    }
    task = migrated.fetch_one(
        "SELECT status, attempts, summary_task_ids, item_revision "
        "FROM memory_cleanup_tasks WHERE cleanup_id = ?",
        ("CLEAN-REOPEN",),
    )

    assert {
        "attempts",
        "summary_task_ids",
        "item_revision",
        "last_error",
        "lease_token",
        "lease_until",
    }.issubset(columns)
    assert task is not None
    assert task["status"] == "pending"
    assert task["attempts"] == 0
    assert task["summary_task_ids"] is None
    assert task["item_revision"] is None
    assert MemoryCleanupRepository(migrated).pending()[0].summary_task_ids is None
    migrated.close()

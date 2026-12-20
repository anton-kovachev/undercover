"""Pending customer-memory work, queued in the same transaction as a decision."""

import json
import os
from typing import Any

from pydantic import BaseModel

from backend.claims import now
from backend.database import Database

BATCH = 50
PENDING = "pending"
DONE = "done"
SAFE_FIELDS = ("claim_type", "decision", "payout", "reason", "policy_section")


class MemoryTask(BaseModel):
    """One memory write the agent still owes for a recorded decision."""

    task_id: str
    claim_id: str
    customer_id: str
    status: str
    payload: dict[str, Any]
    attempts: int
    last_error: str | None


class MemoryFailure(BaseModel):
    """Why a memory write failed."""

    error: str


def memory_enabled() -> bool:
    """Memory is on when its bucket is configured."""
    return bool(os.getenv("UNDERCOVER_MEMORY_BUCKET"))


class MemoryTaskRepository:
    """Store and retire memory tasks."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def queue(self, claim: dict[str, Any]) -> None:
        """Queue one task per claim; a repeat leaves the first in place."""
        payload = {field: claim.get(field) for field in SAFE_FIELDS}
        payload["claim_id"] = claim["claim_id"]
        stamp = now()
        self._db.execute(
            "INSERT OR IGNORE INTO memory_tasks (task_id, claim_id, customer_id, "
            "status, payload, attempts, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (
                f"MEM-{claim['claim_id']}",
                claim["claim_id"],
                claim["customer_id"],
                PENDING,
                json.dumps(payload),
                stamp,
                stamp,
            ),
        )

    def pending(self) -> list[MemoryTask]:
        """Return the oldest pending tasks, a bounded batch."""
        rows = self._db.fetch_all(
            "SELECT * FROM memory_tasks WHERE status = ? ORDER BY created_at, task_id "
            "LIMIT ?",
            (PENDING, BATCH),
        )
        return [self._task(row) for row in rows]

    def finish(self, task_id: str, error: str | None) -> bool:
        """Mark a task done, or keep it pending with the error that stopped it."""
        cursor_rows = self._db.fetch_one(
            "SELECT 1 FROM memory_tasks WHERE task_id = ?", (task_id,)
        )
        if cursor_rows is None:
            return False
        self._db.execute(
            "UPDATE memory_tasks SET status = ?, last_error = ?, "
            "attempts = attempts + 1, updated_at = ? WHERE task_id = ?",
            (PENDING if error else DONE, error, now(), task_id),
        )
        return True

    @staticmethod
    def _task(row: Any) -> MemoryTask:  # noqa: ANN401
        return MemoryTask(
            task_id=row["task_id"],
            claim_id=row["claim_id"],
            customer_id=row["customer_id"],
            status=row["status"],
            payload=json.loads(row["payload"]),
            attempts=row["attempts"],
            last_error=row["last_error"],
        )

"""Pending customer-memory work, queued in the same transaction as a decision."""

import json
import os
import uuid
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
    legacy_allowed: bool = True


class MemoryFailure(BaseModel):
    """Why a memory write failed."""

    error: str


class LegacyMemoryHead(BaseModel):
    """Authoritative claim fields for validating an older untracked summary."""

    task_id: None = None
    claim_id: str
    customer_id: str
    payload: dict[str, Any]


def memory_enabled() -> bool:
    """Memory is on when its bucket is configured."""
    return bool(os.getenv("UNDERCOVER_MEMORY_BUCKET"))


class MemoryTaskRepository:
    """Store and retire memory tasks."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def queue(self, claim: dict[str, Any]) -> None:
        """Queue one uniquely identified generation; repeats leave it in place."""
        payload = {field: claim.get(field) for field in SAFE_FIELDS}
        payload["claim_id"] = claim["claim_id"]
        stamp = now()
        self._db.execute(
            "INSERT OR IGNORE INTO memory_tasks (task_id, claim_id, customer_id, "
            "status, payload, attempts, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (
                f"MEM-{uuid.uuid4().hex}",
                claim["claim_id"],
                claim["customer_id"],
                PENDING,
                json.dumps(payload),
                stamp,
                stamp,
            ),
        )

    def pending(self) -> list[MemoryTask]:
        """Return pending tasks whose decisions are no longer awaiting review."""
        rows = self._db.fetch_all(
            "SELECT memory_tasks.* FROM memory_tasks JOIN claims "
            "ON claims.claim_id = memory_tasks.claim_id "
            "WHERE memory_tasks.status = ? "
            "AND claims.status = 'decided' "
            "AND (claims.decision = 'decline' OR "
            "(claims.decision = 'approve' AND claims.paid_amount IS NOT NULL)) "
            "ORDER BY memory_tasks.created_at, memory_tasks.task_id "
            "LIMIT ?",
            (PENDING, BATCH),
        )
        return [self._task(row) for row in rows]

    def finish(self, task_id: str, error: str | None) -> bool:
        """Publish only a still-current eligible generation."""
        from backend.work_coordination import WorkCoordinator  # noqa: PLC0415

        with self._db.transaction():
            WorkCoordinator(self._db).lock()
            task = self._db.fetch_one(
                "SELECT claim_id FROM memory_tasks WHERE task_id = ?", (task_id,)
            )
            if task is None:
                return False
            claim_id = str(task["claim_id"])
            self._db.fetch_one(
                "UPDATE claims SET status = status WHERE claim_id = ? "
                "RETURNING claim_id",
                (claim_id,),
            )
            current = self._current(claim_id)
            if current is None or current.task_id != task_id:
                return False
            if error and current.status == DONE:
                return False
            self._db.execute(
                "UPDATE memory_tasks SET status = ?, last_error = ?, "
                "attempts = attempts + 1, updated_at = ? WHERE task_id = ?",
                (PENDING if error else DONE, error, now(), task_id),
            )
            return True

    def current(self, claim_id: str) -> MemoryTask | LegacyMemoryHead | None:
        """Return the current publication or a verifiable legacy claim."""
        task = self._current(claim_id)
        if task is not None:
            if task.status != DONE:
                return None
            reset = self._db.fetch_one(
                "SELECT 1 FROM memory_reset_markers WHERE claim_id = ?", (claim_id,)
            )
            return task.model_copy(update={"legacy_allowed": reset is None})
        row = self._db.fetch_one(
            "SELECT c.* FROM claims c WHERE c.claim_id = ? AND c.status = 'decided' "
            "AND (c.decision = 'decline' OR "
            "(c.decision = 'approve' AND c.paid_amount IS NOT NULL)) "
            "AND NOT EXISTS (SELECT 1 FROM memory_tasks m "
            "WHERE m.claim_id = c.claim_id) "
            "AND NOT EXISTS (SELECT 1 FROM memory_reset_markers r "
            "WHERE r.claim_id = c.claim_id) "
            "AND NOT EXISTS (SELECT 1 FROM evaluation_claims e "
            "WHERE e.copy_claim_id = c.claim_id)",
            (claim_id,),
        )
        if row is None:
            return None
        payload = {field: row[field] for field in SAFE_FIELDS}
        payload["claim_id"] = claim_id
        return LegacyMemoryHead(
            claim_id=claim_id, customer_id=row["customer_id"], payload=payload
        )

    def _current(self, claim_id: str) -> MemoryTask | None:
        row = self._db.fetch_one(
            "SELECT m.*, c.customer_id AS current_customer_id, "
            "c.claim_type AS current_claim_type, c.decision AS current_decision, "
            "c.payout AS current_payout, c.reason AS current_reason, "
            "c.policy_section AS current_policy_section FROM memory_tasks m "
            "JOIN claims c ON c.claim_id = m.claim_id "
            "WHERE m.claim_id = ? AND c.status = 'decided' "
            "AND (c.decision = 'decline' OR "
            "(c.decision = 'approve' AND c.paid_amount IS NOT NULL))",
            (claim_id,),
        )
        if row is None:
            return None
        task = self._task(row)
        if (
            task.customer_id != row["current_customer_id"]
            or task.payload.get("claim_id") != claim_id
            or any(
                task.payload.get(field) != row[f"current_{field}"]
                for field in SAFE_FIELDS
            )
        ):
            return None
        return task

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

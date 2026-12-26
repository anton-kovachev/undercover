"""Progress for explicitly requested historical item-memory screening."""

import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from backend.claims import now
from backend.database import Database
from backend.work_coordination import WorkCoordinator

BackfillStatus = Literal["queued", "empty", "flagged", "failed"]
LEASE_SECONDS = 1800


class BackfillLease(BaseModel):
    """Exclusive lease for one backfill operator."""

    token: str = Field(pattern=r"^[0-9a-f]{32}$")


class BackfillQueue(BackfillLease):
    """A screened claim and the backfill lease."""

    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class BackfillResult(BackfillLease):
    """Outcome of screening one historical live claim."""

    status: BackfillStatus
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    error: str


class BackfillProgress(BaseModel):
    """Persisted historical screening and pending write counts."""

    queued: int = 0
    empty: int = 0
    flagged: int = 0
    failed: int = 0
    remaining: int = 0
    pending_items: int = 0


class ItemBackfillRepository:
    """Track bounded work without modifying claims or decisions."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def acquire(self) -> BackfillLease:
        """Acquire the exclusive lease, or refuse while another operator holds it."""
        token = uuid.uuid4().hex
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            current = int(time.time())
            row = self.db.fetch_one(
                "INSERT INTO item_memory_backfill_lease (id, token, expires_at) "
                "VALUES (1, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                "token = excluded.token, expires_at = excluded.expires_at "
                "WHERE item_memory_backfill_lease.expires_at <= ? RETURNING token",
                (token, current + LEASE_SECONDS, current),
            )
        if row is None:
            raise RuntimeError("Another item-memory backfill is running.")
        return BackfillLease(token=str(row["token"]))

    def release(self, token: str) -> None:
        """Release only this operator's lease."""
        self.db.execute(
            "DELETE FROM item_memory_backfill_lease WHERE id = 1 AND token = ?",
            (token,),
        )

    def require_lease(self, token: str) -> None:
        """Lock and validate a lease within the caller's transaction."""
        statement = (
            "SELECT token, expires_at FROM item_memory_backfill_lease WHERE id = 1"
        )
        if self.db.is_postgres:
            statement += " FOR UPDATE"
        row = self.db.fetch_one(statement)
        if (
            row is None
            or row["token"] != token
            or int(row["expires_at"]) <= int(time.time())
        ):
            raise RuntimeError("The item-memory backfill lease has expired.")

    def batch(self, limit: int) -> list[str]:
        """Return live claims not completed by a previous batch."""
        rows = self.db.fetch_all(
            "SELECT claims.claim_id FROM claims "
            "LEFT JOIN item_memory_backfill AS b ON b.claim_id = claims.claim_id "
            "WHERE (b.claim_id IS NULL OR b.status = 'failed') "
            "AND NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id) "
            "ORDER BY COALESCE(b.attempts, 0), claims.claim_id LIMIT ?",
            (limit,),
        )
        return [str(row["claim_id"]) for row in rows]

    def record(self, claim_id: str, result: BackfillResult) -> None:
        """Persist a result, without overwriting an already finished result."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            self.require_lease(result.token)
            row = self.db.fetch_one(
                "SELECT claim_id FROM claims WHERE claim_id = ? AND NOT EXISTS "
                "(SELECT 1 FROM evaluation_claims "
                "WHERE copy_claim_id = claims.claim_id)",
                (claim_id,),
            )
            if row is None:
                raise ValueError("Live claim not found.")
            self.db.execute(
                "INSERT INTO item_memory_backfill "
                "(claim_id, status, fingerprint, error, attempts, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?) "
                "ON CONFLICT (claim_id) DO UPDATE SET "
                "status = excluded.status, fingerprint = excluded.fingerprint, "
                "error = excluded.error, attempts = item_memory_backfill.attempts + 1, "
                "updated_at = excluded.updated_at "
                "WHERE item_memory_backfill.status = 'failed'",
                (claim_id, result.status, result.fingerprint, result.error, now()),
            )

    def progress(self) -> BackfillProgress:
        """Count historical outcomes and pending item writes."""
        counts = {
            str(row["status"]): int(row["n"])
            for row in self.db.fetch_all(
                "SELECT status, COUNT(*) AS n FROM item_memory_backfill GROUP BY status"
            )
        }
        pending = self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM item_memory_tasks WHERE status = 'pending'"
        )
        remaining = self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM claims "
            "LEFT JOIN item_memory_backfill AS b ON b.claim_id = claims.claim_id "
            "WHERE (b.claim_id IS NULL OR b.status = 'failed') "
            "AND NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id)"
        )
        return BackfillProgress(
            **counts,
            remaining=int(remaining["n"]) if remaining else 0,
            pending_items=int(pending["n"]) if pending else 0,
        )

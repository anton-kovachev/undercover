"""Transactional claim-worker capabilities.

The caller must validate the worker's eligibility and perform claim state changes
in the same transaction as issuing or validating a capability.
"""

import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from backend.database import Database
from backend.work_coordination import WorkCoordinator, WorkLease
from backend.workflow import WorkflowError

ClaimOwnerKind = Literal["direct", "resume", "dispatch", "evaluation", "round"]
STALE_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class ClaimCapability:
    """A claim-specific, backend-issued ownership generation."""

    claim_id: str
    token: str


class ClaimCoordinator:
    """Serialize claim ownership with the global work slot and claim row."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._clock = clock
        self._work = WorkCoordinator(db, clock)

    def initialize(self) -> None:
        """Create the capability table before issuing any claim work."""
        self._work.initialize()
        with self._db.transaction():
            if self._db.is_postgres:
                self._db.fetch_one("SELECT pg_advisory_xact_lock(638755836494)")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS claim_work_capabilities ("
                "claim_id TEXT PRIMARY KEY, token TEXT NOT NULL, "
                "kind TEXT NOT NULL, work_id TEXT, work_token TEXT, "
                "heartbeat_at_us BIGINT NOT NULL)"
            )

    def _time_us(self) -> int:
        current = self._clock()
        if current.utcoffset() is None:
            raise ValueError("The coordination clock must be timezone-aware")
        return int(current.timestamp() * 1_000_000)

    def _lock_claim(self, claim_id: str) -> None:
        self._work.lock()
        row = self._db.fetch_one(
            "UPDATE claims SET status = status WHERE claim_id = ? RETURNING claim_id",
            (claim_id,),
        )
        if row is None:
            raise WorkflowError(404, "The claim does not exist")

    def _parent_is_current(self, row: sqlite3.Row) -> bool:
        data = dict(row)
        kind = str(data["kind"])
        if kind in {"direct", "resume"}:
            return True
        current = self._work.current()
        if current is None or (
            current.kind != kind
            or current.work_id != data["work_id"]
            or current.token != data["work_token"]
        ):
            return False
        last = max(current.started_at_us, current.heartbeat_at_us or 0)
        if self._time_us() - last >= int(STALE_AFTER.total_seconds() * 1_000_000):
            return False
        table, key = {
            "dispatch": ("harness_runs", "run_id"),
            "evaluation": ("evaluations", "evaluation_id"),
            "round": ("improvement_rounds", "round_id"),
        }[kind]
        record = self._db.fetch_one(
            f"SELECT status FROM {table} WHERE {key} = ?",  # noqa: S608
            (current.work_id,),
        )
        allowed = {"running", "evaluating"} if kind == "round" else {"running"}
        return record is not None and record["status"] in allowed

    def _fresh(self, row: sqlite3.Row) -> bool:
        data = dict(row)
        cutoff = self._time_us() - int(STALE_AFTER.total_seconds() * 1_000_000)
        return int(data["heartbeat_at_us"]) > cutoff and self._parent_is_current(row)

    def issue(
        self,
        claim_id: str,
        kind: ClaimOwnerKind,
        parent: WorkLease | None = None,
    ) -> ClaimCapability:
        """Issue only if the existing claim capability has expired or lost its parent.

        Direct and resume callers must establish eligibility in that transaction.
        """
        if kind not in {"direct", "resume", "dispatch", "evaluation", "round"}:
            raise ValueError("Invalid claim owner kind")
        if (kind in {"direct", "resume"}) != (parent is None):
            raise ValueError("Global claim work requires its parent lease")
        self._lock_claim(claim_id)
        legacy = self._db.fetch_one(
            "SELECT heartbeat_at FROM claim_resume_leases WHERE claim_id = ?",
            (claim_id,),
        )
        cutoff = (self._clock() - STALE_AFTER).isoformat()
        if legacy is not None and legacy["heartbeat_at"] >= cutoff:
            raise WorkflowError(409, "The claim has an active resume lease")
        if parent is not None:
            if parent.kind != kind:
                raise ValueError("The claim owner does not match its parent")
            self._work.require_active(parent)
            if kind == "dispatch":
                member = self._db.fetch_one(
                    "SELECT 1 FROM harness_todos WHERE run_id = ? AND claim_id = ? "
                    "AND status IN ('to_do', 'in_progress')",
                    (parent.work_id, claim_id),
                )
            elif kind == "evaluation":
                member = self._db.fetch_one(
                    "SELECT 1 FROM evaluation_claims "
                    "WHERE evaluation_id = ? AND copy_claim_id = ?",
                    (parent.work_id, claim_id),
                )
            else:
                member = self._db.fetch_one(
                    "SELECT 1 FROM evaluation_claims c JOIN evaluations e "
                    "ON e.evaluation_id = c.evaluation_id "
                    "WHERE e.round_id = ? AND e.status = 'running' "
                    "AND c.copy_claim_id = ?",
                    (parent.work_id, claim_id),
                )
            if member is None:
                raise WorkflowError(409, "The claim does not belong to this work")
        current = self._db.fetch_one(
            "SELECT * FROM claim_work_capabilities WHERE claim_id = ?", (claim_id,)
        )
        if current is not None and self._fresh(current):
            raise WorkflowError(409, "The claim is already owned")
        token = secrets.token_urlsafe(32)
        self._db.execute(
            "INSERT INTO claim_work_capabilities "
            "(claim_id, token, kind, work_id, work_token, heartbeat_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (claim_id) DO UPDATE SET "
            "token = excluded.token, kind = excluded.kind, "
            "work_id = excluded.work_id, work_token = excluded.work_token, "
            "heartbeat_at_us = excluded.heartbeat_at_us",
            (
                claim_id,
                token,
                kind,
                parent.work_id if parent else None,
                parent.token if parent else None,
                self._time_us(),
            ),
        )
        return ClaimCapability(claim_id, token)

    def require_current(self, claim_id: str, token: str) -> None:
        """Lock and validate a capability alongside the caller's business write."""
        self._lock_claim(claim_id)
        row = self._db.fetch_one(
            "SELECT * FROM claim_work_capabilities WHERE claim_id = ? AND token = ?",
            (claim_id, token),
        )
        if row is None or not self._fresh(row):
            raise WorkflowError(409, "The claim capability is not current")

    def heartbeat(self, claim_id: str, token: str) -> None:
        """Renew a claim capability only while its parent work remains current."""
        self.require_current(claim_id, token)
        now = self._time_us()
        self._db.execute(
            "UPDATE claim_work_capabilities SET heartbeat_at_us = CASE "
            "WHEN heartbeat_at_us < ? THEN ? ELSE heartbeat_at_us END "
            "WHERE claim_id = ? AND token = ?",
            (now, now, claim_id, token),
        )

    def invalidate(self, claim_id: str) -> None:
        """Fence a worker during a handler-owned claim transition."""
        self._lock_claim(claim_id)
        self._db.execute(
            "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
            (claim_id,),
        )

    def release(self, claim_id: str, token: str) -> bool:
        """Release only this capability generation."""
        self._lock_claim(claim_id)
        row = self._db.fetch_one(
            "DELETE FROM claim_work_capabilities WHERE claim_id = ? AND token = ? "
            "RETURNING claim_id",
            (claim_id, token),
        )
        return row is not None

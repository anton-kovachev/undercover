"""Backend-owned lease for one dispatch, evaluation, or improvement round.

Initialize explicitly before accepting work. All other methods must be called
inside the caller's Database.transaction(), including any related run or round
writes. The stale-work callback must use that same transaction and connection.
Only commit owner-specific state changes when the lease operation succeeds.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from backend.database import Database
from backend.workflow import WorkflowError

WorkKind = Literal["dispatch", "evaluation", "round"]
STALE_AFTER = timedelta(minutes=5)
STALE_REASON = "The agent stopped answering"
_KINDS = ("dispatch", "evaluation", "round")


@dataclass(frozen=True)
class WorkLease:
    """A specific generation of ownership, including its fencing token."""

    kind: WorkKind
    work_id: str
    token: str
    started_at_us: int
    heartbeat_at_us: int | None


@dataclass(frozen=True)
class ClaimResult:
    """The acquired lease, or the existing lease preventing a claim."""

    acquired: bool
    work: WorkLease


class WorkCoordinator:
    """Coordinate global work using a single database row."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._clock = clock

    def initialize(self) -> None:
        """Create the table and singleton before serving requests; safe to repeat."""
        with self._db.transaction():
            if self._db.is_postgres:
                self._db.fetch_one("SELECT pg_advisory_xact_lock(638755836493)")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS work_coordination ("
                "singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1), "
                "kind TEXT, work_id TEXT, token TEXT, "
                "started_at_us BIGINT, heartbeat_at_us BIGINT, "
                "last_stop_reason TEXT)"
            )
            self._db.execute(
                "INSERT INTO work_coordination (singleton_id) VALUES (1) "
                "ON CONFLICT (singleton_id) DO NOTHING"
            )

    def _time_us(self) -> int:
        current = self._clock()
        if current.utcoffset() is None:
            raise ValueError("The coordination clock must be timezone-aware.")
        return int(current.timestamp() * 1_000_000)

    def current(self) -> WorkLease | None:
        """Read the current lease; this does not lock or reclaim it."""
        row = self._db.fetch_one(
            "SELECT kind, work_id, token, started_at_us, heartbeat_at_us "
            "FROM work_coordination WHERE singleton_id = 1"
        )
        if row is None:
            raise RuntimeError("Work coordination has not been initialized.")
        if row["kind"] is None:
            return None
        return WorkLease(
            kind=cast(WorkKind, str(row["kind"])),
            work_id=str(row["work_id"]),
            token=str(row["token"]),
            started_at_us=int(row["started_at_us"]),
            heartbeat_at_us=(
                int(row["heartbeat_at_us"])
                if row["heartbeat_at_us"] is not None
                else None
            ),
        )

    def claim(
        self,
        kind: WorkKind,
        work_id: str,
        stop_stale: Callable[[WorkLease, str], None],
    ) -> ClaimResult:
        """Claim work, stopping any stale owner in the caller's transaction."""
        if kind not in _KINDS or not work_id:
            raise ValueError("A valid work kind and nonempty work ID are required.")
        self._lock()
        current = self.current()
        now_us = self._time_us()
        if current is not None:
            last_us = max(
                current.started_at_us,
                current.heartbeat_at_us
                if current.heartbeat_at_us is not None
                else current.started_at_us,
            )
            if now_us - last_us < int(STALE_AFTER.total_seconds() * 1_000_000):
                return ClaimResult(acquired=False, work=current)
            stop_stale(current, STALE_REASON)
        token = uuid.uuid4().hex
        self._db.execute(
            "UPDATE work_coordination SET kind = ?, work_id = ?, token = ?, "
            "started_at_us = ?, heartbeat_at_us = NULL, "
            "last_stop_reason = CASE WHEN ? THEN ? ELSE last_stop_reason END "
            "WHERE singleton_id = 1",
            (kind, work_id, token, now_us, current is not None, STALE_REASON),
        )
        return ClaimResult(
            acquired=True,
            work=WorkLease(kind, work_id, token, now_us, None),
        )

    def _lock(self) -> None:
        locked = self._db.fetch_one(
            "UPDATE work_coordination SET singleton_id = singleton_id "
            "WHERE singleton_id = 1 RETURNING singleton_id"
        )
        if locked is None:
            raise RuntimeError("Work coordination has not been initialized.")

    def lock(self) -> None:
        """Serialize a related state transition with global work starts."""
        self._lock()

    def heartbeat(self, lease: WorkLease) -> bool:
        """Renew a still-fresh lease only for its original owner."""
        self._lock()
        now_us = self._time_us()
        cutoff = now_us - int(STALE_AFTER.total_seconds() * 1_000_000)
        row = self._db.fetch_one(
            "UPDATE work_coordination SET heartbeat_at_us = CASE "
            "WHEN heartbeat_at_us IS NULL OR heartbeat_at_us < ? THEN ? "
            "ELSE heartbeat_at_us END "
            "WHERE singleton_id = 1 AND kind = ? AND work_id = ? AND token = ? "
            "AND (started_at_us > ? OR heartbeat_at_us > ?) RETURNING singleton_id",
            (now_us, now_us, lease.kind, lease.work_id, lease.token, cutoff, cutoff),
        )
        return row is not None

    def require_active(self, lease: WorkLease) -> None:
        """Lock and validate an active owner within the caller's transaction."""
        if not self.heartbeat(lease):
            raise WorkflowError(409, "The work lease is not current")
        statements = {
            "dispatch": "SELECT status FROM harness_runs WHERE run_id = ?",
            "evaluation": "SELECT status FROM evaluations WHERE evaluation_id = ?",
            "round": "SELECT status FROM improvement_rounds WHERE round_id = ?",
        }
        row = self._db.fetch_one(statements[lease.kind], (lease.work_id,))
        allowed = {"running", "evaluating"} if lease.kind == "round" else {"running"}
        if row is None or row["status"] not in allowed:
            raise WorkflowError(409, "The work is not active")

    def release(self, lease: WorkLease) -> bool:
        """Release only this generation of ownership."""
        row = self._db.fetch_one(
            "UPDATE work_coordination SET kind = NULL, work_id = NULL, token = NULL, "
            "started_at_us = NULL, heartbeat_at_us = NULL "
            "WHERE singleton_id = 1 AND kind = ? AND work_id = ? AND token = ? "
            "RETURNING singleton_id",
            (lease.kind, lease.work_id, lease.token),
        )
        return row is not None


class WorkBusy(Exception):
    """Another global work item owns the slot."""

    def __init__(self, work: WorkLease) -> None:
        self.work = work
        super().__init__(f"{work.kind} {work.work_id} is already running")


class CoordinatedWork:
    """Coordinate work state with the slot in a caller-owned transaction."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.leases = WorkCoordinator(db)

    def claim(self, kind: WorkKind, work_id: str) -> WorkLease:
        """Reserve the slot and stop stale work before returning its new lease."""
        result = self.leases.claim(kind, work_id, self.stop)
        if not result.acquired:
            raise WorkBusy(result.work)
        return result.work

    def stop(self, work: WorkLease, reason: str) -> None:
        """Stop just the named run or round, including its running evaluations."""
        timestamp = datetime.now(UTC).isoformat(timespec="seconds")
        if work.kind == "dispatch":
            self.db.execute(
                "UPDATE harness_runs SET status = 'stopped', summary = ?, "
                "updated_at = ? WHERE run_id = ? AND status IN ('planned', 'running')",
                (reason, timestamp, work.work_id),
            )
            self._recover_dispatch_claims(work.work_id)
        elif work.kind == "evaluation":
            self.db.execute(
                "UPDATE evaluations SET status = 'stopped', summary = ?, "
                "completed_at = ? WHERE evaluation_id = ? "
                "AND round_id IS NULL AND status IN ('planned', 'running')",
                (reason, timestamp, work.work_id),
            )
        else:
            self.db.execute(
                "UPDATE improvement_rounds SET status = 'stopped', error_reason = ?, "
                "updated_at = ? WHERE round_id = ? "
                "AND status NOT IN ('finished', 'stopped', 'error')",
                (reason, timestamp, work.work_id),
            )
            self.db.execute(
                "UPDATE evaluations SET status = 'stopped', summary = ?, "
                "completed_at = ? WHERE round_id = ? "
                "AND status IN ('planned', 'running')",
                (reason, timestamp, work.work_id),
            )

    def _recover_dispatch_claims(self, run_id: str) -> None:
        rows = self.db.fetch_all(
            "SELECT claim_id FROM harness_todos WHERE run_id = ? "
            "AND status = 'in_progress' ORDER BY claim_id",
            (run_id,),
        )
        for row in rows:
            claim_id = str(row["claim_id"])
            self.db.fetch_one(
                "UPDATE claims SET status = status WHERE claim_id = ? "
                "AND status = 'in_progress' RETURNING claim_id",
                (claim_id,),
            )
            self.db.execute(
                "UPDATE claims SET status = 'waiting' WHERE claim_id = ? "
                "AND status = 'in_progress' "
                "AND EXISTS (SELECT 1 FROM harness_runs "
                "WHERE run_id = ? AND status = 'stopped') "
                "AND NOT EXISTS (SELECT 1 FROM claim_resume_leases "
                "WHERE claim_resume_leases.claim_id = claims.claim_id)",
                (claim_id, run_id),
            )

    def fail_delivery(self, work: WorkLease, reason: str) -> None:
        """Stop and release only the lease whose delivery definitely failed."""
        with self.db.transaction():
            if self.leases.release(work):
                self.stop(work, reason)

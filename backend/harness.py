"""Persistence and scheduling rules for queue harness runs."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from backend.claims import ClaimRepository, now
from backend.database import Database
from backend.models import (
    AvailableClaim,
    ClaimStatus,
    HarnessActivity,
    HarnessRun,
    HarnessTodo,
    RunStatus,
    TodoStatus,
)
from backend.work_coordination import WorkCoordinator, WorkLease
from backend.workflow import CONFLICT, UNPROCESSABLE, WorkflowError

MAX_AUTOMATIC_FAILURES = 2


class HarnessRepository:
    """Stores queue runs, their to-do lists and observable activity."""

    def __init__(
        self,
        db: Database,
        claims: ClaimRepository,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_automatic_failures: int = MAX_AUTOMATIC_FAILURES,
    ) -> None:
        self._db = db
        self._claims = claims
        self._clock = clock
        self._max_automatic_failures = max_automatic_failures

    def start(self, claim_cap: int) -> HarnessRun:
        """Create one active run with up to the requested eligible claims."""
        with self._db.transaction():
            run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
            self.start_in_transaction(run_id, claim_cap, 1)
        return self.get(run_id)

    def start_in_transaction(
        self,
        run_id: str,
        claim_cap: int,
        concurrency: int,
        *,
        claim_ids: set[str] | None = None,
    ) -> HarnessRun:
        """Create a run while the caller owns the coordination transaction."""
        active = self._db.fetch_one(
            "SELECT run_id FROM harness_runs WHERE status IN (?, ?, ?) "
            "ORDER BY created_at DESC LIMIT 1",
            (RunStatus.PLANNED, RunStatus.RUNNING, RunStatus.PAUSED),
        )
        if active is not None:
            raise WorkflowError(CONFLICT, "A harness run is already active")
        available = self.available_claims()
        if claim_ids is not None:
            available = [claim for claim in available if claim.claim_id in claim_ids]
        if claim_cap > len(available):
            raise WorkflowError(
                UNPROCESSABLE,
                f"The cap cannot exceed the {len(available)} available claims",
            )
        claims = available[:claim_cap]
        if not claims:
            raise WorkflowError(CONFLICT, "There are no waiting claims to run")
        timestamp = now()
        self._db.execute(
            "INSERT INTO harness_runs "
            "(run_id, status, claim_cap, created_at, updated_at, "
            "configuration_version, concurrency) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                RunStatus.RUNNING,
                claim_cap,
                timestamp,
                timestamp,
                self._current_configuration_version(),
                concurrency,
            ),
        )
        for claim in claims:
            self._db.execute(
                "INSERT INTO harness_todos "
                "(run_id, claim_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, claim.claim_id, TodoStatus.TO_DO, timestamp, timestamp),
            )
        self._add_activity(
            run_id, None, "coordinator", "run_started", "Queue run started"
        )
        return self.get(run_id)

    def _current_configuration_version(self) -> int:
        row = self._db.fetch_one(
            "SELECT version FROM agent_configurations WHERE is_current = ?", (True,)
        )
        return int(row["version"]) if row else 1

    def available_claims(self) -> list[AvailableClaim]:
        """Return waiting, sent-back and stale leased claims eligible for work."""
        cutoff = (self._clock() - timedelta(minutes=5)).isoformat()
        rows = self._db.fetch_all(
            "SELECT claims.claim_id, claim_harness.next_attempt_at, "
            "claims.status, claims.submitted_on, claims.thread_id "
            "FROM claims LEFT JOIN claim_harness "
            "ON claims.claim_id = claim_harness.claim_id "
            "WHERE (claims.status IN ('waiting', 'sent_back') OR "
            "(claims.status = 'in_progress' AND EXISTS "
            "(SELECT 1 FROM claim_resume_leases WHERE "
            "claim_resume_leases.claim_id = claims.claim_id "
            "AND claim_resume_leases.heartbeat_at < ?))) "
            "AND NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id) "
            "AND COALESCE(claim_harness.retry_disabled, 0) = 0 "
            "AND (claim_harness.next_attempt_at IS NULL "
            "OR claim_harness.next_attempt_at <= ?) "
            "ORDER BY claims.submitted_on, claims.claim_id",
            (cutoff, now()),
        )
        return [AvailableClaim.model_validate(dict(row)) for row in rows]

    def get_current(self) -> HarnessRun | None:
        """Return the newest harness run, if one has been started."""
        row = self._db.fetch_one(
            "SELECT run_id FROM harness_runs ORDER BY created_at DESC LIMIT 1"
        )
        return self.get(str(row["run_id"])) if row else None

    def get(self, run_id: str) -> HarnessRun:
        """Return one run with its ordered to-do list."""
        row = self._db.fetch_one(
            "SELECT * FROM harness_runs WHERE run_id = ?", (run_id,)
        )
        if row is None:
            raise WorkflowError(404, f"Harness run {run_id} not found")
        values = dict(row)
        values["todos"] = self.todos(run_id)
        return HarnessRun.model_validate(values)

    def todos(self, run_id: str) -> list[HarnessTodo]:
        """Return a run's claims in planned order."""
        rows = self._db.fetch_all(
            "SELECT claim_id, status, outcome, created_at, updated_at "
            "FROM harness_todos WHERE run_id = ? ORDER BY todo_id",
            (run_id,),
        )
        return [HarnessTodo.model_validate(dict(row)) for row in rows]

    def activity(self, run_id: str) -> list[HarnessActivity]:
        """Return activity for one run in event order."""
        rows = self._db.fetch_all(
            "SELECT * FROM harness_activity WHERE run_id = ? ORDER BY activity_id",
            (run_id,),
        )
        return [HarnessActivity.model_validate(dict(row)) for row in rows]

    def record_activity(
        self, run_id: str, claim_id: str | None, source: str, kind: str, message: str
    ) -> HarnessActivity:
        """Record one coordinator or claim-worker activity entry."""
        if (
            self._db.fetch_one("SELECT 1 FROM harness_runs WHERE run_id = ?", (run_id,))
            is None
        ):
            raise WorkflowError(404, f"Harness run {run_id} not found")
        return self._add_activity(run_id, claim_id, source, kind, message)

    def _require_owner(self, run_id: str, lease_token: str | None) -> None:
        if lease_token is not None:
            WorkCoordinator(self._db).require_active(
                WorkLease("dispatch", run_id, lease_token, 0, None)
            )

    def begin_claim(
        self, run_id: str, claim_id: str, lease_token: str | None = None
    ) -> None:
        """Mark one planned claim as in progress."""
        with self._db.transaction():
            self._require_owner(run_id, lease_token)
            self._require_todo(run_id, claim_id, TodoStatus.TO_DO)
            self._claims.clear_error(claim_id)
            self._claims.set_status(claim_id, ClaimStatus.IN_PROGRESS)
            self._set_todo(run_id, claim_id, TodoStatus.IN_PROGRESS, None)
            self._add_activity(
                run_id, claim_id, "coordinator", "claim_started", "Claim work started"
            )

    def finish_claim(
        self, run_id: str, claim_id: str, outcome: str, lease_token: str | None = None
    ) -> None:
        """Mark a claim's to-do item done after the worker reaches an outcome."""
        with self._db.transaction():
            self._require_owner(run_id, lease_token)
            self._require_todo(run_id, claim_id, TodoStatus.IN_PROGRESS)
            self._set_todo(run_id, claim_id, TodoStatus.DONE, outcome)
            self._add_activity(run_id, claim_id, "coordinator", "claim_done", outcome)

    def retry_claim(
        self, run_id: str, claim_id: str, reason: str, lease_token: str | None = None
    ) -> None:
        """Return a failed claim to waiting with an exponential retry delay."""
        with self._db.transaction():
            self._require_owner(run_id, lease_token)
            self._require_todo(run_id, claim_id, TodoStatus.IN_PROGRESS)
            row = self._db.fetch_one(
                "SELECT attempt_count FROM claim_harness WHERE claim_id = ?",
                (claim_id,),
            )
            attempts = (int(row["attempt_count"]) if row else 0) + 1
            if attempts >= self._max_automatic_failures:
                self._leave_for_handler(run_id, claim_id, reason, attempts)
                return
            next_attempt = (self._clock() + timedelta(minutes=2**attempts)).isoformat(
                timespec="seconds"
            )
            self._db.execute(
                "INSERT INTO claim_harness "
                "(claim_id, attempt_count, next_attempt_at, retry_disabled, "
                "failure_reason) "
                "VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT(claim_id) DO UPDATE SET "
                "attempt_count = excluded.attempt_count, "
                "next_attempt_at = excluded.next_attempt_at, "
                "retry_disabled = excluded.retry_disabled, "
                "failure_reason = excluded.failure_reason",
                (claim_id, attempts, next_attempt, reason),
            )
            self._claims.save_error(claim_id, reason)
            self._set_todo(
                run_id, claim_id, TodoStatus.TO_DO, f"Retry scheduled: {reason}"
            )
            self._add_activity(
                run_id, claim_id, "coordinator", "retry_scheduled", reason
            )

    def leave_for_handler(
        self, run_id: str, claim_id: str, reason: str, lease_token: str | None = None
    ) -> None:
        """Stop automatic retries for a claim and leave it visible to handlers."""
        with self._db.transaction():
            self._require_owner(run_id, lease_token)
            todo = self._todo(run_id, claim_id)
            if todo is None:
                raise WorkflowError(404, f"Claim {claim_id} is not in run {run_id}")
            attempts = self._attempts(claim_id)
            self._leave_for_handler(run_id, claim_id, reason, attempts)

    def complete(self, run_id: str, summary: str) -> HarnessRun:
        """Persist the final handler summary once no work remains in progress."""
        with self._db.transaction():
            self.complete_in_transaction(run_id, summary)
        return self.get(run_id)

    def complete_in_transaction(self, run_id: str, summary: str) -> HarnessRun:
        """Complete a run in the caller's coordination transaction."""
        run = self.get(run_id)
        if run.status != RunStatus.RUNNING:
            raise WorkflowError(CONFLICT, f"The run is {run.status}, not running")
        if any(
            todo.status in (TodoStatus.IN_PROGRESS, TodoStatus.TO_DO)
            for todo in run.todos
        ):
            raise WorkflowError(
                CONFLICT, "The run still has unprocessed or in-progress claims"
            )
        timestamp = now()
        updated = self._db.fetch_one(
            "UPDATE harness_runs SET status = ?, summary = ?, updated_at = ? "
            "WHERE run_id = ? AND status = ? RETURNING run_id",
            (RunStatus.COMPLETED, summary, timestamp, run_id, RunStatus.RUNNING),
        )
        if updated is None:
            raise WorkflowError(CONFLICT, "The run is no longer running")
        self._add_activity(run_id, None, "coordinator", "run_completed", summary)
        return self.get(run_id)

    def pause(self, run_id: str) -> HarnessRun:
        """Pause a running queue run without clearing claim checkpoints."""
        with self._db.transaction():
            self.pause_in_transaction(run_id)
        return self.get(run_id)

    def pause_in_transaction(self, run_id: str) -> HarnessRun:
        """Pause within the caller's coordination transaction."""
        self._require_run_status(run_id, RunStatus.RUNNING)
        timestamp = now()
        self._db.execute(
            "UPDATE harness_runs SET status = ?, updated_at = ? WHERE run_id = ?",
            (RunStatus.PAUSED, timestamp, run_id),
        )
        self._add_activity(
            run_id, None, "coordinator", "run_paused", "Queue run paused"
        )
        return self.get(run_id)

    def resume(self, run_id: str) -> HarnessRun:
        """Resume a paused queue run from its saved claim checkpoints."""
        with self._db.transaction():
            self.resume_in_transaction(run_id, 1)
        return self.get(run_id)

    def resume_in_transaction(self, run_id: str, concurrency: int) -> HarnessRun:
        """Resume under the caller's coordination transaction."""
        self._require_run_status(run_id, RunStatus.PAUSED)
        timestamp = now()
        self._db.execute(
            "UPDATE harness_runs SET status = ?, updated_at = ?, concurrency = ? "
            "WHERE run_id = ?",
            (RunStatus.RUNNING, timestamp, concurrency, run_id),
        )
        self._add_activity(
            run_id, None, "coordinator", "run_resumed", "Queue run resumed"
        )
        return self.get(run_id)

    def cancel(self, run_id: str) -> HarnessRun:
        """Cancel a queue run and stop all unfinished run to-dos."""
        with self._db.transaction():
            run = self.get(run_id)
            if run.status not in {
                RunStatus.PLANNED,
                RunStatus.RUNNING,
                RunStatus.PAUSED,
            }:
                raise WorkflowError(
                    CONFLICT, f"Cannot cancel a run that is {run.status}"
                )
            timestamp = now()
            self._db.execute(
                "UPDATE harness_runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (RunStatus.CANCELLED, timestamp, run_id),
            )
            self._db.execute(
                "UPDATE harness_todos SET status = ?, outcome = ?, updated_at = ? "
                "WHERE run_id = ? AND status IN (?, ?)",
                (
                    TodoStatus.CANCELLED,
                    "Cancelled by handler",
                    timestamp,
                    run_id,
                    TodoStatus.TO_DO,
                    TodoStatus.IN_PROGRESS,
                ),
            )
            self._add_activity(
                run_id, None, "coordinator", "run_cancelled", "Queue run cancelled"
            )
        return self.get(run_id)

    def _todo(self, run_id: str, claim_id: str) -> HarnessTodo | None:
        row = self._db.fetch_one(
            "SELECT claim_id, status, outcome, created_at, updated_at "
            "FROM harness_todos WHERE run_id = ? AND claim_id = ?",
            (run_id, claim_id),
        )
        return HarnessTodo.model_validate(dict(row)) if row else None

    def _require_run_status(self, run_id: str, expected: RunStatus) -> HarnessRun:
        """Require a run to have one exact status."""
        run = self.get(run_id)
        if run.status is not expected:
            raise WorkflowError(CONFLICT, f"The run is {run.status}, not {expected}")
        return run

    def _require_todo(
        self, run_id: str, claim_id: str, expected: TodoStatus
    ) -> HarnessTodo:
        todo = self._todo(run_id, claim_id)
        if todo is None:
            raise WorkflowError(404, f"Claim {claim_id} is not in run {run_id}")
        if todo.status is not expected:
            raise WorkflowError(
                CONFLICT, f"Claim {claim_id} is {todo.status}, not {expected}"
            )
        return todo

    def _set_todo(
        self, run_id: str, claim_id: str, status: TodoStatus, outcome: str | None
    ) -> None:
        self._db.execute(
            "UPDATE harness_todos SET status = ?, outcome = ?, updated_at = ? "
            "WHERE run_id = ? AND claim_id = ?",
            (status, outcome, now(), run_id, claim_id),
        )

    def _attempts(self, claim_id: str) -> int:
        row = self._db.fetch_one(
            "SELECT attempt_count FROM claim_harness WHERE claim_id = ?", (claim_id,)
        )
        return int(row["attempt_count"]) if row else 0

    def _leave_for_handler(
        self, run_id: str, claim_id: str, reason: str, attempts: int
    ) -> None:
        self._db.execute(
            "INSERT INTO claim_harness "
            "(claim_id, attempt_count, retry_disabled, failure_reason) "
            "VALUES (?, ?, 1, ?) "
            "ON CONFLICT(claim_id) DO UPDATE SET "
            "attempt_count = excluded.attempt_count, retry_disabled = 1, "
            "failure_reason = excluded.failure_reason, next_attempt_at = NULL",
            (claim_id, attempts, reason),
        )
        self._claims.save_error(claim_id, reason)
        self._set_todo(run_id, claim_id, TodoStatus.LEFT_FOR_HANDLER, reason)
        self._add_activity(run_id, claim_id, "coordinator", "left_for_handler", reason)

    def _add_activity(
        self, run_id: str, claim_id: str | None, source: str, kind: str, message: str
    ) -> HarnessActivity:
        timestamp = now()
        activity_id = self._db.execute(
            "INSERT INTO harness_activity "
            "(run_id, claim_id, source, kind, message, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, claim_id, source, kind, message, timestamp),
        )
        return HarnessActivity(
            activity_id=activity_id,
            run_id=run_id,
            claim_id=claim_id,
            source=source,
            kind=kind,
            message=message,
            created_at=timestamp,
        )

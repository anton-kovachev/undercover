"""Reset cleanup work and leases that fence memory publishers."""

import json
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.database import Database
from backend.work_coordination import WorkCoordinator

CLEANUP_LEASE_SECONDS = 1800
PUBLISH_LEASE_SECONDS = 1800
BATCH = 50


class MemoryCleanupTask(BaseModel):
    """One reset's physical cleanup work."""

    cleanup_id: str
    claim_id: str
    customer_id: str
    summary_task_ids: list[str] | None
    item_revision: int | None
    status: str
    created_at: str
    attempts: int
    last_error: str | None


class MemoryCleanupLease(BaseModel):
    """A temporary lease for one cleanup worker."""

    token: str = Field(repr=False)


class MemoryPublisherLeaseRequest(BaseModel):
    """The generation a summary or item-memory writer is publishing."""

    claim_id: str
    kind: Literal["summary", "items"]
    publisher_id: str
    revision: int | None


class MemoryPublisherLease(BaseModel):
    """A temporary lease held across external memory writes."""

    token: str = Field(repr=False)


class MemoryPublisherReleaseRequest(BaseModel):
    """The lease proof required to release a publisher."""

    claim_id: str
    publisher_id: str
    kind: Literal["summary", "items"]
    revision: int | None
    token: str = Field(min_length=1, repr=False)


class MemoryCleanupRepository:
    """Claim cleanup work and prevent reset races with external publishers."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def pending(self) -> list[MemoryCleanupTask]:
        """Return a bounded list of cleanup jobs not yet completed."""
        rows = self.db.fetch_all(
            "SELECT * FROM memory_cleanup_tasks WHERE status <> 'completed' "
            "ORDER BY created_at, cleanup_id LIMIT ?",
            (BATCH,),
        )
        return [self._task(row) for row in rows]

    def for_claim(self, claim_id: str) -> list[MemoryCleanupTask]:
        """Return every cleanup attempt for the handler's claim view."""
        rows = self.db.fetch_all(
            "SELECT * FROM memory_cleanup_tasks WHERE claim_id = ? "
            "ORDER BY created_at, cleanup_id",
            (claim_id,),
        )
        return [self._task(row) for row in rows]

    def claim(self, cleanup_id: str) -> MemoryCleanupLease | None:
        """Claim a job unless another worker or publisher is still active."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            row = self.db.fetch_one(
                "SELECT * FROM memory_cleanup_tasks WHERE cleanup_id = ?",
                (cleanup_id,),
            )
            if row is None or row["status"] == "completed":
                return None
            now = time.time()
            if (
                row["status"] == "running"
                and row["lease_until"] is not None
                and float(row["lease_until"]) > now
            ):
                return None
            active_writer = self.db.fetch_one(
                "SELECT 1 FROM memory_publish_leases WHERE claim_id = ? "
                "AND expires_at > ? LIMIT 1",
                (row["claim_id"], now),
            )
            if active_writer is not None:
                return None
            token = uuid.uuid4().hex
            self.db.execute(
                "UPDATE memory_cleanup_tasks SET status = 'running', "
                "attempts = attempts + 1, last_error = NULL, lease_token = ?, "
                "lease_until = ? WHERE cleanup_id = ?",
                (token, now + CLEANUP_LEASE_SECONDS, cleanup_id),
            )
            return MemoryCleanupLease(token=token)

    def finish(self, cleanup_id: str, token: str, error: str | None = None) -> bool:
        """Complete a cleanup or leave it retryable with a safe error label."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            row = self.db.fetch_one(
                "SELECT status, lease_token FROM memory_cleanup_tasks "
                "WHERE cleanup_id = ?",
                (cleanup_id,),
            )
            if row is None or row["status"] != "running" or row["lease_token"] != token:
                return False
            self.db.execute(
                "UPDATE memory_cleanup_tasks SET status = ?, last_error = ?, "
                "lease_token = NULL, lease_until = NULL WHERE cleanup_id = ?",
                ("pending" if error else "completed", error, cleanup_id),
            )
            return True

    def acquire_publisher(
        self, request: MemoryPublisherLeaseRequest
    ) -> MemoryPublisherLease:
        """Lease a pending generation before the agent writes to AWS."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            cleanup = self.db.fetch_one(
                "SELECT 1 FROM memory_cleanup_tasks WHERE claim_id = ? "
                "AND status <> 'completed' LIMIT 1",
                (request.claim_id,),
            )
            if cleanup is not None:
                raise RuntimeError("Memory cleanup is pending for this claim.")
            if not self._publisher_is_pending(request):
                raise LookupError("Memory generation is no longer pending.")

            now = time.time()
            existing = self.db.fetch_one(
                "SELECT expires_at FROM memory_publish_leases "
                "WHERE claim_id = ? AND publisher_id = ?",
                (request.claim_id, request.publisher_id),
            )
            if existing is not None and float(existing["expires_at"]) > now:
                raise RuntimeError("Memory generation already has an active publisher.")

            token = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO memory_publish_leases "
                "(claim_id, publisher_id, lease_token, expires_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (claim_id, publisher_id) "
                "DO UPDATE SET lease_token = excluded.lease_token, "
                "expires_at = excluded.expires_at",
                (
                    request.claim_id,
                    request.publisher_id,
                    token,
                    now + PUBLISH_LEASE_SECONDS,
                ),
            )
            return MemoryPublisherLease(token=token)

    def renew_publisher(self, request: MemoryPublisherReleaseRequest) -> bool:
        """Extend an active publisher lease only while its generation is pending."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            cleanup = self.db.fetch_one(
                "SELECT 1 FROM memory_cleanup_tasks WHERE claim_id = ? "
                "AND status <> 'completed' LIMIT 1",
                (request.claim_id,),
            )
            lease = self.db.fetch_one(
                "SELECT 1 FROM memory_publish_leases WHERE claim_id = ? "
                "AND publisher_id = ? AND lease_token = ?",
                (request.claim_id, request.publisher_id, request.token),
            )
            if cleanup is not None or lease is None:
                return False
            publisher_request = MemoryPublisherLeaseRequest(
                claim_id=request.claim_id,
                kind=request.kind,
                publisher_id=request.publisher_id,
                revision=request.revision,
            )
            if not self._publisher_is_pending(publisher_request):
                return False
            self.db.execute(
                "UPDATE memory_publish_leases SET expires_at = ? "
                "WHERE claim_id = ? AND publisher_id = ? AND lease_token = ?",
                (
                    time.time() + PUBLISH_LEASE_SECONDS,
                    request.claim_id,
                    request.publisher_id,
                    request.token,
                ),
            )
            return True

    def release_publisher(self, request: MemoryPublisherReleaseRequest) -> bool:
        """Release only the publisher holding the matching lease token."""
        with self.db.transaction():
            WorkCoordinator(self.db).lock()
            lease = self.db.fetch_one(
                "SELECT 1 FROM memory_publish_leases WHERE claim_id = ? "
                "AND publisher_id = ? AND lease_token = ?",
                (request.claim_id, request.publisher_id, request.token),
            )
            if lease is None:
                return False
            self.db.execute(
                "DELETE FROM memory_publish_leases WHERE claim_id = ? "
                "AND publisher_id = ? AND lease_token = ?",
                (request.claim_id, request.publisher_id, request.token),
            )
            return True

    def _publisher_is_pending(self, request: MemoryPublisherLeaseRequest) -> bool:
        if request.kind == "summary":
            return (
                self.db.fetch_one(
                    "SELECT 1 FROM memory_tasks WHERE task_id = ? AND claim_id = ? "
                    "AND status = 'pending'",
                    (request.publisher_id, request.claim_id),
                )
                is not None
            )
        if request.revision is None or request.publisher_id != str(request.revision):
            raise ValueError("An item publisher requires its revision.")
        return (
            self.db.fetch_one(
                "SELECT 1 FROM item_memory_tasks WHERE claim_id = ? "
                "AND revision = ? AND status = 'pending'",
                (request.claim_id, request.revision),
            )
            is not None
        )

    @staticmethod
    def _task(row: Any) -> MemoryCleanupTask:  # noqa: ANN401
        stored_task_ids = row["summary_task_ids"]
        if stored_task_ids is None:
            summary_task_ids = None
        else:
            summary_task_ids = json.loads(stored_task_ids)
            if not isinstance(summary_task_ids, list) or not all(
                isinstance(task_id, str) for task_id in summary_task_ids
            ):
                raise ValueError("Invalid memory cleanup task IDs.")
        return MemoryCleanupTask(
            cleanup_id=row["cleanup_id"],
            claim_id=row["claim_id"],
            customer_id=row["customer_id"],
            summary_task_ids=summary_task_ids,
            item_revision=row["item_revision"],
            status=row["status"],
            created_at=row["created_at"],
            attempts=row["attempts"],
            last_error=row["last_error"],
        )

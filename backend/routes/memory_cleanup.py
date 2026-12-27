"""Agent-only reset cleanup and memory publisher lease routes."""

import logging
import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend import invocation
from backend.dependencies import AgentKeyDep, DatabaseDep
from backend.memory_cleanup import (
    MemoryCleanupLease,
    MemoryCleanupRepository,
    MemoryCleanupTask,
    MemoryPublisherLease,
    MemoryPublisherLeaseRequest,
    MemoryPublisherReleaseRequest,
)

cleanup_router = APIRouter(prefix="/api/memory-cleanups")
publisher_router = APIRouter(prefix="/api/memory-publishers")
logger = logging.getLogger(__name__)


class CleanupFailure(BaseModel):
    """A safe, bounded worker failure label."""

    token: str = Field(min_length=1, repr=False)
    error: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z][A-Za-z0-9_]*(?:: [A-Za-z0-9_.-]+)?$",
    )


@cleanup_router.get("", operation_id="list_memory_cleanups")
def list_memory_cleanups(db: DatabaseDep, _: AgentKeyDep) -> list[MemoryCleanupTask]:
    """List incomplete reset cleanup work for a bounded reconcile run."""
    return MemoryCleanupRepository(db).pending()


@cleanup_router.post("/{cleanup_id}/lease", operation_id="lease_memory_cleanup")
def lease_memory_cleanup(
    cleanup_id: str, db: DatabaseDep, _: AgentKeyDep
) -> MemoryCleanupLease:
    """Claim a reset cleanup task unless a publisher is still writing."""
    lease = MemoryCleanupRepository(db).claim(cleanup_id)
    if lease is None:
        raise HTTPException(409, "Memory cleanup is already leased or has a publisher")
    return lease


@cleanup_router.post("/{cleanup_id}/done", operation_id="finish_memory_cleanup")
def finish_memory_cleanup(
    cleanup_id: str, request: MemoryCleanupLease, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Mark physical cleanup complete only after every artifact was removed."""
    if not MemoryCleanupRepository(db).finish(cleanup_id, request.token):
        raise HTTPException(409, "Memory cleanup lease is no longer current")
    return {"cleanup_id": cleanup_id, "status": "completed"}


@cleanup_router.post("/{cleanup_id}/failed", operation_id="fail_memory_cleanup")
def fail_memory_cleanup(
    cleanup_id: str,
    request: CleanupFailure,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Record a safe failure label and leave cleanup pending for retry."""
    if not MemoryCleanupRepository(db).finish(cleanup_id, request.token, request.error):
        raise HTTPException(409, "Memory cleanup lease is no longer current")
    return {"cleanup_id": cleanup_id, "status": "pending"}


@publisher_router.post("/lease", operation_id="lease_memory_publisher")
def lease_memory_publisher(
    request: MemoryPublisherLeaseRequest,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> MemoryPublisherLease:
    """Fence cleanup against a generation that is publishing to external storage."""
    try:
        return MemoryCleanupRepository(db).acquire_publisher(request)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (RuntimeError, ValueError) as error:
        raise HTTPException(409, str(error)) from error


@publisher_router.post("/release", operation_id="release_memory_publisher")
def release_memory_publisher(
    request: MemoryPublisherReleaseRequest,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Release the generation lease after all external writes have stopped."""
    repository = MemoryCleanupRepository(db)
    if not repository.release_publisher(request):
        raise HTTPException(409, "Memory publisher lease is no longer current")
    if os.getenv("UNDERCOVER_AGENT_RUNTIME") and any(
        task.status != "completed" for task in repository.for_claim(request.claim_id)
    ):
        try:
            invocation.invoke_agent({"operation": "reconcile_memory"})
        except (
            invocation.AgentDeliveryError,
            invocation.AgentDeliveryUncertain,
        ) as error:
            logger.warning(
                "Memory cleanup remains queued after Runtime trigger failure (%s)",
                type(error).__name__,
            )
    return {"status": "released"}


@publisher_router.post("/heartbeat", operation_id="renew_memory_publisher")
def renew_memory_publisher(
    request: MemoryPublisherReleaseRequest,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Renew only a publisher whose generation remains pending and unfenced."""
    if not MemoryCleanupRepository(db).renew_publisher(request):
        raise HTTPException(409, "Memory publisher lease is no longer current")
    return {"status": "renewed"}

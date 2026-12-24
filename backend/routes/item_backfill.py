"""Agent-only operations for historical item-screening progress."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path

from backend.dependencies import AgentKeyDep, DatabaseDep
from backend.item_backfill import (
    BackfillLease,
    BackfillProgress,
    BackfillQueue,
    BackfillResult,
    ItemBackfillRepository,
)
from backend.item_memory import ItemMemoryRepository, ItemMemoryTask

router = APIRouter(prefix="/api/item-memory-backfill")


@router.post("/lease", operation_id="acquire_item_backfill_lease")
def acquire_item_backfill_lease(db: DatabaseDep, _: AgentKeyDep) -> BackfillLease:
    """Prevent overlapping backfill operators."""
    try:
        return ItemBackfillRepository(db).acquire()
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/release", operation_id="release_item_backfill_lease")
def release_item_backfill_lease(
    request: BackfillLease, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Release an operator's lease."""
    ItemBackfillRepository(db).release(request.token)
    return {"status": "released"}


@router.post("/queue/{claim_id}", operation_id="queue_item_backfill")
def queue_item_backfill(
    claim_id: str, request: BackfillQueue, db: DatabaseDep, _: AgentKeyDep
) -> ItemMemoryTask | None:
    """Queue an item snapshot only while the operator holds a valid lease."""
    try:
        return ItemMemoryRepository(db).queue(
            claim_id, request.fingerprint, request.token
        )
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/batch/{limit}", operation_id="list_item_backfill_batch")
def list_item_backfill_batch(
    limit: Annotated[int, Path(ge=1, le=50)], db: DatabaseDep, _: AgentKeyDep
) -> list[str]:
    """Return a bounded batch of live claims needing screening."""
    return ItemBackfillRepository(db).batch(limit)


@router.get("/progress", operation_id="get_item_backfill_progress")
def get_item_backfill_progress(db: DatabaseDep, _: AgentKeyDep) -> BackfillProgress:
    """Return persisted backfill and pending item-write counts."""
    return ItemBackfillRepository(db).progress()


@router.post("/{claim_id}", operation_id="record_item_backfill")
def record_item_backfill(
    claim_id: str, request: BackfillResult, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Record one historical screening outcome."""
    try:
        ItemBackfillRepository(db).record(claim_id, request)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    return {"claim_id": claim_id}

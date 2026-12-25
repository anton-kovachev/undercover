"""Agent-only operations for screened item-memory work."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import AgentKeyDep, DatabaseDep
from backend.item_memory import ItemMemoryRepository, ItemMemoryTask, ScreenedClaim
from backend.memory import MemoryFailure

router = APIRouter(prefix="/api/item-memory-tasks")


@router.post("/{claim_id}/queue", operation_id="queue_item_memory")
def queue_item_memory(
    claim_id: str, request: ScreenedClaim, db: DatabaseDep, _: AgentKeyDep
) -> ItemMemoryTask | None:
    """Queue the screened claim's item snapshot."""
    try:
        return ItemMemoryRepository(db).queue(
            claim_id, request.fingerprint, claim_lease_token=request.claim_lease_token
        )
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


@router.get("", operation_id="list_item_memory_tasks")
def list_item_memory_tasks(db: DatabaseDep, _: AgentKeyDep) -> list[ItemMemoryTask]:
    """List pending item-memory snapshots."""
    return ItemMemoryRepository(db).pending()


@router.get("/current/{claim_id}", operation_id="current_item_memory_task")
def current_item_memory_task(
    claim_id: str, db: DatabaseDep, _: AgentKeyDep
) -> ItemMemoryTask | None:
    """Return a published item revision only while its screened input matches."""
    return ItemMemoryRepository(db).current(claim_id)


@router.post("/{claim_id}/{revision}/done", operation_id="finish_item_memory_task")
def finish_item_memory_task(
    claim_id: str, revision: int, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Acknowledge a saved snapshot revision."""
    if not ItemMemoryRepository(db).finish(claim_id, revision, None):
        raise HTTPException(409, "Item snapshot revision is no longer current")
    return {"status": "done"}


@router.post("/{claim_id}/{revision}/failed", operation_id="fail_item_memory_task")
def fail_item_memory_task(
    claim_id: str,
    revision: int,
    request: MemoryFailure,
    db: DatabaseDep,
    _: AgentKeyDep,
) -> dict[str, str]:
    """Leave a failed snapshot revision pending."""
    if not ItemMemoryRepository(db).finish(claim_id, revision, request.error):
        raise HTTPException(409, "Item snapshot revision is no longer current")
    return {"status": "pending"}

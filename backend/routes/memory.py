"""Pending memory work for the agent's save and reconcile steps."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import AgentKeyDep, DatabaseDep
from backend.memory import (
    LegacyMemoryHead,
    MemoryFailure,
    MemoryTask,
    MemoryTaskRepository,
)

router = APIRouter(prefix="/api/memory-tasks")


@router.get("/current/{claim_id}", operation_id="current_memory_task")
def current_memory_task(
    claim_id: str, db: DatabaseDep, _: AgentKeyDep
) -> MemoryTask | LegacyMemoryHead | None:
    """Return only the current published generation for this claim."""
    return MemoryTaskRepository(db).current(claim_id)


@router.get("", operation_id="list_memory_tasks")
def list_memory_tasks(db: DatabaseDep, _: AgentKeyDep) -> list[MemoryTask]:
    """List the oldest pending memory writes."""
    return MemoryTaskRepository(db).pending()


@router.post("/{task_id}/done", operation_id="finish_memory_task")
def finish_memory_task(task_id: str, db: DatabaseDep, _: AgentKeyDep) -> dict[str, str]:
    """Mark a memory write as saved."""
    if not MemoryTaskRepository(db).finish(task_id, None):
        raise HTTPException(404, "Memory task not found")
    return {"task_id": task_id, "status": "done"}


@router.post("/{task_id}/failed", operation_id="fail_memory_task")
def fail_memory_task(
    task_id: str, request: MemoryFailure, db: DatabaseDep, _: AgentKeyDep
) -> dict[str, str]:
    """Keep a memory write pending and record why it failed."""
    if not MemoryTaskRepository(db).finish(task_id, request.error):
        raise HTTPException(404, "Memory task not found")
    return {"task_id": task_id, "status": "pending"}

"""Save screened item snapshots without changing a claim's decision."""

from typing import Any

from agent.api import BackendApi, BackendError
from agent.item_memory import ClaimedItem, ItemMemory

CONFLICT = 409


def save_item_task(
    api: BackendApi, memory: ItemMemory, task: dict[str, Any]
) -> str | None:
    """Save and acknowledge one revision, or leave it pending on failure."""
    claim_id = str(task["claim_id"])
    revision = int(task["revision"])
    if task["status"] != "pending":
        return None
    try:
        lease = api.acquire_memory_publisher(claim_id, "items", str(revision), revision)
    except BackendError as refusal:
        if refusal.status_code in {404, CONFLICT}:
            return None
        raise
    try:
        try:
            memory.save(
                str(task["customer_id"]),
                claim_id,
                [ClaimedItem.model_validate(item) for item in task["items"]],
                revision=revision,
                before_write=lambda: api.renew_memory_publisher(
                    claim_id, "items", str(revision), lease, revision
                ),
            )
        except Exception as error:  # noqa: BLE001
            warning = f"Claimed items for {claim_id} were not saved: {error}"
            try:
                api.finish_item_memory(claim_id, revision, str(error))
            except BackendError as refusal:
                if refusal.status_code != CONFLICT:
                    raise
            return warning
        try:
            api.finish_item_memory(claim_id, revision)
        except BackendError as refusal:
            if refusal.status_code != CONFLICT:
                raise
        return None
    finally:
        api.release_memory_publisher(claim_id, "items", str(revision), lease, revision)


def save_pending_items(api: BackendApi, memory: ItemMemory) -> list[str]:
    """Retry a bounded batch of pending item snapshots."""
    warnings = []
    for task in api.item_memory_tasks():
        warning = save_item_task(api, memory, task)
        if warning is not None:
            warnings.append(warning)
    return warnings

"""Retry pending customer-memory writes, one bounded batch per run.

Run with `uv run -m agent.reconcile`. It only saves memory; it never decides,
screens or pays a claim.
"""

import sys
from typing import Any

from agent.api import BackendApi, BackendError, backend_client
from agent.item_memory import ItemMemory, item_memory_from_env
from agent.item_tasks import save_pending_items
from agent.memory import CustomerMemory, memory_from_env, save_pending
from agent.memory_cleanup import cleanup_task, safe_cleanup_error

CONFLICT = 409


def _reconcile_cleanup(
    api: BackendApi,
    task: dict[str, Any],
    memory: CustomerMemory | None,
    items: ItemMemory | None,
    configuration_error: Exception | None,
) -> str | None:
    cleanup_id = str(task["cleanup_id"])
    claim_id = str(task["claim_id"])
    try:
        token = api.claim_memory_cleanup(cleanup_id)
    except BackendError as error:
        if error.status_code == CONFLICT:
            return (
                f"Memory cleanup for {claim_id} is still leased "
                "or waiting on a publisher."
            )
        raise
    try:
        if configuration_error is not None:
            raise configuration_error
        if memory is None:
            raise RuntimeError("MemoryConfigurationMissing")
        cleanup_task(memory, items, task)
    except Exception as error:  # noqa: BLE001
        reason = safe_cleanup_error(error)
        api.finish_memory_cleanup(cleanup_id, token, reason)
        return f"Memory cleanup for {claim_id} needs retry ({reason})."
    api.finish_memory_cleanup(cleanup_id, token)
    return None


def reconcile_once() -> list[str]:
    """Retry pending writes and one bounded batch of reset cleanup jobs."""
    client = backend_client()
    try:
        api = BackendApi(client)
        warnings: list[str] = []
        tasks = api.memory_cleanup_tasks()
        memory: CustomerMemory | None = None
        items: ItemMemory | None = None
        configuration_error: Exception | None = None
        try:
            memory = memory_from_env(api)
            items = item_memory_from_env(api)
        except Exception as error:  # noqa: BLE001
            if not tasks:
                raise
            configuration_error = error
        for task in tasks:
            warning = _reconcile_cleanup(api, task, memory, items, configuration_error)
            if warning is not None:
                warnings.append(warning)
        if memory is not None:
            warnings.extend(save_pending(api, memory))
            if items is not None:
                warnings.extend(save_pending_items(api, items))
    finally:
        client.close()
    return warnings


def main() -> int:
    """Run reconciliation and report incomplete work."""
    warnings = reconcile_once()
    if not warnings:
        sys.stdout.write("Memory reconciliation complete.\n")
        return 0
    for warning in warnings:
        sys.stdout.write(f"{warning}\n")
    return 1 if warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())

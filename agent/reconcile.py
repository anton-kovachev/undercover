"""Retry pending customer-memory writes, one bounded batch per run.

Run with `uv run -m agent.reconcile`. It only saves memory; it never decides,
screens or pays a claim.
"""

import sys

from agent.api import BackendApi, backend_client
from agent.memory import memory_from_env, save_pending


def main() -> int:
    """Save one batch of pending memories and report the failures."""
    memory = memory_from_env()
    if memory is None:
        sys.stdout.write("Memory is off; nothing to reconcile.\n")
        return 0
    client = backend_client()
    try:
        warnings = save_pending(BackendApi(client), memory)
    finally:
        client.close()
    for warning in warnings:
        sys.stdout.write(f"{warning}\n")
    return 1 if warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())

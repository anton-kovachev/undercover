"""Screen historical claims in bounded batches for item-memory indexing."""

import argparse
import json
import sys
from typing import Any

from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi, backend_client
from agent.item_memory import item_config_from_env
from agent.screening import screen_claim
from backend.item_memory import screening_fingerprint

MAX_BATCH = 50


def run_batch(api: BackendApi, checker: BaseChatModel, limit: int) -> dict[str, Any]:
    """Screen one batch without changing claim decisions or payments."""
    if not 1 <= limit <= MAX_BATCH:
        raise ValueError("Backfill batch size must be between 1 and 50.")
    token = api.acquire_item_backfill_lease()
    try:
        for claim_id in api.item_backfill_batch(limit):
            fingerprint = "0" * 64
            try:
                claim = api.get_claim(claim_id)
                fingerprint = screening_fingerprint(claim)
                outcome = screen_claim(claim, checker)
                if outcome.result.instructions_found:
                    status = "flagged"
                else:
                    task = api.queue_backfill_item(claim_id, fingerprint, token)
                    status = "queued" if task is not None else "empty"
                error = ""
            except Exception as failure:  # noqa: BLE001
                status = "failed"
                error = f"{type(failure).__name__}: screening or queueing failed"
            api.record_item_backfill(
                claim_id,
                {
                    "status": status,
                    "fingerprint": fingerprint,
                    "error": error,
                    "token": token,
                },
            )
        return api.item_backfill_progress()
    finally:
        api.release_item_backfill_lease(token)


def main() -> int:
    """Run a bounded backfill batch after explicit cost acknowledgement."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--confirm-costs", action="store_true")
    args = parser.parse_args()
    if not args.confirm_costs or not 1 <= args.limit <= MAX_BATCH:
        parser.error("Use --confirm-costs and a --limit from 1 to 50.")
    load_dotenv()
    if item_config_from_env() is None:
        parser.error("Configure UNDERCOVER_ITEM_MEMORY_INDEX and memory settings.")
    from agent.main import screening_model  # noqa: PLC0415

    client = backend_client()
    try:
        progress = run_batch(BackendApi(client), screening_model(), args.limit)
    finally:
        client.close()
    sys.stdout.write(f"{json.dumps(progress, sort_keys=True)}\n")
    return 1 if progress["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

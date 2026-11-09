"""Run the agent over every waiting claim: uv run -m agent.worker."""

import logging
import sys
import uuid

from agent.api import backend_client
from agent.main import run

logger = logging.getLogger(__name__)


def waiting_claim_ids() -> list[str]:
    """Return the ids of the claims waiting for a decision."""
    client = backend_client()
    try:
        claims = client.get("/api/claims").raise_for_status().json()
    finally:
        client.close()
    return [claim["claim_id"] for claim in claims if claim["status"] == "waiting"]


def work_queue() -> int:
    """Decide each waiting claim, carrying on past a failure. Returns failures."""
    failures = 0
    for claim_id in waiting_claim_ids():
        try:
            run(claim_id, f"{claim_id}-{uuid.uuid4().hex[:8]}")
        except Exception:
            logger.exception("Claim %s failed", claim_id)
            failures += 1
    return failures


def main() -> None:
    """Command line entry: run one claim if given, else the whole queue."""
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) > 1:
        print(run(sys.argv[1], f"{sys.argv[1]}-{uuid.uuid4().hex[:8]}"))
        return
    sys.exit(1 if work_queue() else 0)


if __name__ == "__main__":
    main()

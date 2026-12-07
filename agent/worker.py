"""Run the agent over every waiting claim: uv run -m agent.worker."""

import logging
import sys
import uuid

from agent.api import BackendApi, backend_client
from agent.graph import run_durable
from agent.main import model, screening_model
from agent.queue import work_queue as run_queue

logger = logging.getLogger(__name__)
QUEUE_CAP_ARGUMENTS = 2


def waiting_claims() -> list[dict[str, object]]:
    """Return claims that need fresh work or durable recovery."""
    client = backend_client()
    try:
        claims = client.get("/api/claims").raise_for_status().json()
    finally:
        client.close()
    resumable = {"waiting", "in_progress"}
    return [claim for claim in claims if claim["status"] in resumable]


def waiting_claim_ids() -> list[str]:
    """Return ids for claims that need fresh work or durable recovery."""
    return [str(claim["claim_id"]) for claim in waiting_claims()]


def run(claim_id: str, thread_id: str) -> str:
    """Run one claim through the durable claim graph and return its reply."""
    client = backend_client()
    try:
        api = BackendApi(client)
        claim = api.get_claim(claim_id)
        if claim["status"] == "waiting":
            started = api.start_claim(claim_id)
            thread_id = str(started["thread_id"])
        return run_durable(
            api,
            claim_id,
            thread_id,
            model(),
            screening_llm=screening_model(),
        )
    finally:
        client.close()


def work_queue() -> int:
    """Decide each waiting claim, carrying on past a failure. Returns failures."""
    failures = 0
    for claim in waiting_claims():
        claim_id = str(claim["claim_id"])
        thread_id = str(claim.get("thread_id") or f"{claim_id}-{uuid.uuid4().hex[:8]}")
        try:
            run(claim_id, thread_id)
        except Exception:
            logger.exception("Claim %s failed", claim_id)
            failures += 1
    return failures


def main() -> None:
    """Command line entry: run one claim if given, else the whole queue."""
    logging.basicConfig(level=logging.INFO)
    arguments = sys.argv[1:]
    if len(arguments) == QUEUE_CAP_ARGUMENTS and arguments[0] == "--cap":
        print(run_queue(int(arguments[1])))
        return
    if arguments:
        print(run(arguments[0], f"{arguments[0]}-{uuid.uuid4().hex[:8]}"))
        return
    sys.exit(1 if work_queue() else 0)


if __name__ == "__main__":
    main()

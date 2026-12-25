"""Run the agent over every waiting claim: uv run -m agent.worker."""

import logging
import sys
import uuid

from agent.api import BackendApi, backend_client
from agent.claim_lease import maintain_claim_capability
from agent.graph import run_durable
from agent.main import model, screening_model
from agent.queue import QueueOutcome, run_all_queue, run_capped_queue

QUEUE_CAP_ARGUMENTS = 2
logger = logging.getLogger(__name__)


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
        started = api.start_direct_claim(claim_id)
        thread_id = str(started["thread_id"])
        token = str(started["claim_lease_token"])
        api = api.for_claim(claim_id, token)
        try:
            with maintain_claim_capability(api, claim_id, token):
                return run_durable(
                    api,
                    claim_id,
                    thread_id,
                    model(),
                    screening_llm=screening_model(),
                )
        finally:
            try:
                api.release_claim_capability(claim_id, token)
            except Exception:
                logger.warning("Could not release claim capability for %s", claim_id)
    finally:
        client.close()


def work_queue() -> QueueOutcome:
    """Run an initial snapshot of the queue in backend-coordinated batches."""
    return run_all_queue()


def main() -> None:
    """Command line entry: run one claim if given, else the whole queue."""
    logging.basicConfig(level=logging.INFO)
    arguments = sys.argv[1:]
    if len(arguments) == QUEUE_CAP_ARGUMENTS and arguments[0] == "--cap":
        result = run_capped_queue(int(arguments[1]))
        print(result.summary)
        if result.failed:
            sys.exit(1)
        return
    if arguments:
        print(run(arguments[0], f"{arguments[0]}-{uuid.uuid4().hex[:8]}"))
        return
    result = work_queue()
    print(result.summary)
    if result.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

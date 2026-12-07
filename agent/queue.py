"""The queue coordinator that gives every claim a fresh worker."""

import inspect
from collections.abc import Callable
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi, backend_client
from agent.graph import run_durable
from agent.main import model, screening_model

ClaimWorker = Callable[[BackendApi, str, str, BaseChatModel], str]


def _work_claim(
    api: BackendApi, claim_id: str, thread_id: str, llm: BaseChatModel
) -> str:
    """Run one durable claim worker, checkpointed through the claim graph."""
    kwargs: dict[str, Any] = {}
    if "screening_llm" in inspect.signature(run_durable).parameters:
        kwargs["screening_llm"] = screening_model()
    return run_durable(api, claim_id, thread_id, llm, **kwargs)


def work_queue(
    claim_cap: int,
    llm_factory: Callable[[], BaseChatModel] = model,
    worker: ClaimWorker = _work_claim,
    client: httpx.Client | None = None,
) -> str:
    """Run a capped queue and return its handler-facing summary."""
    http = client or backend_client()
    try:
        api = BackendApi(http)
        run = api.start_queue_run(claim_cap)
        run_id = str(run["run_id"])
        completed = 0
        retried = 0
        for todo in run["todos"]:
            claim_id = str(todo["claim_id"])
            try:
                api.start_run_claim(run_id, claim_id)
                claim = api.get_claim(claim_id)
                thread_id = str(claim.get("thread_id") or f"{run_id}-{claim_id}")
                if claim["status"] == "waiting":
                    started = api.start_claim(claim_id)
                    thread_id = str(started["thread_id"])
                reply = worker(api, claim_id, thread_id, llm_factory())
                claim = api.get_claim(claim_id)
                decision = claim["decision"] or "referred"
                payout = float(claim["payout"] or 0)
                api.complete_run_claim(
                    run_id, claim_id, f"{decision.title()} (${payout:,.2f}): {reply}"
                )
                completed += 1
            except Exception as error:
                api.retry_run_claim(run_id, claim_id, str(error))
                retried += 1
        summary = (
            f"Worked {completed} claims. "
            f"{retried} claims were returned to the queue for retry."
        )
        api.complete_queue_run(run_id, summary)
        return summary
    finally:
        if client is None:
            http.close()

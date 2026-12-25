"""Start and observe a backend-owned dispatch for the legacy queue CLI.

When handler authentication is enabled, set UNDERCOVER_HANDLER_ACCESS_TOKEN
to a signed-in handler's access token, or supply an authenticated HTTP client.
"""

import inspect
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi, backend_client
from agent.graph import run_durable
from agent.main import model, screening_model

ClaimWorker = Callable[[BackendApi, str, str, BaseChatModel], str]
BACKEND_DISPATCH_CAP = 25
POLL_INTERVAL_SECONDS = 1.0
ACTIVE_RUN_STATUSES = {"planned", "running"}
STOPPED_RUN_STATUSES = {"paused", "stopped", "failed", "cancelled"}


@dataclass(frozen=True)
class QueueOutcome:
    """The persisted summary and whether any claim or dispatch failed."""

    summary: str
    failed: bool


def _work_claim(
    api: BackendApi, claim_id: str, thread_id: str, llm: BaseChatModel
) -> str:
    """Run one durable claim worker, checkpointed through the claim graph."""
    kwargs: dict[str, Any] = {}
    if "screening_llm" in inspect.signature(run_durable).parameters:
        kwargs["screening_llm"] = screening_model()
    return run_durable(api, claim_id, thread_id, llm, **kwargs)


def _start_dispatch(
    http: httpx.Client,
    headers: dict[str, str],
    path: str,
    body: dict[str, object],
) -> str | None:
    try:
        response = http.post(path, json=body, headers=headers)
        response.raise_for_status()
    except httpx.RequestError as error:
        raise RuntimeError(
            "Dispatch delivery may be uncertain; check the current dispatch "
            "before retrying."
        ) from error
    except httpx.HTTPStatusError as error:
        if error.response.status_code >= 500:  # noqa: PLR2004
            raise RuntimeError(
                "Dispatch delivery may be uncertain; check the current dispatch "
                "before retrying."
            ) from error
        raise
    try:
        body = response.json()
    except ValueError as error:
        raise RuntimeError(
            "Invalid dispatch acknowledgement; check the current dispatch "
            "before retrying."
        ) from error
    status = body.get("status") if isinstance(body, dict) else None
    run_id = body.get("run_id") if isinstance(body, dict) else None
    if status == "empty" and run_id is None:
        return None
    if status != "started" or not isinstance(run_id, str) or not run_id:
        raise RuntimeError(
            "Dispatch acknowledgement did not include a run ID; "
            "check the current dispatch before retrying."
        )
    return run_id


def _wait_for_dispatch(
    http: httpx.Client, headers: dict[str, str], run_id: str
) -> dict[str, Any]:
    while True:
        try:
            response = http.get(f"/api/runs/{run_id}", headers=headers)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise RuntimeError(
                f"Could not read dispatch {run_id}; check its status before retrying."
            ) from error
        try:
            run = response.json()
            status = run["status"]
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError(
                f"Invalid status for dispatch {run_id}; "
                "check its status before retrying."
            ) from error
        if status == "completed" or status in STOPPED_RUN_STATUSES:
            return dict(run)
        if status not in ACTIVE_RUN_STATUSES:
            raise RuntimeError(f"Dispatch {run_id} has unknown status: {status}")
        time.sleep(POLL_INTERVAL_SECONDS)


def _headers(http: httpx.Client) -> dict[str, str]:
    token = os.getenv("UNDERCOVER_HANDLER_ACCESS_TOKEN", "")
    if token and "authorization" not in http.headers:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _completed_batch(
    run: dict[str, Any], run_id: str, cap: int
) -> tuple[str, bool, int]:
    todos = run.get("todos")
    if not isinstance(todos, list) or not 1 <= len(todos) <= cap:
        raise RuntimeError(f"Invalid claim count for dispatch {run_id}.")
    statuses = [todo.get("status") for todo in todos if isinstance(todo, dict)]
    if len(statuses) != len(todos) or any(
        status not in {"done", "left_for_handler", "cancelled"} for status in statuses
    ):
        raise RuntimeError(f"Invalid claim outcomes for dispatch {run_id}.")
    return (
        str(run.get("summary") or f"Dispatch {run_id} completed."),
        any(status != "done" for status in statuses),
        len(todos),
    )


def run_capped_queue(
    claim_cap: int,
    llm_factory: Callable[[], BaseChatModel] = model,
    worker: ClaimWorker = _work_claim,
    client: httpx.Client | None = None,
) -> QueueOutcome:
    """Request capped coordinated dispatches and return their outcomes."""
    if claim_cap < 1:
        raise ValueError("The claim cap must be positive.")
    if llm_factory is not model or worker is not _work_claim:
        raise ValueError(
            "Backend-owned dispatch uses its configured worker and model; "
            "local worker or model overrides are not supported."
        )
    http = client or backend_client()
    try:
        headers = _headers(http)
        remaining = claim_cap
        summaries: list[str] = []
        failed = False
        while remaining:
            batch_cap = min(remaining, BACKEND_DISPATCH_CAP)
            run_id = _start_dispatch(
                http, headers, "/api/dispatches/capped", {"claim_cap": batch_cap}
            )
            if run_id is None:
                break
            run = _wait_for_dispatch(http, headers, run_id)
            if run["status"] != "completed":
                summaries.append(f"Dispatch {run_id} {run['status']}.")
                failed = True
                break
            summary, batch_failed, count = _completed_batch(run, run_id, batch_cap)
            failed = failed or batch_failed
            remaining -= count
            summaries.append(summary)
        return QueueOutcome(
            " ".join(summaries) if summaries else "No eligible claims.", failed
        )
    finally:
        if client is None:
            http.close()


def work_queue(
    claim_cap: int,
    llm_factory: Callable[[], BaseChatModel] = model,
    worker: ClaimWorker = _work_claim,
    client: httpx.Client | None = None,
) -> str:
    """Return a capped coordinated queue's handler-facing summary."""
    return run_capped_queue(claim_cap, llm_factory, worker, client).summary


def run_all_queue(client: httpx.Client | None = None) -> QueueOutcome:
    """Process each initially eligible claim at most once in owned batches."""
    http = client or backend_client()
    try:
        headers = _headers(http)
        response = http.get("/api/claims/available", headers=headers)
        response.raise_for_status()
        claims = response.json()
        if not isinstance(claims, list) or any(
            not isinstance(claim, dict)
            or not isinstance(claim.get("claim_id"), str)
            or not claim["claim_id"]
            for claim in claims
        ):
            raise RuntimeError("The initial queue snapshot is invalid.")
        ids = [claim["claim_id"] for claim in claims]
        if len(set(ids)) != len(ids):
            raise RuntimeError("The initial queue snapshot contains duplicate claims.")
        summaries: list[str] = []
        failed = False
        for offset in range(0, len(ids), BACKEND_DISPATCH_CAP):
            batch = ids[offset : offset + BACKEND_DISPATCH_CAP]
            run_id = _start_dispatch(
                http, headers, "/api/dispatches/snapshot-batch", {"claim_ids": batch}
            )
            if run_id is None:
                continue
            run = _wait_for_dispatch(http, headers, run_id)
            if run["status"] != "completed":
                summaries.append(f"Dispatch {run_id} {run['status']}.")
                failed = True
                break
            summary, batch_failed, _count = _completed_batch(run, run_id, len(batch))
            failed = failed or batch_failed
            summaries.append(summary)
        return QueueOutcome(
            " ".join(summaries) if summaries else "No eligible claims.", failed
        )
    finally:
        if client is None:
            http.close()

"""The standalone durable claim-agent service."""

import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from threading import Event, Lock
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent.api import BackendApi, BackendError, backend_client
from agent.dispatcher import MAX_CONCURRENCY, run_dispatch
from agent.graph import run_durable
from agent.improver import (
    build_improver,
    checkpointer,
    decision_payload,
    drive,
    start_payload,
    thread_id,
)
from agent.improver_api import ImproverApi
from agent.main import current_model, model_for, screening_model

logger = logging.getLogger(__name__)

BACKEND_WAIT_SECONDS = 90.0


def _wait_for_backend() -> None:
    """Wait for the backend to accept connections; it may start after the agent."""
    deadline = time.monotonic() + BACKEND_WAIT_SECONDS
    while True:
        client = backend_client()
        try:
            client.get("/api/runs/current")
            return
        except httpx.ConnectError:
            if time.monotonic() >= deadline:
                return
        except httpx.HTTPError:
            return
        finally:
            client.close()
        time.sleep(1)


class ResumeRequest(BaseModel):
    """A saved handler answer used to resume one claim."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    status: Literal["approved", "rejected"]
    handler_id: str = Field(min_length=1)
    rejection_note: str = ""


class RunRequest(BaseModel):
    """A request to start one durable claim thread."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)


class DispatchRequest(BaseModel):
    """A bounded dispatch request."""

    concurrency: int = Field(default=3, ge=1, le=MAX_CONCURRENCY)


class ResumeDispatchRequest(BaseModel):
    """The concurrency used to resume a saved queue run."""

    concurrency: int = Field(ge=1, le=MAX_CONCURRENCY)


class EvaluationRequest(BaseModel):
    """A bounded isolated evaluation request."""

    set_label: Literal["evaluation", "held_out"]
    tiny: bool
    concurrency: int = Field(default=3, ge=1, le=MAX_CONCURRENCY)


class ImprovementStartRequest(BaseModel):
    """A round for the improver to work on."""

    round_id: str = Field(min_length=1)


class ImprovementDecisionRequest(BaseModel):
    """A handler's decision on a proposal, to relay and resume with."""

    handler_id: str = Field(min_length=1)
    approved: bool
    reason: str


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Require the shared PostgreSQL store, then resume any open improvement round."""
    if not os.getenv("UNDERCOVER_API_KEY"):
        raise RuntimeError(
            "UNDERCOVER_API_KEY is required for the durable agent service."
        )
    if not os.getenv("DATABASE_URL") and os.getenv("DURABLE_CHECKPOINTER") != "memory":
        raise RuntimeError("DATABASE_URL is required for the durable agent service.")
    if os.getenv("DURABLE_CHECKPOINTER") != "memory":
        _improver_pool.submit(_recover_rounds)
        _dispatch_pool.submit(_recover_dispatches)
    yield


app = FastAPI(title="UnderCover Agent", lifespan=lifespan)
_dispatch_pool = ThreadPoolExecutor(max_workers=1)
_dispatch_lock = Lock()
_improver_pool = ThreadPoolExecutor(max_workers=2)
_improver_saver: dict[str, object] = {}


@app.get("/health", operation_id="agent_health")
def health() -> dict[str, str]:
    """Check that the agent service is running."""
    return {"status": "ok"}


def _run(request: RunRequest | ResumeRequest, answer: dict[str, object] | None) -> str:
    client = backend_client()
    try:
        api = BackendApi(client)
        thread_id = request.thread_id
        if answer is None:
            claim = api.get_claim(request.claim_id)
            if claim["status"] == "waiting":
                started = api.start_claim(request.claim_id)
                thread_id = str(started["thread_id"])
        return run_durable(
            api,
            request.claim_id,
            thread_id,
            current_model(),
            answer,
            screening_llm=screening_model(),
        )
    finally:
        client.close()


@app.post("/run", operation_id="run_durable_claim")
def run(request: RunRequest) -> dict[str, str]:
    """Start or resume one claim's durable graph."""
    return {"result": _run(request, None)}


@app.post("/resume", operation_id="resume_durable_claim")
def resume(request: ResumeRequest) -> dict[str, str]:
    """Resume one claim after a saved handler answer."""
    answer: dict[str, object] = {
        "status": request.status,
        "handler": request.handler_id,
        "rejection_note": request.rejection_note,
    }
    return {"result": _run(request, answer)}


@app.post("/dispatch", operation_id="dispatch_claims")
def dispatch(request: DispatchRequest) -> dict[str, str]:
    """Start one bounded background dispatch."""
    if not _dispatch_lock.acquire(blocking=False):
        raise HTTPException(409, "A dispatch or evaluation is already running")
    client = backend_client()
    try:
        api = BackendApi(client)
        current = api.get_current_queue_run()
        if current and current["status"] == "paused":
            raise HTTPException(
                409,
                "A queue run is paused; resume or cancel it before starting a dispatch",
            )
        if current and current["status"] == "running":
            run_id = str(current["run_id"])
        else:
            run_id = ""
        available = api.list_available_claims()
        if not available and not run_id:
            _dispatch_lock.release()
            return {"status": "empty"}
        if not run_id:
            run = api.start_queue_run(min(len(available), MAX_CONCURRENCY))
            run_id = str(run["run_id"])
    except Exception:
        _dispatch_lock.release()
        raise
    finally:
        client.close()

    def execute() -> None:
        worker_client = backend_client()
        try:
            run_dispatch(BackendApi(worker_client), run_id, request.concurrency)
        finally:
            worker_client.close()
            _dispatch_lock.release()

    _dispatch_pool.submit(execute)
    return {"status": "started", "run_id": run_id}


@app.post("/dispatch/{run_id}/resume", operation_id="resume_dispatch")
def resume_dispatch(run_id: str, request: ResumeDispatchRequest) -> dict[str, str]:
    """Resume one paused queue run in the background."""
    if not _dispatch_lock.acquire(blocking=False):
        raise HTTPException(409, "A dispatch or evaluation is already running")
    client = backend_client()
    try:
        run = BackendApi(client).get_queue_run(run_id)
        if run["status"] != "running":
            raise HTTPException(409, f"Queue run is {run['status']}, not running")
    except Exception:
        _dispatch_lock.release()
        raise
    finally:
        client.close()

    def execute() -> None:
        worker_client = backend_client()
        try:
            run_dispatch(BackendApi(worker_client), run_id, request.concurrency)
        finally:
            worker_client.close()
            _dispatch_lock.release()

    _dispatch_pool.submit(execute)
    return {"status": "started", "run_id": run_id}


def execute_evaluation(evaluation_id: str, should_stop: Callable[[], bool]) -> bool:
    """Decide every claim of an evaluation; return False if it was stopped early."""
    control_client = backend_client()
    try:
        control_api = BackendApi(control_client)
        evaluation_record = control_api.get_evaluation(evaluation_id)
        version = int(evaluation_record["configuration_version"])
        llm = model_for(control_api.get_run_configuration(version))
    finally:
        control_client.close()
    stopped = Event()

    def work_claim(claim: dict[str, object]) -> None:
        if stopped.is_set() or should_stop():
            stopped.set()
            return
        worker_client = backend_client()
        try:
            worker_api = BackendApi(worker_client, version)
            copy_id = str(claim["copy_claim_id"])
            try:
                started = worker_api.start_claim(copy_id)
                thread_id = str(started["thread_id"])
                run_durable(
                    worker_api,
                    copy_id,
                    thread_id,
                    llm,
                    evaluation_id=evaluation_id,
                    round_id=evaluation_record.get("round_id"),
                )
                current = worker_api.get_claim(copy_id)
                result = {
                    "decision": current.get("decision"),
                    "payout": current.get("payout"),
                    "reason": current.get("reason"),
                    "status": current.get("status", "completed"),
                    "cost": 0,
                    "duration_seconds": 0,
                }
            except Exception as error:
                result = {
                    "decision": None,
                    "payout": None,
                    "reason": str(error),
                    "status": "error",
                    "cost": 0,
                    "duration_seconds": 0,
                }
            worker_api.record_evaluation_result(evaluation_id, copy_id, result)
        finally:
            worker_client.close()

    with ThreadPoolExecutor(
        max_workers=int(evaluation_record.get("concurrency", 1))
    ) as workers:
        futures = [
            workers.submit(work_claim, claim)
            for claim in evaluation_record.get("claims", [])
        ]
        for future in as_completed(futures):
            future.result()
    finish_client = backend_client()
    try:
        finish_api = BackendApi(finish_client)
        if stopped.is_set():
            finish_api.stop_evaluation(
                evaluation_id, "Stopped at the spending limit or when the round closed"
            )
            return False
        finish_api.complete_evaluation(evaluation_id)
        return True
    finally:
        finish_client.close()


@app.post("/evaluation", operation_id="evaluate_claims")
def evaluation(request: EvaluationRequest) -> dict[str, str]:
    """Start an isolated evaluation in the background."""
    if not _dispatch_lock.acquire(blocking=False):
        raise HTTPException(409, "A dispatch or evaluation is already running")
    client = backend_client()
    try:
        api = BackendApi(client)
        record = api.create_evaluation(
            request.set_label, request.concurrency, request.tiny
        )
        evaluation_id = str(record["evaluation_id"])
        api.start_evaluation(evaluation_id)
    except Exception:
        _dispatch_lock.release()
        raise
    finally:
        client.close()

    def execute() -> None:
        try:
            execute_evaluation(
                evaluation_id, lambda: _evaluation_should_stop(evaluation_id)
            )
        finally:
            _dispatch_lock.release()

    _dispatch_pool.submit(execute)
    return {"status": "started", "evaluation_id": evaluation_id}


def _evaluation_should_stop(evaluation_id: str) -> bool:
    """Stop launching new claims once a handler or restart has stopped the run."""
    client = backend_client()
    try:
        record = BackendApi(client).get_evaluation(evaluation_id)
        return record["status"] != "running"
    finally:
        client.close()


def _recover_dispatches() -> None:
    """After a restart, pause any dispatch and stop any evaluation left running."""
    _wait_for_backend()
    client = backend_client()
    try:
        api = BackendApi(client)
        current = api.get_current_queue_run()
        if current and current["status"] == "running":
            api.pause_queue_run(str(current["run_id"]))
        for evaluation in api.list_evaluations():
            if evaluation["status"] in {"planned", "running"}:
                api.stop_evaluation(
                    str(evaluation["evaluation_id"]), "Interrupted by a restart"
                )
    except Exception:
        logger.exception("Could not recover interrupted dispatches")
    finally:
        client.close()


def _saver() -> object:
    """Share one improver checkpointer between rounds."""
    if "saver" not in _improver_saver:
        _improver_saver["saver"] = checkpointer()
    return _improver_saver["saver"]


def _should_stop(round_id: str) -> bool:
    """Stop an improver evaluation once its round is closed or out of budget."""
    client = backend_client()
    try:
        round_record = ImproverApi(client).get_round(round_id)
        budget = round_record["settings_snapshot"]["round_budget"]
        closed = round_record["status"] in {"finished", "stopped", "error"}
        return closed or round_record["cost"] >= budget
    finally:
        client.close()


def _saved_decision(api: ImproverApi, round_id: str, request: object) -> object | None:
    """Find the handler's recorded answer to the proposal the improver awaits."""
    names = {"propose_change": "configuration", "propose_recipe": "recipe"}
    action = request["action_requests"][0]  # type: ignore[index]
    for proposal in api.proposals(round_id):
        if proposal["kind"] == names[action["name"]]:
            if proposal["status"] == "pending":
                return None
            return decision_payload(
                proposal["status"] == "approved", proposal.get("handler_reason") or ""
            )
    return None


def describe_failure(error: Exception) -> str:
    """Say what failed, not just the bare exception text."""
    detail = f"{type(error).__name__}: {error}"
    request = getattr(error, "request", None)
    if request is not None:
        detail += f" while calling {request.method} {request.url.path}"
    return detail


def _work_round(round_id: str, resume: object | None = None) -> None:
    """Run or resume the improver for one round until it waits or finishes."""
    client = backend_client()
    try:
        api = ImproverApi(client)
        round_record = api.get_round(round_id)
        recipe = api.get_recipe(int(round_record["recipe_version"]))["recipe"]

        def evaluate(evaluation_id: str) -> bool:
            return execute_evaluation(evaluation_id, lambda: _should_stop(round_id))

        graph = build_improver(api, str(recipe), round_id, evaluate, saver=_saver())
        config = {"configurable": {"thread_id": thread_id(round_id)}}
        payload = resume
        if payload is None:
            state = graph.get_state(config)
            if not state.values:
                payload = start_payload(round_record)
            elif state.interrupts:
                payload = _saved_decision(api, round_id, state.interrupts[0].value)
                if payload is None:
                    return
        if drive(graph, api, round_id, payload) == "done":
            api.finish(round_id)
    except Exception as error:
        logger.exception("Improvement round %s failed", round_id)
        failure_client = backend_client()
        try:
            ImproverApi(failure_client).fail(round_id, describe_failure(error))
        except Exception:
            logger.exception("Could not persist failure for round %s", round_id)
        finally:
            failure_client.close()
    finally:
        client.close()


def _recover_rounds() -> None:
    """After a restart, carry every open round on from its checkpoint."""
    _wait_for_backend()
    client = backend_client()
    try:
        api = ImproverApi(client)
        open_rounds = api.open_rounds()
        for round_record in open_rounds:
            round_id = str(round_record["round_id"])
            for evaluation in api.round_evaluations(round_id):
                if evaluation["status"] in {"planned", "running"}:
                    api.stop_evaluation(
                        evaluation["evaluation_id"], "Interrupted by a restart"
                    )
            _work_round(round_id)
    except Exception:
        logger.exception("Could not recover open improvement rounds")
    finally:
        client.close()


@app.post("/improvement/start", operation_id="start_improvement")
def start_improvement(request: ImprovementStartRequest) -> dict[str, str]:
    """Start the improver on a round in the background."""
    _improver_pool.submit(_work_round, request.round_id)
    return {"status": "started", "round_id": request.round_id}


@app.post("/improvement/proposals/{proposal_id}/decision", operation_id="decide")
def decide_improvement(
    proposal_id: str, request: ImprovementDecisionRequest
) -> dict[str, str]:
    """Record a handler's decision, then resume the improver with it."""
    client = backend_client()
    try:
        api = ImproverApi(client)
        try:
            proposal = api.record_decision(
                proposal_id, request.handler_id, request.approved, request.reason
            )
        except BackendError as error:
            raise HTTPException(error.status_code, error.detail) from error
    finally:
        client.close()
    _improver_pool.submit(
        _work_round,
        str(proposal["round_id"]),
        decision_payload(request.approved, request.reason),
    )
    return {"status": "resumed", "proposal_id": proposal_id}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "agent.service:app",
        host="127.0.0.1",
        port=int(os.getenv("AGENT_PORT", "8002")),
    )

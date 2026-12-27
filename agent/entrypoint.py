"""AgentCore transport for the existing durable agent workers."""

import hmac
import importlib
import logging
import os
import random
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any

from bedrock_agentcore.identity.auth import requires_api_key
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

app = BedrockAgentCoreApp()
logger = logging.getLogger(__name__)
_initialized = threading.Event()
_initialize_lock = threading.Lock()
CONFLICT = 409
CREDENTIALS = ("OPENROUTER_API_KEY", "UNDERCOVER_API_KEY", "DATABASE_URL")


class Payload(BaseModel):
    """Strict operation arguments; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation: str


NonEmpty = Annotated[str, Field(min_length=1)]


class Health(Payload):
    pass


class ReconcileMemory(Payload):
    pass


class WorkRun(Payload):
    run_id: NonEmpty
    lease_token: NonEmpty


class Claim(Payload):
    claim_id: NonEmpty


class RunClaim(Claim):
    thread_id: NonEmpty
    claim_lease_token: NonEmpty


class WorkRound(Payload):
    round_id: NonEmpty
    lease_token: NonEmpty


class CarryRound(WorkRound):
    proposal_id: NonEmpty


OPERATIONS: dict[str, type[Payload]] = {
    "health": Health,
    "reconcile_memory": ReconcileMemory,
    "work_run": WorkRun,
    "work_round": WorkRound,
    "carry_round_on": CarryRound,
    "run_durable_claim": RunClaim,
    "run": RunClaim,
    "resume_claim": Claim,
}


def _on_runtime() -> bool:
    return any(
        name.startswith("AGENTCORE_CREDENTIAL_") and name.endswith("_NAME")
        for name in os.environ
    )


def _fetch_identity_credentials() -> None:
    if not _on_runtime():
        return
    values: dict[str, str] = {}
    for name in CREDENTIALS:
        provider = os.getenv(f"AGENTCORE_CREDENTIAL_{name}_NAME")
        if not provider:
            raise RuntimeError(f"Missing Identity provider for {name}.")

        def get_key(api_key: str) -> str:
            return api_key

        value = requires_api_key(provider_name=provider)(get_key)()
        if not value:
            raise RuntimeError(f"Identity returned an empty credential for {name}.")
        values[name] = value
    os.environ.update(values)


def _open_checkpoint_pool() -> None:
    if os.getenv("DURABLE_CHECKPOINTER") == "memory":
        return
    if not os.getenv("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is required for the durable agent.")
    importlib.import_module("agent.graph")._checkpointer()


def initialize() -> None:
    """Initialize exactly once after a successful first request."""
    with _initialize_lock:
        if _initialized.is_set():
            return
        if _on_runtime():
            random.seed()
        _fetch_identity_credentials()
        if not os.getenv("UNDERCOVER_API_KEY"):
            raise RuntimeError("UNDERCOVER_API_KEY is required for the agent.")
        _open_checkpoint_pool()
        _initialized.set()


def _authorized(context: Any) -> bool:
    if _on_runtime():
        return True
    headers = getattr(context, "request_headers", None) or {}
    supplied = headers.get("authorization") or headers.get("Authorization") or ""
    expected = f"Bearer {os.environ['UNDERCOVER_API_KEY']}"
    return hmac.compare_digest(supplied, expected)


def _validate(payload: Any) -> Payload:
    if not isinstance(payload, dict) or not isinstance(payload.get("operation"), str):
        raise HTTPException(400, "A JSON object with an operation is required")
    model = OPERATIONS.get(payload["operation"])
    if model is None:
        raise HTTPException(400, "Unknown operation")
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        details = error.errors(
            include_input=False, include_context=False, include_url=False
        )
        raise HTTPException(400, str(details)) from error


@contextmanager
def _backend(service: Any) -> Iterator[Any]:
    client = service.backend_client()
    try:
        yield service.BackendApi(client)
    finally:
        client.close()


def _cleanup(action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        logger.exception("Could not clean up agent work")


@dataclass
class Work:
    run: Callable[[], None]
    release: Callable[[], None] = lambda: None
    abort: Callable[[], None] = lambda: None


def _prepare_claim_resume(service: Any, payload: Claim) -> Work:
    with service._resume_lock:
        if payload.claim_id in service._resuming_claims:
            raise HTTPException(CONFLICT, "The claim is already being resumed")
        service._resuming_claims.add(payload.claim_id)

    def release() -> None:
        with service._resume_lock:
            service._resuming_claims.discard(payload.claim_id)

    try:
        saved = service._saved_claim_resume(payload.claim_id)
        token = None
        capability = None
        if saved.status == "rejected":
            token = uuid.uuid4().hex
            with _backend(service) as api:
                claim = api.take_sent_back_claim(payload.claim_id, token)
                capability = str(claim["claim_lease_token"])
        else:
            with _backend(service) as api:
                claim = api.take_signed_off_claim(payload.claim_id)
                capability = str(claim["claim_lease_token"])
        answer = {
            "status": saved.status,
            "handler": saved.handler_id,
            "rejection_note": saved.rejection_note,
        }
        return Work(lambda: service._run(saved, answer, token, capability), release)
    except BaseException:
        release()
        raise


def _prepare(payload: Payload) -> Work:
    service = importlib.import_module("agent.service")
    if isinstance(payload, ReconcileMemory):
        reconciler = importlib.import_module("agent.reconcile")

        def reconcile() -> None:
            if reconciler.reconcile_once():
                raise RuntimeError("Memory reconciliation has incomplete work.")

        return Work(reconcile)
    if isinstance(payload, WorkRun):
        owner = service.prepare_owned_run(payload.run_id, payload.lease_token)
        return Work(
            lambda: service.work_owned_run(owner),
            abort=lambda: service.fail_work(
                owner, "The agent could not start the work"
            ),
        )
    if isinstance(payload, WorkRound):
        proposal_id = payload.proposal_id if isinstance(payload, CarryRound) else None
        owner = service.prepare_owned_round(
            payload.round_id, payload.lease_token, proposal_id
        )
        return Work(
            lambda: service.work_owned_round(owner, proposal_id),
            abort=lambda: service.fail_work(
                owner, "The agent could not start the work"
            ),
        )
    if isinstance(payload, RunClaim):
        request = service.RunRequest(
            claim_id=payload.claim_id,
            thread_id=payload.thread_id,
            claim_lease_token=payload.claim_lease_token,
        )
        return Work(lambda: service._run(request, None))
    if isinstance(payload, Claim):
        return _prepare_claim_resume(service, payload)
    raise HTTPException(400, "Unknown operation")


def _start_work(operation: str, work: Work) -> None:
    try:
        task_id = app.add_async_task(operation)
    except BaseException:
        _cleanup(work.abort)
        _cleanup(work.release)
        raise

    def run() -> None:
        try:
            work.run()
        except Exception:
            logger.exception("Agent operation %s failed", operation)
        finally:
            try:
                _cleanup(work.release)
            finally:
                app.complete_async_task(task_id)

    try:
        thread = threading.Thread(
            target=run, name=f"undercover-{operation}", daemon=True
        )
        thread.start()
    except BaseException:
        try:
            _cleanup(work.abort)
            _cleanup(work.release)
        finally:
            app.complete_async_task(task_id)
        raise


@app.entrypoint
def invoke(payload: Any, context: Any = None) -> dict[str, Any]:
    """Validate, claim and start work, registering its full lifetime."""
    request = _validate(payload)
    initialize()
    if isinstance(request, Health):
        return {"healthy": True}
    if not _authorized(context):
        raise HTTPException(401, "Bearer authentication is required")
    try:
        work = _prepare(request)
    except Exception as error:
        if getattr(error, "status_code", None) == CONFLICT:
            return {"refused": str(getattr(error, "detail", "Work refused"))}
        raise
    _start_work(request.operation, work)
    return {"accepted": True}

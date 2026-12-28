"""AgentCore app for durable UnderCover handler conversations."""

import importlib
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from bedrock_agentcore.identity.auth import requires_api_key
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from starlette.exceptions import HTTPException

from backend.observability import copilot_trace_id, log_event
from copilot.memory import HandlerMemoryConfig

app = BedrockAgentCoreApp()
logger = logging.getLogger(__name__)
_initialized = threading.Event()
_initialize_lock = threading.Lock()
_active_lock = threading.Lock()
_active_conversations: set[str] = set()
CONFLICT = 409
CREDENTIALS = ("OPENROUTER_API_KEY", "DATABASE_URL")
SESSION_ID_PATTERN = r"^[A-Za-z0-9-]{33,100}$"


class Payload(BaseModel):
    """Strict operation arguments; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation: str


NonEmpty = Annotated[str, Field(min_length=1)]


class Health(Payload):
    pass


class CopilotTurn(Payload):
    bearer_token: SecretStr
    conversation_id: Annotated[str, Field(pattern=SESSION_ID_PATTERN)]
    turn_id: NonEmpty
    message: NonEmpty


class CopilotResume(Payload):
    bearer_token: SecretStr
    conversation_id: Annotated[str, Field(pattern=SESSION_ID_PATTERN)]
    turn_id: NonEmpty
    confirmation_id: NonEmpty
    accepted: bool


OPERATIONS: dict[str, type[Payload]] = {
    "health": Health,
    "run_copilot_turn": CopilotTurn,
    "resume_copilot": CopilotResume,
}


def _on_runtime() -> bool:
    return any(
        name.startswith("AGENTCORE_CREDENTIAL_") and name.endswith("_NAME")
        for name in os.environ
    )


def _fetch_identity_credentials() -> None:
    """Fetch only the model and database credentials used by this Runtime."""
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
    if _on_runtime() and os.getenv("DURABLE_CHECKPOINTER") == "memory":
        raise RuntimeError("Copilot Runtime requires durable PostgreSQL checkpoints.")
    if os.getenv("DURABLE_CHECKPOINTER") == "memory":
        return
    if not os.getenv("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is required for durable Copilot turns.")
    importlib.import_module("copilot.graph")._checkpointer()


def initialize() -> None:
    """Initialize credentials, configuration and durable state after a request."""
    with _initialize_lock:
        if _initialized.is_set():
            return
        _fetch_identity_credentials()
        if not os.getenv("OPENROUTER_API_KEY"):
            raise RuntimeError("OPENROUTER_API_KEY is required for the Copilot.")
        if _on_runtime() and not os.getenv("UNDERCOVER_GATEWAY_URL"):
            raise RuntimeError("UNDERCOVER_GATEWAY_URL is required on Runtime.")
        HandlerMemoryConfig.from_env()
        _open_checkpoint_pool()
        _initialized.set()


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


@dataclass
class Work:
    run: Callable[[], None]
    release: Callable[[], None]
    trace_id: str


def _prepare(payload: CopilotTurn | CopilotResume) -> Work:
    conversation_id = payload.conversation_id
    trace_id = copilot_trace_id(conversation_id, payload.turn_id)
    with _active_lock:
        if conversation_id in _active_conversations:
            raise HTTPException(CONFLICT, "The conversation already has active work")
        _active_conversations.add(conversation_id)

    def release() -> None:
        with _active_lock:
            _active_conversations.discard(conversation_id)

    def run() -> None:
        from copilot.api import CopilotApi  # noqa: PLC0415
        from copilot.graph import (  # noqa: PLC0415
            ResumeRequest,
            TurnRequest,
            resume_turn,
            run_turn,
        )

        api = CopilotApi(trace_id=trace_id)
        try:
            token = payload.bearer_token.get_secret_value()
            if isinstance(payload, CopilotTurn):
                run_turn(
                    api,
                    TurnRequest(
                        token,
                        payload.conversation_id,
                        payload.turn_id,
                        payload.message,
                    ),
                )
            else:
                resume_turn(
                    api,
                    ResumeRequest(
                        token,
                        payload.conversation_id,
                        payload.turn_id,
                        payload.accepted,
                    ),
                )
        finally:
            api.close()

    return Work(run, release, trace_id)


def _start_work(operation: str, work: Work) -> None:
    try:
        task_id = app.add_async_task(operation)
    except BaseException:
        work.release()
        raise

    def run() -> None:
        started = threading.current_thread().name
        log_event(
            logger,
            logging.INFO,
            "copilot_operation_started",
            trace_id=work.trace_id,
            operation=operation,
            worker=started,
        )
        outcome = "completed"
        try:
            work.run()
        except Exception as error:
            outcome = "failed"
            status_code = getattr(error, "status_code", None)
            log_event(
                logger,
                logging.ERROR,
                "copilot_operation_failed",
                trace_id=work.trace_id,
                operation=operation,
                exception_type=type(error).__name__,
                status_code=(
                    status_code
                    if isinstance(status_code, int)
                    and not isinstance(status_code, bool)
                    else None
                ),
            )
        finally:
            log_event(
                logger,
                logging.INFO if outcome == "completed" else logging.WARNING,
                "copilot_operation_finished",
                trace_id=work.trace_id,
                operation=operation,
                outcome=outcome,
            )
            try:
                work.release()
            finally:
                app.complete_async_task(task_id)

    try:
        threading.Thread(
            target=run, name=f"undercover-copilot-{operation}", daemon=True
        ).start()
    except BaseException:
        try:
            work.release()
        finally:
            app.complete_async_task(task_id)
        raise


@app.entrypoint
def invoke(payload: Any, context: Any = None) -> dict[str, Any]:
    """Validate one Copilot operation and track its complete async lifetime."""
    del context
    request = _validate(payload)
    initialize()
    if isinstance(request, Health):
        return {"healthy": True}
    if not isinstance(request, CopilotTurn | CopilotResume):
        raise HTTPException(400, "Unknown Copilot operation")
    try:
        work = _prepare(request)
    except HTTPException as error:
        if error.status_code == CONFLICT:
            return {"refused": str(error.detail)}
        raise
    _start_work(request.operation, work)
    return {"accepted": True}


def run_local() -> None:
    """Serve the local Copilot endpoint on loopback only."""
    app.run(port=8081, host="127.0.0.1")


if __name__ == "__main__":
    run_local()

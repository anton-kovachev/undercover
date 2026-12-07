"""Middleware: step logging, tool retries and the payout guardrail."""

from collections.abc import Callable
from typing import Any

import httpx
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolRetryMiddleware,
)
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command

from agent.api import BackendApi, BackendError

MAX_LOGGED_CHARACTERS = 500
MAX_REASONING_CHARACTERS = 4000
MODEL_CALL_LIMIT = 25
TOOL_RETRIES = 2

ToolHandler = Callable[[ToolCallRequest], ToolMessage | Command[Any]]


def clip(text: str, limit: int = MAX_LOGGED_CHARACTERS) -> str:
    """Keep a log line short."""
    return text if len(text) <= limit else text[:limit] + "..."


def reasoning(message: AIMessage) -> str | None:
    """Return provider-supplied reasoning when the message includes it."""
    value = message.additional_kwargs.get("reasoning")
    if isinstance(value, str) and value:
        return value
    metadata = message.response_metadata.get("reasoning")
    return metadata if isinstance(metadata, str) and metadata else None


class StepLoggingMiddleware(AgentMiddleware):
    """Records each model message and tool call as an event on the claim."""

    def __init__(self, api: BackendApi, claim_id: str) -> None:
        super().__init__()
        self._api = api
        self._claim_id = claim_id

    def after_model(self, state: Any, runtime: Any) -> None:  # noqa: ANN401, ARG002
        """Log what the model said."""
        message = state["messages"][-1]
        if isinstance(message, AIMessage) and message.text:
            self._api.record_event(self._claim_id, "agent_message", clip(message.text))
        if isinstance(message, AIMessage):
            trace = reasoning(message)
            if trace is not None:
                self._api.record_event(
                    self._claim_id,
                    "agent_reasoning",
                    clip(trace, MAX_REASONING_CHARACTERS),
                )

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        """Log the call and its result."""
        call = request.tool_call
        self._api.record_event(
            self._claim_id, "tool_call", clip(f"{call['name']}({call['args']})")
        )
        result = handler(request)
        if isinstance(result, ToolMessage):
            self._api.record_event(
                self._claim_id, "tool_result", clip(f"{call['name']}: {result.text}")
            )
        return result


class PayoutGuardrailMiddleware(AgentMiddleware):
    """Stops the agent from paying over the approval limit; the backend still checks."""

    def __init__(self, limit: float) -> None:
        super().__init__()
        self._limit = limit

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        """Block pay_claim for amounts over the limit."""
        call = request.tool_call
        if call["name"] == "pay_claim" and call["args"].get("amount", 0) > self._limit:
            return ToolMessage(
                content=(
                    f"Blocked: payouts over {self._limit:.2f} need a "
                    "handler's sign-off. "
                    "Do not pay. Say that the claim waits for sign-off."
                ),
                tool_call_id=call["id"],
                name=call["name"],
            )
        return handler(request)


class BackendRefusalMiddleware(AgentMiddleware):
    """Gives the backend's refusals to the model as the tool's result."""

    def wrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        """Turn a BackendError into a tool message the model can read."""
        try:
            return handler(request)
        except BackendError as error:
            call = request.tool_call
            return ToolMessage(
                content=f"Refused by the backend: {error}",
                tool_call_id=call["id"],
                name=call["name"],
                status="error",
            )


def build_middleware(
    api: BackendApi, claim_id: str, limit: float, retry_delay: float = 1.0
) -> list[AgentMiddleware[Any, Any, Any]]:
    """The agent's middleware, outermost first."""
    return [
        StepLoggingMiddleware(api, claim_id),
        ToolRetryMiddleware(
            max_retries=TOOL_RETRIES,
            retry_on=(httpx.TransportError,),
            initial_delay=retry_delay,
        ),
        BackendRefusalMiddleware(),
        PayoutGuardrailMiddleware(limit),
        ModelCallLimitMiddleware(run_limit=MODEL_CALL_LIMIT, exit_behavior="end"),
    ]

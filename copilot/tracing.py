"""Optional privacy-safe Langfuse events for Copilot turns."""

import logging
import os
from typing import Any, Protocol, runtime_checkable

from langfuse import Langfuse
from langfuse.types import TraceContext

from backend.observability import copilot_trace_id

logger = logging.getLogger(__name__)


@runtime_checkable
class CopilotTrace(Protocol):
    """The event interface used by one Copilot turn."""

    def event(self, name: str, output: dict[str, Any]) -> None:
        """Record a safe operational event."""

    def close(self, output: dict[str, Any]) -> None:
        """Record turn completion and flush queued events."""


class NoopCopilotTrace:
    """A no-op trace used when Langfuse is not configured or unavailable."""

    def event(self, name: str, output: dict[str, Any]) -> None:
        """Ignore one event."""

    def close(self, output: dict[str, Any]) -> None:
        """Ignore trace completion."""


class LangfuseCopilotTrace:
    """A Langfuse-backed trace that only accepts operational metadata."""

    def __init__(self, client: Langfuse, context: TraceContext) -> None:
        self._client = client
        self._context = context

    def event(self, name: str, output: dict[str, Any]) -> None:
        """Record an event without allowing telemetry errors to fail a turn."""
        try:
            self._client.create_event(
                trace_context=self._context,
                name=name,
                output=output,
            )
        except Exception:
            logger.warning("Optional Copilot Langfuse event could not be recorded.")

    def close(self, output: dict[str, Any]) -> None:
        """Record turn completion and flush queued events."""
        self.event("copilot_turn_finished", output)
        try:
            self._client.flush()
        except Exception:
            logger.warning("Optional Copilot Langfuse events could not be flushed.")


def start_trace(conversation_id: str, turn_id: str) -> CopilotTrace:
    """Create or resume a stable per-turn trace when credentials are configured."""
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        return NoopCopilotTrace()
    try:
        client = Langfuse(public_key=public_key, secret_key=secret_key)
        trace_id = copilot_trace_id(conversation_id, turn_id)
        return LangfuseCopilotTrace(client, TraceContext(trace_id=trace_id))
    except Exception:
        logger.warning("Optional Copilot Langfuse trace could not be initialized.")
        return NoopCopilotTrace()

"""Optional Langfuse tracing for one claim thread."""

import os
from typing import Any, Protocol

from langfuse import Langfuse
from langfuse.types import TraceContext


class Trace(Protocol):
    """The small tracing interface used by the agent."""

    def event(self, name: str, output: Any) -> None:
        """Record one claim event."""

    def close(self, output: Any = None, error: Exception | None = None) -> None:
        """Finish the claim trace."""


class NoopTrace:
    """A trace implementation for local tests and offline runs."""

    def event(self, name: str, output: Any) -> None:
        """Ignore one event."""

    def close(self, output: Any = None, error: Exception | None = None) -> None:
        """Ignore trace completion."""


class LangfuseTrace:
    """A Langfuse-backed claim trace."""

    def __init__(self, client: Langfuse, context: TraceContext) -> None:
        self._client = client
        self._context = context

    def event(self, name: str, output: Any) -> None:
        """Record one event as a child observation."""
        self._client.create_event(
            trace_context=self._context,
            name=name,
            output=output,
        )

    def close(self, output: Any = None, error: Exception | None = None) -> None:
        """Finish the root observation."""
        self.event(
            "claim_finished",
            {
                "output": output,
                "error": str(error) if error else None,
            },
        )
        self._client.flush()


def start_trace(
    claim_id: str,
    thread_id: str,
    run_id: str | None = None,
    evaluation_id: str | None = None,
    round_id: str | None = None,
) -> Trace:
    """Start a Langfuse trace when credentials are configured."""
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        return NoopTrace()
    client = Langfuse(public_key=public_key, secret_key=secret_key)
    trace_id = client.create_trace_id(seed=f"{claim_id}:{thread_id}")
    trace = LangfuseTrace(
        client,
        TraceContext(trace_id=trace_id),
    )
    trace.event(
        "claim_context",
        {
            "claim_id": claim_id,
            "thread_id": thread_id,
            "run_id": run_id,
            "evaluation_id": evaluation_id,
            "round_id": round_id,
        },
    )
    return trace


def start_round_trace(round_id: str, thread_id: str) -> Trace:
    """Start a Langfuse trace for an improvement round's own improver work."""
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        return NoopTrace()
    client = Langfuse(public_key=public_key, secret_key=secret_key)
    trace_id = client.create_trace_id(seed=f"round:{round_id}")
    trace = LangfuseTrace(
        client,
        TraceContext(trace_id=trace_id),
    )
    trace.event(
        "round_context",
        {"round_id": round_id, "thread_id": thread_id},
    )
    return trace

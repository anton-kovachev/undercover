from __future__ import annotations

from typing import Any

import pytest

from copilot import tracing


class StubLangfuse:
    instances: list[StubLangfuse] = []

    def __init__(self, *, public_key: str, secret_key: str) -> None:
        self.credentials = (public_key, secret_key)
        self.trace_ids: list[str] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.flushed = False
        self.instances.append(self)

    def create_event(
        self, *, trace_context: Any, name: str, output: dict[str, Any]
    ) -> None:
        self.trace_ids.append(trace_context["trace_id"])
        self.events.append((name, output))

    def flush(self) -> None:
        self.flushed = True


def test_tracing_is_a_noop_without_both_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret")

    trace = tracing.start_trace("conversation-id", "turn-id")

    assert isinstance(trace, tracing.NoopCopilotTrace)
    trace.event("copilot_model_call_started", {"call": 1})
    trace.close({"status": "done"})


def test_trace_id_is_stable_across_confirmation_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    StubLangfuse.instances.clear()
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret")
    monkeypatch.setattr(tracing, "Langfuse", StubLangfuse)

    first = tracing.start_trace("conversation-id", "turn-id")
    first.event("copilot_confirmation_waiting", {"operation": "sign_off"})
    first.close({"status": "waiting_for_confirmation"})
    resumed = tracing.start_trace("conversation-id", "turn-id")
    resumed.event("copilot_confirmation_answer_received", {"accepted": True})
    resumed.close({"status": "done"})

    assert len(StubLangfuse.instances[0].trace_ids) == 2
    assert len(StubLangfuse.instances[1].trace_ids) == 2
    assert StubLangfuse.instances[0].trace_ids == StubLangfuse.instances[1].trace_ids
    assert [client.events[0][0] for client in StubLangfuse.instances] == [
        "copilot_confirmation_waiting",
        "copilot_confirmation_answer_received",
    ]
    assert all(client.flushed for client in StubLangfuse.instances)


def test_langfuse_failures_do_not_escape_the_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenLangfuse:
        def __init__(self, *, public_key: str, secret_key: str) -> None:
            del public_key, secret_key

        def create_trace_id(self, *, seed: str) -> str:
            del seed
            return "f" * 32

        def create_event(
            self, *, trace_context: Any, name: str, output: dict[str, Any]
        ) -> None:
            del trace_context, name, output
            raise RuntimeError("Langfuse unavailable")

        def flush(self) -> None:
            raise RuntimeError("Langfuse unavailable")

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret")
    monkeypatch.setattr(tracing, "Langfuse", BrokenLangfuse)

    trace = tracing.start_trace("conversation-id", "turn-id")

    trace.event("copilot_tool_call_finished", {"status": "done"})
    trace.close({"status": "done"})

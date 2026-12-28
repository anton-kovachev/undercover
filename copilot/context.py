"""Ephemeral request data made available to Copilot tools."""

from dataclasses import dataclass, field
from threading import Lock

from agent.context import Route
from backend.copilot import CopilotHandlerIdentity
from copilot.api import CopilotApi
from copilot.tracing import CopilotTrace, NoopCopilotTrace

_STEP_LOCK = Lock()


@dataclass
class CopilotContext:
    """Per-turn context; credentials are never included in graph state/config."""

    api: CopilotApi
    bearer_token: str = field(repr=False)
    identity: CopilotHandlerIdentity
    conversation_id: str
    turn_id: str
    route: Route
    trace: CopilotTrace = field(default_factory=NoopCopilotTrace)
    _step_sequence: int = 0
    _model_calls: int = 0
    _input_tokens: int = 0
    _output_tokens: int = 0
    _cost: float = 0.0

    def next_step_sequence(self) -> int:
        """Allocate a unique, ordered step number for this graph invocation."""
        with _STEP_LOCK:
            self._step_sequence += 1
            return self._step_sequence

    def begin_model_call(self) -> int:
        """Count a provider invocation attempt before calling the model."""
        with _STEP_LOCK:
            self._model_calls += 1
            return self._model_calls

    def record_model_usage(
        self, input_tokens: int, output_tokens: int, cost: float
    ) -> None:
        """Accumulate provider usage returned by a successful model call."""
        with _STEP_LOCK:
            self._input_tokens += input_tokens
            self._output_tokens += output_tokens
            self._cost += cost

    def model_usage(self) -> tuple[int, int, int, float]:
        """Return this turn's calls, token totals and reported cost."""
        with _STEP_LOCK:
            return (
                self._model_calls,
                self._input_tokens,
                self._output_tokens,
                self._cost,
            )

"""The improver, driven by a stub model and a fake backend; nothing is called live."""

import ast
from typing import Any, cast

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

import agent.improver as improver_module
from agent.api import BackendError
from agent.improver import (
    build_improver,
    build_tools,
    decision_payload,
    drive,
    start_payload,
)
from agent.improver_api import ImproverApi


class Stub(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> "Stub":
        return self


class FakeApi:
    def __init__(self) -> None:
        self.proposed: list[dict[str, Any]] = []
        self.refuse_models = {"bad/model"}
        self.cost = 0.0

    def proposals(self, round_id: str) -> list[dict[str, Any]]:
        return list(reversed(self.proposed))

    def propose_configuration(self, round_id: str, body: dict[str, Any]) -> None:
        if body["model"] in self.refuse_models:
            raise BackendError(409, "bad/model is not an allowed model")
        self.proposed.append(
            {"kind": "configuration", "status": "pending", "handler_reason": None}
        )

    def set_cost(self, round_id: str, cost: float) -> None:
        self.cost = cost


def _call(model: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "propose_change",
                "args": {
                    "instructions": "Be precise.",
                    "model": model,
                    "reasoning_effort": "low",
                    "change_summary": "Tighter",
                    "reason": "Fewer misses",
                },
                "id": "call-1",
            }
        ],
    )


def _improver(api: FakeApi, messages: list[AIMessage]) -> Any:
    return build_improver(
        cast("ImproverApi", api),
        "recipe",
        "ROUND-1",
        lambda _: True,
        Stub(messages=iter(messages)),
        InMemorySaver(),
    )


def test_a_proposal_waits_for_a_handler_then_resumes() -> None:
    api = FakeApi()
    graph = _improver(api, [_call("openai/gpt-6-luna"), AIMessage(content="Done.")])
    assert drive(
        graph,
        cast("ImproverApi", api),
        "ROUND-1",
        start_payload({"round_id": "ROUND-1"}),
    ) == ("waiting")
    api.proposed[0]["status"] = "approved"
    api.proposed[0]["handler_reason"] = "Looks right"
    assert (
        drive(graph, cast("ImproverApi", api), "ROUND-1", decision_payload(True, ""))
        == "done"
    )


def test_a_model_that_is_not_allowed_never_reaches_a_handler() -> None:
    api = FakeApi()
    graph = _improver(
        api, [_call("bad/model"), _call("openai/gpt-6-luna"), AIMessage(content="ok")]
    )
    outcome = drive(
        graph,
        cast("ImproverApi", api),
        "ROUND-1",
        start_payload({"round_id": "ROUND-1"}),
    )
    assert outcome == "waiting"
    assert len(api.proposed) == 1


class TraceStub:
    """Records round-trace starts, events and closures for assertions."""

    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.events: list[tuple[str, Any]] = []
        self.closed: list[dict[str, Any]] = []

    def start(self, round_id: str, thread_id: str) -> "TraceStub":
        self.started.append((round_id, thread_id))
        return self

    def event(self, name: str, output: Any) -> None:
        self.events.append((name, output))

    def close(self, output: Any = None, error: Exception | None = None) -> None:
        self.closed.append({"output": output, "error": error})


def test_drive_produces_round_scoped_trace_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace = TraceStub()
    monkeypatch.setattr(improver_module, "start_round_trace", trace.start)
    api = FakeApi()
    graph = _improver(api, [_call("openai/gpt-6-luna"), AIMessage(content="Done.")])
    outcome = drive(
        graph,
        cast("ImproverApi", api),
        "ROUND-1",
        start_payload({"round_id": "ROUND-1"}),
    )
    assert outcome == "waiting"
    assert trace.started == [("ROUND-1", "improver-ROUND-1")]
    assert trace.events[0][0] == "improver_step"
    assert trace.events[0][1]["waiting_for_approval"] is True
    assert trace.closed == [{"output": {"status": "waiting"}, "error": None}]


class ResultsApi:
    """A fake backend exposing round/evaluation data for `read_results`."""

    def __init__(self) -> None:
        self.round_evals: list[dict[str, Any]] = []
        self.rounds: list[dict[str, Any]] = []

    def get_round(self, round_id: str) -> dict[str, Any]:
        return {"status": "evaluating", "cost": 0.1}

    def get_settings(self) -> dict[str, Any]:
        return {
            "settings": {"round_budget": 0.5},
            "models": [{"model": "openai/gpt-6-luna"}],
        }

    def get_run_configuration(self, version: Any) -> dict[str, Any]:
        return {"version": 1, "model": "openai/gpt-6-luna"}

    def round_evaluations(self, round_id: str) -> list[dict[str, Any]]:
        return self.round_evals

    def all_rounds(self) -> list[dict[str, Any]]:
        return self.rounds


def _claim(
    *,
    miss: str | None,
    grade: float | None,
    agent_reason: str = "Because the policy covers it.",
) -> dict[str, Any]:
    return {
        "handler_decision": "approve",
        "agent_decision": "approve" if miss is None else "decline",
        "miss_classification": miss,
        "agent_reason": agent_reason,
        "grade": grade,
        "grade_letter": "A" if grade and grade >= 2.5 else "C",
        "same_grounds": 0.9,
        "same_section": 0.8,
    }


def test_read_results_includes_misses_weaknesses_and_prior_rounds() -> None:
    api = ResultsApi()
    api.round_evals = [
        {
            "status": "completed",
            "set_label": "held_out",
            "tiny": False,
            "configuration_version": 1,
            "created_at": "2024-01-02T00:00:00",
            "metrics": {},
            "claims": [_claim(miss="over_decline", grade=None)],
        },
        {
            "status": "completed",
            "set_label": "evaluation",
            "tiny": False,
            "configuration_version": 1,
            "created_at": "2024-01-01T00:00:00",
            "metrics": {},
            "claims": [
                _claim(miss="over_decline", grade=1.0),
                _claim(miss=None, grade=0.5),
                _claim(miss=None, grade=2.9),
            ],
        },
    ]
    api.rounds = [
        {
            "round_id": "ROUND-1",
            "status": "finished",
            "verdict": "rolled_back",
            "verdict_reason": "Accuracy dropped",
            "before_scores": {"accuracy": 0.8},
            "after_scores": {"accuracy": 0.7},
        },
        {"round_id": "ROUND-2", "status": "running"},
    ]
    tools = build_tools(cast("ImproverApi", api), "ROUND-2", lambda _: True)
    read_results = next(t for t in tools if t.name == "read_results")
    result = ast.literal_eval(read_results.invoke({}))
    # Held-out claim content must never surface; only the visible "evaluation"
    # set's newest run is summarised.
    assert result["latest_evaluation_misses"] == [
        {
            "handler_decision": "approve",
            "agent_decision": "decline",
            "miss_classification": "over_decline",
            "agent_reason": "Because the policy covers it.",
        }
    ]
    weakest = result["weakest_correct_explanations"]
    assert [item["grade"] for item in weakest] == [0.5, 2.9]
    assert result["prior_round_evidence"] == [
        {
            "round_id": "ROUND-1",
            "status": "finished",
            "verdict": "rolled_back",
            "verdict_reason": "Accuracy dropped",
            "before_scores": {"accuracy": 0.8},
            "after_scores": {"accuracy": 0.7},
        }
    ]

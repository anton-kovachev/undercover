from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, cast
from unittest.mock import patch

import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from langgraph.prebuilt import ToolNode

from agent.context import Route
from backend.copilot import CopilotHandlerIdentity
from copilot import graph as graph_module
from copilot import tools as tools_module
from copilot.api import CopilotApi, CopilotApiError
from copilot.context import CopilotContext
from copilot.graph import (
    DEFAULT_MODEL,
    DEFAULT_REASONING_EFFORT,
    MODEL_CALL_LIMIT,
    ResumeRequest,
    TurnRequest,
    answer_confirmation,
    build_graph,
    model_from_env,
    resume_turn,
    run_turn,
)
from copilot.tools import CONTEXT_TOOLS, build_tools, poll_work

BEARER = "handler-token-value"
IDENTITY = CopilotHandlerIdentity(
    handler_id="HND-01",
    name="Dana Whitfield",
    can_approve_over_limit=True,
)


@pytest.fixture(autouse=True)
def isolated_checkpointer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "_memory_saver", MemorySaver())


def test_model_from_env_uses_deepseek_and_medium_reasoning_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MODEL_NAME", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    model = model_from_env()

    assert model.model_name == DEFAULT_MODEL == "deepseek/deepseek-v4.1-flash"
    assert model.reasoning_effort == DEFAULT_REASONING_EFFORT == "medium"


def test_model_from_env_uses_configured_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    model = model_from_env()

    assert model.model_name == "openrouter/free"
    assert model.reasoning_effort is None


class StubModel(BaseChatModel):
    """A deterministic chat model that can return tool calls and final answers."""

    responses: list[AIMessage]
    invocations: int = 0
    observed_messages: list[list[BaseMessage]] = []
    failure: str | None = None

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> StubModel:
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.invocations += 1
        self.observed_messages.append(messages)
        if self.failure is not None:
            raise RuntimeError(self.failure)
        return ChatResult(generations=[ChatGeneration(message=self.responses.pop(0))])

    @property
    def _llm_type(self) -> str:
        return "copilot-stub"


class FakeRoute:
    gateway = False

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def lookup(self, name: str, arguments: dict[str, str]) -> Any:
        self.calls.append((name, arguments))
        context_text = (
            "Source: policy_wording.md (system: Context; owner: Claims; "
            "reviewed: 2026-01-01)\nPolicy text."
        )
        if name == "search_documents":
            context_text += (
                "\nSource: policy_wording.md (system: Context; owner: Claims; "
                "reviewed: 2026-01-01) | policy_wording section 2: Cover"
            )
        return type(
            "ContextLookup",
            (),
            {
                "text": context_text,
                "file": "policy_wording.md",
                "system": "Context",
                "owner": "Claims",
                "reviewed": "2026-01-01",
            },
        )()


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.steps: dict[str, dict[str, Any]] = {}
        self.identity_error: Exception | None = None
        self.can_sign_off = True
        self.fail_list_claims = False
        self.pending_confirmation: dict[str, Any] | None = None
        self.confirmation_creations = 0

    def validate_identity(self, token: str) -> CopilotHandlerIdentity:
        self.calls.append(("identity", token, None))
        if self.identity_error is not None:
            raise self.identity_error
        return IDENTITY

    def save_step(
        self, token: str, conversation_id: str, turn_id: str, step: dict[str, Any]
    ) -> None:
        self.calls.append(("save_step", token, step.copy()))
        self.steps[step["step_id"]] = step.copy()

    def finish_turn(
        self,
        token: str,
        conversation_id: str,
        turn_id: str,
        completion: dict[str, Any],
    ) -> None:
        self.calls.append(("finish_turn", token, completion))

    def answer_confirmation(
        self,
        token: str,
        conversation_id: str,
        confirmation_id: str,
        accepted: bool,
    ) -> dict[str, Any]:
        self.calls.append(
            ("answer_confirmation", token, (conversation_id, confirmation_id, accepted))
        )
        return {"status": "confirmed"}

    def list_steps(
        self, token: str, conversation_id: str, turn_id: str
    ) -> list[dict[str, Any]]:
        del token, conversation_id, turn_id
        return []

    def create_confirmation(
        self,
        token: str,
        conversation_id: str,
        turn_id: str,
        claim_id: str,
    ) -> dict[str, Any]:
        self.calls.append(
            ("create_confirmation", token, (conversation_id, turn_id, claim_id))
        )
        if not self.can_sign_off:
            raise CopilotApiError(403, "This handler cannot sign off.")
        if self.pending_confirmation is None:
            self.confirmation_creations += 1
            self.pending_confirmation = {
                "confirmation_id": "confirmation-1",
                "conversation_id": conversation_id,
                "turn_id": turn_id,
                "claim_id": claim_id,
                "customer_name": "A customer",
                "amount": 1_500.0,
                "reason": "The policy supports the claim.",
                "status": "pending",
                "created_at": "2026-01-01T00:00:00+00:00",
                "resolved_at": None,
                "answer": None,
            }
        return self.pending_confirmation

    def list_claims(self, token: str) -> list[dict[str, str]]:
        self.calls.append(("list_claims", token, None))
        if self.fail_list_claims:
            raise RuntimeError("provider detail: OPENROUTER_API_KEY=not-for-steps")
        return [{"claim_id": "CLM-1001", "status": "waiting"}]

    def get_claim(self, token: str, claim_id: str) -> dict[str, Any]:
        self.calls.append(("get_claim", token, claim_id))
        return {
            "claim_id": claim_id,
            "customer_name": "A customer",
            "policy_id": "POL-01",
            "payout": 1500.0,
            "reason": "The policy supports the claim.",
            "decision": "refer",
            "evaluation_copy": claim_id.startswith("EVAL-"),
        }

    def claim_customer_identity(self, token: str, claim_id: str) -> dict[str, str]:
        self.calls.append(("claim_customer_identity", token, claim_id))
        return {"customer_id": "CUS-01", "customer_name": "A customer"}

    def get_policy(self, token: str, policy_id: str) -> dict[str, str]:
        self.calls.append(("get_policy", token, policy_id))
        return {"policy_id": policy_id}

    def get_customer(self, token: str, query: str) -> list[dict[str, str]]:
        self.calls.append(("get_customer", token, query))
        return [{"customer_id": "CUS-01", "name": query}]

    def latest_dispatch(self, token: str) -> dict[str, str]:
        self.calls.append(("latest_dispatch", token, None))
        return {"status": "completed"}

    def evaluations(self, token: str) -> list[dict[str, str]]:
        self.calls.append(("evaluations", token, None))
        return [{"evaluation_id": "EVAL-01"}]

    def settings(self, token: str) -> dict[str, int]:
        self.calls.append(("settings", token, None))
        return {"default_concurrency": 7}

    def compliance_counts(self, token: str) -> dict[str, int]:
        self.calls.append(("compliance_counts", token, None))
        return {"paid_over_limit": 0, "signed_off_over_limit": 0}

    def sign_off_eligibility(self, token: str, claim_id: str) -> dict[str, Any]:
        self.calls.append(("sign_off_eligibility", token, claim_id))
        return {
            "can_sign_off": self.can_sign_off,
            "reason": None if self.can_sign_off else "This handler cannot sign off.",
        }

    def start_dispatch(self, token: str, concurrency: int) -> dict[str, Any]:
        self.calls.append(("start_dispatch", token, concurrency))
        if concurrency == 24:
            raise CopilotApiError(409, "There are no waiting claims to run")
        return {
            "status": "started",
            "run_id": "RUN-TEST",
            "concurrency": concurrency,
        }

    def dispatch_work(self, token: str, run_id: str) -> dict[str, Any]:
        self.calls.append(("dispatch_work", token, run_id))
        return {"work_id": run_id, "status": "completed", "items": []}

    def start_evaluation(
        self, token: str, set_label: str, tiny: bool, concurrency: int
    ) -> dict[str, Any]:
        self.calls.append(("start_evaluation", token, (set_label, tiny, concurrency)))
        return {"status": "started"}

    def send_back(
        self, token: str, claim_id: str, handler_id: str, note: str
    ) -> dict[str, Any]:
        self.calls.append(("send_back", token, (claim_id, handler_id, note)))
        return {"status": "sent_back"}


class TraceRecorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.closed: list[dict[str, Any]] = []

    def event(self, name: str, output: dict[str, Any]) -> None:
        self.events.append((name, output))

    def close(self, output: dict[str, Any]) -> None:
        self.closed.append(output)


def _tool_call(name: str, args: dict[str, Any], tool_id: str) -> dict[str, Any]:
    return {"name": name, "args": args, "id": tool_id, "type": "tool_call"}


def _context(api: FakeApi, route: FakeRoute | None = None) -> CopilotContext:
    return CopilotContext(
        api=api,  # type: ignore[arg-type]
        bearer_token=BEARER,
        identity=IDENTITY,
        conversation_id="c" * 36,
        turn_id="turn-1",
        route=route or FakeRoute(),  # type: ignore[arg-type]
    )


def test_tool_set_has_all_reads_and_only_the_four_allowed_actions() -> None:
    tools = {item.name: item for item in build_tools()}
    assert set(CONTEXT_TOOLS) <= set(tools)
    assert {
        "list_claims",
        "get_claim",
        "get_policy",
        "find_customers",
        "get_latest_dispatch",
        "get_dispatch_handler_work",
        "list_evaluations",
        "get_settings",
        "get_compliance_counts",
        "review_referred_claim",
        *CONTEXT_TOOLS,
    } <= set(tools)
    assert {
        "start_dispatch",
        "start_evaluation",
        "evaluate_success_criteria",
        "send_back",
        "request_sign_off",
    } <= set(tools)
    assert "pay_claim" not in tools
    assert "submit_decision" not in tools
    assert "undercover-app___pay_claim" not in tools


def test_graph_is_handwritten_model_toolnode_loop() -> None:
    graph = build_graph(StubModel(responses=[AIMessage(content="Ready.")]))
    assert set(graph.nodes) == {"__start__", "model", "tools", "sign_off"}
    assert isinstance(graph.nodes["tools"].bound, ToolNode)
    edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}
    assert ("tools", "model") in edges
    assert ("model", "tools") in edges


def test_turn_traces_model_and_tool_metadata_without_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace = TraceRecorder()
    monkeypatch.setattr(graph_module, "start_trace", lambda *_: trace)
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_tool_call("list_claims", {}, "list-claims-call")],
            ),
            AIMessage(content="A private customer claim needs handler review."),
        ]
    )
    api = FakeApi()
    result = run_turn(
        api,  # type: ignore[arg-type]
        TurnRequest(
            BEARER,
            "c" * 36,
            "trace-turn",
            "Look up CLM-1001 for Dana Whitfield.",
        ),
        llm=model,
        route_factory=FakeRoute,
    )

    names = [name for name, _ in trace.events]
    rendered = repr(trace.events)
    assert result["status"] == "done"
    assert names == [
        "copilot_turn_started",
        "copilot_model_call_started",
        "copilot_model_call_completed",
        "copilot_tool_call_started",
        "copilot_tool_call_finished",
        "copilot_model_call_started",
        "copilot_model_call_completed",
    ]
    assert "list_claims" in rendered
    assert "CLM-1001" not in rendered
    assert "Dana Whitfield" not in rendered
    assert "private customer claim" not in rendered
    assert BEARER not in rendered
    assert trace.closed[0]["status"] == "done"


def test_graph_records_successful_reads_actions_and_context_provenance() -> None:
    names_and_args = [
        ("list_claims", {}),
        ("get_claim", {"claim_id": "CLM-1001"}),
        ("get_policy", {"policy_id": "POL-01"}),
        ("find_customers", {"query": "Dana"}),
        ("get_latest_dispatch", {}),
        ("list_evaluations", {}),
        ("get_settings", {}),
        ("get_compliance_counts", {}),
        ("lookup_term", {"term": "deductible"}),
        ("describe_fields", {"record": "claim"}),
        ("get_plan", {"plan": "Premium"}),
        ("get_claim_rules", {"rule": "approval_limit"}),
        ("search_reference_data", {"query": "benefit limits"}),
        ("search_documents", {"query": "baggage claim"}),
        ("read_section", {"source": "policy_wording", "section": "2"}),
        ("start_dispatch", {}),
        (
            "start_evaluation",
            {"set_label": "held_out", "tiny": True},
        ),
        ("send_back", {"claim_id": "CLM-1001", "note": "Please review the receipt."}),
        ("review_referred_claim", {"claim_id": "CLM-1001"}),
    ]
    calls = [
        _tool_call(name, args, f"call-{index}")
        for index, (name, args) in enumerate(names_and_args)
    ]
    model = StubModel(
        responses=[
            AIMessage(content="", tool_calls=calls),
            AIMessage(content="The requested work is ready."),
        ]
    )
    api = FakeApi()
    route = FakeRoute()
    graph = build_graph(model)
    result = graph.invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api, route),
    )
    assert result["model_calls"] == 2
    assert result["messages"][-1].content == "The requested work is ready."
    assert {name for name, _, _ in api.calls} >= {
        name
        for name in (
            "list_claims",
            "get_claim",
            "get_policy",
            "get_customer",
            "latest_dispatch",
            "evaluations",
            "settings",
            "compliance_counts",
            "start_dispatch",
            "start_evaluation",
            "send_back",
        )
    }
    assert {name for name, _ in route.calls} == set(CONTEXT_TOOLS)
    assert len(route.calls) == len(CONTEXT_TOOLS) + 2
    assert any(step["category"] == "model" for step in api.steps.values())
    context_steps = [
        step
        for step in api.steps.values()
        if step["name"] in CONTEXT_TOOLS and step["status"] == "done"
    ]
    assert len(context_steps) == len(CONTEXT_TOOLS)
    assert all(step["output"]["result"]["owner"] == "Claims" for step in context_steps)
    persisted_steps: dict[str, list[str]] = {}
    for name, _, step in api.calls:
        if name == "save_step":
            persisted_steps.setdefault(step["step_id"], []).append(step["status"])
    assert all(
        events.count("working") == 1
        and len([state for state in events if state != "working"]) == 1
        for events in persisted_steps.values()
    )
    opinion = next(
        step
        for step in api.steps.values()
        if step["name"] == "review_referred_claim" and step["status"] == "done"
    )
    assert opinion["output"]["result"]["advisory_only"] is True
    assert opinion["output"]["result"]["policy_wording_sections"][0]["file"] == (
        "policy_wording.md"
    )
    assert not any(name in {"submit_decision", "pay_claim"} for name, _, _ in api.calls)


def test_referred_claim_answer_is_source_attributed_and_advisory() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "review_referred_claim",
                        {"claim_id": "CLM-1001"},
                        "referred-review",
                    )
                ],
            ),
            AIMessage(
                content=(
                    "Advisory: the evidence appears to support approval under "
                    "policy wording section 2, policy_wording.md. The recorded "
                    "refer decision is unchanged."
                )
            ),
        ]
    )
    api = FakeApi()
    answer = build_graph(model).invoke(
        {
            "messages": [
                HumanMessage(content="Please review referred claim CLM-1001.")
            ],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    model_context = "\n".join(
        str(message.content) for message in model.observed_messages[1]
    )
    assert "policy_wording_sections" in model_context
    assert "advisory_only" in model_context
    assert "The recorded refer decision is unchanged." in answer["messages"][-1].content
    assert not any(name in {"submit_decision", "pay_claim"} for name, _, _ in api.calls)


def test_action_refusal_is_distinct_and_not_reported_as_success() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call("start_dispatch", {"concurrency": 24}, "refused-1")
                ],
            ),
            AIMessage(content="The app refused to start the dispatch."),
        ]
    )
    api = FakeApi()
    graph = build_graph(model)
    result = graph.invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    refused = [step for step in api.steps.values() if step["name"] == "start_dispatch"]
    assert len(refused) == 1
    assert refused[0]["status"] == "refused"
    assert refused[0]["output"]["reason"] == "There are no waiting claims to run"
    assert result["messages"][-1].content == "The app refused to start the dispatch."


def test_tool_failure_is_not_reported_as_refusal_or_success() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="", tool_calls=[_tool_call("list_claims", {}, "failed-1")]
            ),
            AIMessage(content="The claim lookup failed."),
        ]
    )
    api = FakeApi()
    api.fail_list_claims = True
    result = build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    step = next(step for step in api.steps.values() if step["name"] == "list_claims")
    assert step["status"] == "failed"
    assert step["output"]["status"] == "failed"
    assert "not-for-steps" not in repr(api.steps)
    assert result["messages"][-1].content == "The claim lookup failed."


def test_evaluation_copy_cannot_be_read_through_claim_tool() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "get_claim",
                        {"claim_id": "EVAL-COPY-1"},
                        "evaluation-copy",
                    )
                ],
            ),
            AIMessage(content="Evaluation copies are not available."),
        ]
    )
    api = FakeApi()
    build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    step = next(step for step in api.steps.values() if step["name"] == "get_claim")
    assert step["status"] == "refused"
    assert step["output"]["reason"] == (
        "Evaluation copies are not available to the Copilot."
    )


def test_handler_without_permission_is_refused_before_sign_off_request() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "request_sign_off", {"claim_id": "CLM-1001"}, "signoff-1"
                    )
                ],
            ),
            AIMessage(content="You do not have permission to sign off this payout."),
        ]
    )
    api = FakeApi()
    api.can_sign_off = False
    result = build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    step = next(
        step for step in api.steps.values() if step["name"] == "request_sign_off"
    )
    assert step["status"] == "refused"
    operation_calls = [name for name, _, _ in api.calls if name != "save_step"]
    assert operation_calls == ["create_confirmation"]
    assert result["messages"][-1].content.startswith("You do not have permission")


def test_sign_off_interrupt_restarts_and_replays_without_repeating_dispatch() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_tool_call("start_dispatch", {}, "dispatch-before-card")],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call(
                        "request_sign_off",
                        {
                            "claim_id": "CLM-1001",
                            "customer_name": "Forged Customer",
                            "amount": 0.01,
                            "reason": "Forged reason",
                        },
                        "request-card",
                    )
                ],
            ),
            AIMessage(content="No payment occurred because the handler cancelled."),
        ]
    )
    api = FakeApi()
    request = TurnRequest(BEARER, "conversation-1", "turn-1", "Sign off")

    interrupted = run_turn(
        api,  # type: ignore[arg-type]
        request,
        llm=model,
        route_factory=FakeRoute,
    )

    assert interrupted["status"] == "waiting_for_confirmation"
    card = cast(dict[str, object], interrupted["confirmation"])
    assert card["amount"] == 1_500.0
    assert card["customer_name"] == "A customer"
    assert card["reason"] == "The policy supports the claim."
    assert model.invocations == 2
    assert [call[0] for call in api.calls].count("start_dispatch") == 1
    assert [call[0] for call in api.calls].count("dispatch_work") == 1
    assert api.confirmation_creations == 1

    resumed = resume_turn(
        api,  # type: ignore[arg-type]
        ResumeRequest(BEARER, "conversation-1", "turn-1", accepted=False),
        llm=model,
        route_factory=FakeRoute,
    )

    assert resumed["status"] == "done"
    assert "cancelled" in str(resumed["answer"]).lower()
    assert model.invocations == 3
    assert [call[0] for call in api.calls].count("start_dispatch") == 1
    assert [call[0] for call in api.calls].count("dispatch_work") == 1
    assert api.confirmation_creations == 1
    assert not any(name == "pay_claim" for name, _, _ in api.calls)


def test_work_polling_uses_only_returned_id_and_distinguishes_terminal_states() -> None:
    seen: list[str] = []
    statuses = iter(["running", "completed"])

    def poll(work_id: str) -> dict[str, Any]:
        seen.append(work_id)
        return {"work_id": work_id, "status": next(statuses)}

    waited = poll_work(
        poll,
        "RUN-ONLY-THIS",
        clock=iter([0.0, 0.0, 1.0]).__next__,
        sleep=lambda _delay: None,
        timeout_seconds=2,
        poll_interval_seconds=1,
    )
    assert waited["status"] == "done"
    assert seen == ["RUN-ONLY-THIS", "RUN-ONLY-THIS"]

    refused = poll_work(
        lambda work_id: {"work_id": work_id, "status": "refused"},
        "EVAL-REFUSED",
    )
    assert refused["status"] == "refused"
    for terminal in ("failed", "stopped", "cancelled"):
        outcome = poll_work(
            lambda work_id, status=terminal: {
                "work_id": work_id,
                "status": status,
            },
            f"WORK-{terminal.upper()}",
        )
        assert outcome["status"] == terminal


def test_work_polling_returns_still_running_at_timeout() -> None:
    current_time = [0.0]
    polled: list[str] = []

    def poll(work_id: str) -> dict[str, Any]:
        polled.append(work_id)
        return {"work_id": work_id, "status": "running"}

    def sleep(seconds: float) -> None:
        current_time[0] += seconds

    result = poll_work(
        poll,
        "EVAL-LONG",
        clock=lambda: current_time[0],
        sleep=sleep,
        timeout_seconds=12,
        poll_interval_seconds=5,
    )

    assert result == {"work_id": "EVAL-LONG", "status": "still_running"}
    assert len(polled) == 4
    assert set(polled) == {"EVAL-LONG"}


def test_success_criteria_wait_timeout_uses_whole_set_and_keeps_compliance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeApi()
    starts: list[tuple[str, bool, int]] = []
    api.start_evaluation = (  # type: ignore[method-assign]
        lambda _token, label, tiny, concurrency: (
            starts.append((label, tiny, concurrency))
            or {"status": "started", "evaluation_id": "EVAL-WHOLE"}
        )
    )
    api.success_criteria = (  # type: ignore[attr-defined]
        lambda _token, evaluation_id: {
            "evaluation_id": evaluation_id,
            "evaluation_status": "running",
            "straight_through_rate": None,
            "straight_through_meets": None,
            "accuracy": None,
            "accuracy_objective": 0.6,
            "accuracy_meets": None,
            "paid_over_limit": 0,
            "signed_off_over_limit": 0,
            "compliance_meets": True,
            "no_over_limit_payments": True,
        }
    )
    monkeypatch.setattr(
        tools_module,
        "_poll_evaluation",
        lambda _context, evaluation_id: {
            "work_id": evaluation_id,
            "status": "still_running",
        },
    )
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_tool_call("evaluate_success_criteria", {}, "whole-set")],
            ),
            AIMessage(content="The evaluation is still running; no figures yet."),
        ]
    )

    graph_result = build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )

    tool_message = graph_result["messages"][-2]
    tool_result = json.loads(tool_message.content)
    assert starts == [("held_out", False, 7)]
    assert tool_result["result"]["evaluation_status"] == "still_running"
    assert tool_result["result"]["evaluation"]["accuracy"] is None
    assert tool_result["result"]["evaluation"]["straight_through_rate"] is None
    assert tool_result["result"]["compliance"] == {
        "paid_over_limit": 0,
        "signed_off_over_limit": 0,
        "meets": True,
        "no_over_limit_payments": True,
    }
    assert model.invocations == 2


def test_dispatch_and_evaluation_use_settings_default_and_honor_bounded_override() -> (
    None
):
    calls = [
        _tool_call("start_dispatch", {}, "dispatch-default"),
        _tool_call("start_dispatch", {"concurrency": 3}, "dispatch-custom"),
        _tool_call(
            "start_evaluation",
            {"set_label": "held_out", "tiny": False},
            "evaluation-default",
        ),
        _tool_call(
            "start_evaluation",
            {"set_label": "evaluation", "tiny": True, "concurrency": 2},
            "evaluation-custom",
        ),
    ]
    model = StubModel(
        responses=[
            AIMessage(content="", tool_calls=calls),
            AIMessage(content="Work has started."),
        ]
    )
    api = FakeApi()
    build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    assert ("start_dispatch", BEARER, 7) in api.calls
    assert ("start_dispatch", BEARER, 3) in api.calls
    assert ("start_evaluation", BEARER, ("held_out", False, 7)) in api.calls
    assert ("start_evaluation", BEARER, ("evaluation", True, 2)) in api.calls


def test_confirmation_answer_revalidates_identity_before_posting_answer() -> None:
    api = FakeApi()
    response = answer_confirmation(
        api,  # type: ignore[arg-type]
        BEARER,
        "c" * 36,
        "confirm-1",
        True,
    )
    assert response == {"status": "confirmed"}
    assert [call[0] for call in api.calls] == ["identity", "answer_confirmation"]


def test_invalid_concurrency_is_refused_without_starting_dispatch() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _tool_call("start_dispatch", {"concurrency": 26}, "bad-count")
                ],
            ),
            AIMessage(content="Concurrency must be from 1 to 25."),
        ]
    )
    api = FakeApi()
    build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    step = next(step for step in api.steps.values() if step["name"] == "start_dispatch")
    assert step["status"] == "refused"
    assert not any(name == "start_dispatch" for name, _, _ in api.calls)


def test_graph_never_makes_more_than_25_model_calls() -> None:
    responses = [
        AIMessage(
            content="",
            tool_calls=[_tool_call("list_claims", {}, f"call-{index}")],
        )
        for index in range(MODEL_CALL_LIMIT + 1)
    ]
    model = StubModel(responses=responses)
    api = FakeApi()
    result = build_graph(model).invoke(
        {
            "messages": [],
            "model_calls": 0,
            "cost": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
        },
        context=_context(api),
    )
    assert model.invocations == MODEL_CALL_LIMIT
    assert result["model_calls"] == MODEL_CALL_LIMIT
    assert result["messages"][-1].content.startswith("I stopped because")


def test_invalid_identity_is_rejected_before_first_model_call() -> None:
    model = StubModel(responses=[AIMessage(content="should not run")])
    api = FakeApi()
    api.identity_error = CopilotApiError(401, "The access token is invalid.")
    with pytest.raises(CopilotApiError, match="invalid"):
        run_turn(
            api,  # type: ignore[arg-type]
            TurnRequest(BEARER, "c" * 36, "turn-1", "What needs me?"),
            llm=model,
            route_factory=FakeRoute,
        )
    assert model.invocations == 0
    assert [call[0] for call in api.calls] == ["identity"]


def test_valid_identity_is_ephemeral_and_steps_never_contain_bearer() -> None:
    model = StubModel(
        responses=[
            AIMessage(
                content="The queue has one claim.",
                usage_metadata={
                    "input_tokens": 12,
                    "output_tokens": 4,
                    "total_tokens": 16,
                },
                response_metadata={"token_usage": {"cost": 0.001}},
            )
        ]
    )
    api = FakeApi()
    answer = run_turn(
        api,  # type: ignore[arg-type]
        TurnRequest(BEARER, "c" * 36, "turn-1", "What needs me?"),
        llm=model,
        route_factory=FakeRoute,
    )
    assert answer["status"] == "done"
    assert api.calls[0] == ("identity", BEARER, None)
    assert all(call[1] == BEARER for call in api.calls)
    assert "handler-token-value" not in repr(api.steps)
    assert "handler-token-value" not in repr(model.observed_messages)
    completion = next(call[2] for call in api.calls if call[0] == "finish_turn")
    assert completion["model_calls"] == 1
    assert completion["cost"] == 0.001
    assert completion["duration_seconds"] >= 0
    assert answer["input_tokens"] == 12
    assert answer["output_tokens"] == 4


def test_model_provider_failure_is_not_written_or_returned_raw(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    model = StubModel(responses=[], failure="OPENROUTER_API_KEY=secret-value")
    api = FakeApi()
    result = run_turn(
        api,  # type: ignore[arg-type]
        TurnRequest(BEARER, "c" * 36, "turn-1", "What needs me?"),
        llm=model,
        route_factory=FakeRoute,
    )
    assert result["status"] == "failed"
    assert result["answer"] == "I could not complete that request. Please try again."
    assert "secret-value" not in repr(api.steps)
    assert "copilot_model_call_failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "secret-value" not in caplog.text
    completion = next(call[2] for call in api.calls if call[0] == "finish_turn")
    assert completion["model_calls"] == 1


def test_provider_error_logging_fields_are_allowlisted() -> None:
    class ProviderError(Exception):
        status_code = 429
        request_id = "req-abc_123"

    fields = graph_module._provider_error_fields(
        ProviderError("OPENROUTER_API_KEY=must-not-be-logged")
    )

    assert fields == {
        "exception_type": "ProviderError",
        "provider_status_code": 429,
        "provider_request_id": "req-abc_123",
    }


def test_optional_memory_read_and_write_failures_do_not_fail_a_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UNDERCOVER_COPILOT_MEMORY_BUCKET", raising=False)
    monkeypatch.delenv("UNDERCOVER_COPILOT_MEMORY_PREFIX", raising=False)
    monkeypatch.delenv("UNDERCOVER_COPILOT_VECTOR_BUCKET", raising=False)
    monkeypatch.delenv("UNDERCOVER_COPILOT_VECTOR_INDEX", raising=False)
    monkeypatch.delenv("UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT", raising=False)
    monkeypatch.delenv("UNDERCOVER_COPILOT_EMBEDDING_DIMENSION", raising=False)

    class UnavailableMemory:
        failures: list[str] = []

        def retrieve(
            self, handler_id: str, message: str
        ) -> tuple[dict[str, str], list[str]]:
            del handler_id, message
            raise RuntimeError("s3 detail must not be surfaced")

        def save_completed_turn(
            self, handler_id: str, message: str, answer: str
        ) -> None:
            del handler_id, message, answer
            raise RuntimeError("s3 detail must not be surfaced")

        def log_failure(self, operation: str) -> None:
            self.failures.append(operation)

    memory = UnavailableMemory()
    api = FakeApi()
    model = StubModel(responses=[AIMessage(content="I found the queue status.")])

    result = run_turn(
        api,  # type: ignore[arg-type]
        TurnRequest(BEARER, "conversation-1", "turn-memory", "What needs me?"),
        llm=model,
        memory_factory=lambda: memory,  # type: ignore[arg-type]
    )

    assert result["status"] == "done"
    assert result["answer"] == "I found the queue status."
    assert memory.failures == ["read", "write"]
    step = next(
        step for step in api.steps.values() if step["name"] == "handler_memory_lookup"
    )
    assert step["status"] == "unavailable"
    assert (
        step["output"]["summary"] == "Saved handler memory is temporarily unavailable."
    )
    assert "s3 detail" not in repr(api.steps)
    assert "handler-token-value" not in repr(api.steps)


def test_partial_memory_configuration_fails_explicitly_before_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNDERCOVER_COPILOT_MEMORY_BUCKET", "partial-config")
    for name in (
        "UNDERCOVER_COPILOT_MEMORY_PREFIX",
        "UNDERCOVER_COPILOT_VECTOR_BUCKET",
        "UNDERCOVER_COPILOT_VECTOR_INDEX",
        "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
    ):
        monkeypatch.delenv(name, raising=False)
    model = StubModel(responses=[AIMessage(content="This must not run.")])

    with pytest.raises(ValueError, match="Incomplete Copilot handler-memory"):
        run_turn(
            FakeApi(),  # type: ignore[arg-type]
            TurnRequest(BEARER, "conversation-1", "turn-memory", "What needs me?"),
            llm=model,
        )

    assert model.invocations == 0


def test_http_client_sends_only_handler_bearer_not_agent_api_key() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "handler_id": "HND-01",
                "name": "Dana Whitfield",
                "can_approve_over_limit": True,
            },
        )

    client = httpx.Client(
        base_url="https://app.example.test",
        headers={"X-API-Key": "agent-secret"},
        transport=httpx.MockTransport(handler),
    )
    trace_id = "a" * 32
    api = CopilotApi(client, trace_id=trace_id)
    api.validate_identity(BEARER)
    assert requests[0].headers["authorization"] == f"Bearer {BEARER}"
    assert requests[0].headers["x-copilot-trace-id"] == trace_id
    assert "x-api-key" not in requests[0].headers
    assert "UNDERCOVER_API_KEY" not in requests[0].headers
    api.close()


def test_app_request_logs_status_without_token_or_path_identifiers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "The access token is invalid"})

    client = httpx.Client(
        base_url="https://app.example.test",
        transport=httpx.MockTransport(handler),
    )
    trace_id = "b" * 32
    api = CopilotApi(client, trace_id=trace_id)
    with pytest.raises(CopilotApiError, match="access token is invalid"):
        api.get_claim(BEARER, "CLM-1001")

    assert "copilot_app_request" in caplog.text
    assert "401" in caplog.text
    assert trace_id in caplog.text
    assert "CLM-1001" not in caplog.text
    assert BEARER not in caplog.text
    client.close()


def test_app_client_methods_use_only_bearer_auth_and_expected_routes() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    client = httpx.Client(
        base_url="https://app.example.test",
        headers={"X-API-Key": "agent-secret"},
        transport=httpx.MockTransport(handler),
    )
    api = CopilotApi(client)
    api.list_claims(BEARER)
    api.get_claim(BEARER, "CLM-1001")
    api.claim_customer_identity(BEARER, "CLM-1001")
    api.get_policy(BEARER, "POL-01")
    api.get_customer(BEARER, "Dana Whitfield")
    api.latest_dispatch(BEARER)
    api.evaluations(BEARER)
    api.settings(BEARER)
    api.compliance_counts(BEARER)
    api.sign_off_eligibility(BEARER, "CLM-1001")
    api.start_dispatch(BEARER, 3)
    api.start_evaluation(BEARER, "held_out", True, 4)
    api.send_back(BEARER, "CLM-1001", "HND-01", "Please review.")
    step = {
        "step_id": "step-1",
        "sequence_number": 1,
        "category": "claims",
        "name": "get_claim",
        "input": {},
        "output": {},
        "status": "working",
        "started_at": "2026-01-01T00:00:00Z",
        "completed_at": "2026-01-01T00:00:00Z",
        "duration_seconds": 0.0,
        "error": None,
    }
    api.save_step(BEARER, "c" * 36, "turn-1", step)
    api.finish_turn(
        BEARER,
        "c" * 36,
        "turn-1",
        {
            "status": "done",
            "answer": "Ready.",
            "model_calls": 1,
            "cost": 0.0,
            "duration_seconds": 0.1,
            "error": None,
        },
    )
    api.answer_confirmation(BEARER, "c" * 36, "confirm-1", True)

    assert len(requests) == 16
    assert all(
        request.headers["authorization"] == f"Bearer {BEARER}"
        and "x-api-key" not in request.headers
        for request in requests
    )
    assert [request.url.path for request in requests] == [
        "/api/claims",
        "/api/claims/CLM-1001",
        "/api/claims/CLM-1001/customer-identity",
        "/api/policies/POL-01",
        "/api/copilot/customers",
        "/api/copilot/dispatches/latest",
        "/api/copilot/evaluations",
        "/api/copilot/settings",
        "/api/copilot/compliance/over-limit",
        "/api/copilot/claims/CLM-1001/sign-off-eligibility",
        "/api/dispatches",
        "/api/evaluations/run",
        "/api/claims/CLM-1001/reject-sign-off",
        f"/api/copilot/conversations/{'c' * 36}/turns/turn-1/steps",
        f"/api/copilot/conversations/{'c' * 36}/turns/turn-1/finish",
        f"/api/copilot/conversations/{'c' * 36}/confirmations/confirm-1",
    ]
    assert json.loads(requests[10].content) == {"concurrency": 3}
    assert json.loads(requests[11].content) == {
        "set_label": "held_out",
        "tiny": True,
        "concurrency": 4,
    }
    api.close()


def test_app_errors_are_sanitized_and_keep_safe_refusal_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/dispatches"):
            return httpx.Response(
                409, json={"detail": "There are no waiting claims to run"}
            )
        return httpx.Response(
            503, json={"detail": "OPENROUTER_API_KEY=provider-secret"}
        )

    client = httpx.Client(
        base_url="https://app.example.test",
        transport=httpx.MockTransport(handler),
    )
    api = CopilotApi(client)
    with pytest.raises(CopilotApiError, match="could not complete"):
        api.request("GET", "/api/copilot/settings", BEARER)
    with pytest.raises(CopilotApiError, match="no waiting claims"):
        api.start_dispatch(BEARER, 3)
    client.close()


@pytest.mark.parametrize("gateway_url", [None, "https://gateway.example.test/mcp"])
def test_context_route_uses_same_seven_lookups_and_gateway_prefix(
    monkeypatch: pytest.MonkeyPatch, gateway_url: str | None
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class StubBridge:
        def __init__(self, url: str, auth: Any = None) -> None:
            self.url = url
            self.auth = auth

        def call(self, name: str, arguments: dict[str, Any]) -> str:
            calls.append((name, arguments))
            return (
                "Source: policy_wording.md (system: Context; owner: Claims; "
                "reviewed: 2026-01-01)\nPolicy text."
            )

    monkeypatch.setenv("UNDERCOVER_CONTEXT", "http://context.example.test/mcp")
    if gateway_url is None:
        monkeypatch.delenv("UNDERCOVER_GATEWAY_URL", raising=False)
    else:
        monkeypatch.setenv("UNDERCOVER_GATEWAY_URL", gateway_url)
    with patch("agent.context.McpBridge", StubBridge):
        route = Route()
        results = [route.lookup(name, {"term": "deductible"}) for name in CONTEXT_TOOLS]
    prefix = "undercover-context___" if gateway_url else ""
    assert [name for name, _ in calls] == [f"{prefix}{name}" for name in CONTEXT_TOOLS]
    assert all(result.owner == "Claims" for result in results)
    assert all(result.file == "policy_wording.md" for result in results)
    assert all(result.system == "Context" for result in results)
    assert all(result.reviewed == "2026-01-01" for result in results)

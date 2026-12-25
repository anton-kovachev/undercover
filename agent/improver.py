"""The improver: a LangChain agent that works one round at a time.

Each round has its own thread. The two proposal tools pause for a handler
through human-in-the-loop middleware, and the Postgres checkpointer keeps the
round across a restart.
"""

import os
from collections import Counter
from collections.abc import Callable
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from pydantic import SecretStr

from agent.api import BackendError
from agent.improver_api import ImproverApi, JsonObject
from agent.main import DEFAULT_MODEL, OPENROUTER_BASE_URL
from agent.tracing import start_round_trace
from backend.pg_pool import get_pool

EVALUATION_CONCURRENCY = 25
RUNS_PER_VERSION = 3
PROPOSAL_TOOLS = {"propose_change": "configuration", "propose_recipe": "recipe"}

Evaluate = Callable[[str], bool]
"""Runs one evaluation by id; returns False if it was stopped early."""


class WorkLeaseMiddleware(AgentMiddleware):
    """Stop an improver before its next model or tool call after lease loss."""

    def __init__(self, check_work: Callable[[], None]) -> None:
        super().__init__()
        self._check_work = check_work

    def before_model(self, state: Any, runtime: Any) -> None:  # noqa: ANN401, ARG002
        """Check ownership before calling the model."""
        self._check_work()

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Check ownership before executing a tool."""
        self._check_work()
        return handler(request)


def thread_id(round_id: str) -> str:
    """Give each round its own checkpoint thread."""
    return f"improver-{round_id}"


def checkpointer() -> Any:  # noqa: ANN401
    """Use PostgreSQL checkpoints, or memory in isolated tests."""
    if os.getenv("DURABLE_CHECKPOINTER") == "memory":
        return InMemorySaver()
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for improver checkpoints")
    pool = get_pool(
        database_url, options="-c search_path=undercover", prepare_threshold=None
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return saver


def _score(evaluation: JsonObject) -> JsonObject:
    metrics = evaluation["metrics"]
    return {
        "set": evaluation["set_label"],
        "size": "tiny" if evaluation["tiny"] else "whole",
        "accuracy": metrics.get("accuracy"),
        "grade": metrics.get("average_grade"),
        "cost_per_claim": metrics.get("model_cost_per_claim"),
        "time_per_claim": metrics.get("time_per_claim"),
        "mistakes_by_kind": dict(
            Counter(
                claim["miss_classification"]
                for claim in evaluation["claims"]
                if claim.get("miss_classification")
            )
        ),
    }


WEAKEST_EXPLANATIONS = 5


def _newest_visible_evaluation(
    evaluations: list[JsonObject],
) -> JsonObject | None:
    """Find the newest completed, non-held-out evaluation; its claims are visible."""
    candidates = [
        item
        for item in evaluations
        if item["status"] == "completed" and item["set_label"] != "held_out"
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: str(item.get("created_at", "")))


def _latest_misses_and_weakest_explanations(
    evaluations: list[JsonObject],
) -> tuple[list[JsonObject], list[JsonObject]]:
    """Summarise the newest visible evaluation's misses and weakest explanations.

    Never names a claim: only the agent's own decision, reason and grade.
    """
    newest = _newest_visible_evaluation(evaluations)
    if newest is None:
        return [], []
    misses = [
        {
            "handler_decision": claim.get("handler_decision"),
            "agent_decision": claim.get("agent_decision"),
            "miss_classification": claim.get("miss_classification"),
            "agent_reason": claim.get("agent_reason"),
        }
        for claim in newest["claims"]
        if claim.get("miss_classification")
    ]
    correct = [
        claim for claim in newest["claims"] if not claim.get("miss_classification")
    ]
    weakest = sorted(
        correct,
        key=lambda claim: (
            claim.get("grade") if claim.get("grade") is not None else float("inf")
        ),
    )[:WEAKEST_EXPLANATIONS]
    weakest_explanations = [
        {
            "agent_reason": claim.get("agent_reason"),
            "grade": claim.get("grade"),
            "grade_letter": claim.get("grade_letter"),
            "same_grounds": claim.get("same_grounds"),
            "same_section": claim.get("same_section"),
        }
        for claim in weakest
    ]
    return misses, weakest_explanations


def _prior_round_evidence(rounds: list[JsonObject], round_id: str) -> list[JsonObject]:
    """Summarise earlier finished or stopped rounds, newest first."""
    return [
        {
            "round_id": item["round_id"],
            "status": item["status"],
            "verdict": item.get("verdict"),
            "verdict_reason": item.get("verdict_reason"),
            "before_scores": item.get("before_scores"),
            "after_scores": item.get("after_scores"),
        }
        for item in rounds
        if item["round_id"] != round_id and item["status"] in {"finished", "stopped"}
    ]


def build_tools(api: ImproverApi, round_id: str, evaluate: Evaluate) -> list[Any]:
    """Build the improver's tools for one round."""

    @tool
    def read_results() -> str:
        """Read the round, the current version, the objectives and the scores."""
        round_record = api.get_round(round_id)
        settings = api.get_settings()
        current = api.get_run_configuration(None)
        budget = settings["settings"]["round_budget"]
        round_evaluations = api.round_evaluations(round_id)
        misses, weakest_explanations = _latest_misses_and_weakest_explanations(
            round_evaluations
        )
        by_version: dict[int, list[JsonObject]] = {}
        for evaluation in round_evaluations:
            if evaluation["status"] == "completed":
                by_version.setdefault(evaluation["configuration_version"], []).append(
                    _score(evaluation)
                )
        return str(
            {
                "round_status": round_record["status"],
                "spent": round_record["cost"],
                "budget_left": budget - round_record["cost"],
                "current_version": current,
                "settings": settings["settings"],
                "allowed_models": settings["models"],
                "results_by_version": by_version,
                "latest_evaluation_misses": misses,
                "weakest_correct_explanations": weakest_explanations,
                "prior_round_evidence": _prior_round_evidence(
                    api.all_rounds(), round_id
                ),
            }
        )

    @tool
    def propose_change(  # noqa: PLR0913, PLR0917
        instructions: str,
        model: str,
        reasoning_effort: str,
        change_summary: str,
        reason: str,
    ) -> str:
        """Propose a new claim-agent version; a handler must approve it first."""
        return _decided(api, round_id, "configuration")

    @tool
    def run_evaluation(configuration_version: int, set_label: str, tiny: bool) -> str:
        """Run one evaluation of a version on the evaluation or held_out set."""
        try:
            created = api.create_evaluation(
                round_id, set_label, tiny, EVALUATION_CONCURRENCY, configuration_version
            )
        except BackendError as error:
            return f"Not run: {error.detail}"
        evaluation_id = str(created["evaluation_id"])
        done = sum(
            1
            for item in api.round_evaluations(round_id)
            if item["configuration_version"] == configuration_version
            and item["status"] == "completed"
        )
        api.set_progress(
            round_id,
            f"Evaluation {done + 1} of {RUNS_PER_VERSION} for version "
            f"{configuration_version}",
        )
        api.start_evaluation(evaluation_id)
        if not evaluate(evaluation_id):
            return "The evaluation stopped before it finished, so it has no scores."
        return str(_score(_evaluation(api, round_id, evaluation_id)))

    @tool
    def conclude_round() -> str:
        """Score the tried version and keep it or roll it back."""
        concluded = api.conclude(round_id)
        return f"{concluded['verdict']}: {concluded['verdict_reason']}"

    @tool
    def propose_recipe(recipe: str, change_summary: str, reason: str) -> str:
        """Propose an improved recipe; a handler must approve it first."""
        return _decided(api, round_id, "recipe")

    return [
        read_results,
        propose_change,
        run_evaluation,
        conclude_round,
        propose_recipe,
    ]


def _evaluation(api: ImproverApi, round_id: str, evaluation_id: str) -> JsonObject:
    for item in api.round_evaluations(round_id):
        if item["evaluation_id"] == evaluation_id:
            return item
    raise RuntimeError(f"Evaluation {evaluation_id} not found")


def _decided(api: ImproverApi, round_id: str, kind: str) -> str:
    """Report the handler's decision on the newest proposal of a kind."""
    for proposal in api.proposals(round_id):
        if proposal["kind"] == kind:
            reason = proposal.get("handler_reason") or "no reason given"
            if proposal["status"] == "approved":
                return f"Approved by a handler ({reason})."
            return f"{proposal['status']}: {reason}"
    return "No proposal was recorded."


def default_llm() -> BaseChatModel:
    """Build the improver's model: Luna at medium effort, or MODEL_NAME."""
    name = os.getenv("MODEL_NAME")
    return ChatOpenAI(
        model=name or DEFAULT_MODEL,
        base_url=OPENROUTER_BASE_URL,
        api_key=SecretStr(os.environ.get("OPENROUTER_API_KEY", "")),
        reasoning_effort=None if name else "medium",
        model_kwargs={"parallel_tool_calls": False},
        timeout=float(os.getenv("MODEL_TIMEOUT_SECONDS", "120")),
    )


def build_improver(  # noqa: PLR0913, PLR0917
    api: ImproverApi,
    recipe: str,
    round_id: str,
    evaluate: Evaluate,
    llm: BaseChatModel | None = None,
    saver: Any = None,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    """Build the recipe-driven improver with approval interrupts."""
    check_work = getattr(api, "check_work", None)
    prompt = (
        "You improve UnderCover's claim agent, one step at a time, by following "
        "the recipe. Call one tool at a time. Never name a claim or use a claim's "
        "content as an example.\n\n"
        f"# Recipe\n{recipe}"
    )
    return create_agent(
        model=llm or default_llm(),
        tools=build_tools(api, round_id, evaluate),
        system_prompt=prompt,
        middleware=[
            *([WorkLeaseMiddleware(check_work)] if check_work else []),
            HumanInTheLoopMiddleware(
                interrupt_on={
                    name: {"allowed_decisions": ["approve", "reject"]}
                    for name in PROPOSAL_TOOLS
                }
            ),
        ],
        checkpointer=saver if saver is not None else checkpointer(),
    )


def _record_pending(api: ImproverApi, round_id: str, request: JsonObject) -> str | None:
    """Save the interrupted proposal; return a refusal if it can't be made."""
    kind = PROPOSAL_TOOLS[request["name"]]
    for proposal in api.proposals(round_id):
        if proposal["kind"] == kind and proposal["status"] == "pending":
            return None
    try:
        if kind == "configuration":
            api.propose_configuration(round_id, request["args"])
        else:
            api.propose_recipe(round_id, request["args"])
    except BackendError as error:
        return error.detail
    return None


def drive(graph: Any, api: ImproverApi, round_id: str, payload: Any) -> str:  # noqa: ANN401
    """Run until the round finishes or waits for a handler.

    Returns "waiting" at a proposal and "done" when the improver has finished.
    A proposal the backend refuses, such as a model that is not allowed, goes
    straight back to the improver without reaching a handler.
    """
    config = {"configurable": {"thread_id": thread_id(round_id)}}
    trace = start_round_trace(round_id, thread_id(round_id))
    try:
        while True:
            result = graph.invoke(payload, config, durability="sync")
            cost = _improver_cost(result)
            api.set_cost(round_id, cost)
            interrupts = result.get("__interrupt__")
            trace.event(
                "improver_step",
                {"cost": cost, "waiting_for_approval": bool(interrupts)},
            )
            if not interrupts:
                trace.close({"status": "done"})
                return "done"
            request = interrupts[0].value["action_requests"][0]
            refusal = _record_pending(api, round_id, request)
            if refusal is None:
                trace.close({"status": "waiting"})
                return "waiting"
            payload = Command(
                resume={"decisions": [{"type": "reject", "message": refusal}]}
            )
    except Exception as error:
        trace.close(error=error)
        raise


def _improver_cost(result: JsonObject) -> float:
    """Add up what the provider reported for the improver's own replies."""
    total = 0.0
    for message in result.get("messages", []):
        metadata = getattr(message, "response_metadata", None) or {}
        usage = getattr(message, "usage_metadata", None) or {}
        total += float(
            usage.get("cost") or metadata.get("token_usage", {}).get("cost") or 0
        )
    return total


def decision_payload(approved: bool, reason: str) -> Command:
    """Turn a handler's decision into what the improver resumes with."""
    decision: JsonObject = (
        {"type": "approve"}
        if approved
        else {"type": "reject", "message": reason or "Rejected by a handler"}
    )
    return Command(resume={"decisions": [decision]})


def start_payload(round_record: JsonObject) -> JsonObject:
    """The first message of a round."""
    return {
        "messages": [
            {
                "role": "user",
                "content": f"Start improvement round {round_record['round_id']}. "
                f"Reason: {round_record.get('reason') or 'none given'}.",
            }
        ]
    }

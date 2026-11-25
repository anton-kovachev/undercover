"""The improver, driven by a stub model and a fake backend; nothing is called live."""

from typing import Any, cast

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent.api import BackendError
from agent.improver import (
    build_improver,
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

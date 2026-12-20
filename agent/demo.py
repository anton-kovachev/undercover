"""A scripted model, so the product runs end to end without an API key."""

import json
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent.api import BackendApi, backend_client
from agent.dispatcher import dispatch, run_dispatch
from agent.main import run
from agent.standin import StandInModel, calculate_call, calculated_payout

DEMO_REASON = "Demo agent: the claim is approved for the amount claimed."
DEMO_SECTION = "Demo"
CALCULATE_STEP = 1
DECIDE_STEP = 2
PAY_STEP = 3


class DemoModel(BaseChatModel):
    """Looks up the claim, calculates and approves it, tries to pay, then reports."""

    @property
    def _llm_type(self) -> str:
        return "undercover-demo"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "DemoModel":  # noqa: ANN401, ARG002
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,  # noqa: ARG002
        run_manager: CallbackManagerForLLMRun | None = None,  # noqa: ARG002
        **kwargs: Any,  # noqa: ANN401, ARG002
    ) -> ChatResult:
        claim_id = str(messages[1].content).removeprefix("Decide claim ").rstrip(".")
        step = sum(isinstance(message, AIMessage) for message in messages)
        reply = self._reply(step, claim_id, messages)
        return ChatResult(generations=[ChatGeneration(message=reply)])

    def _reply(
        self, step: int, claim_id: str, messages: list[BaseMessage]
    ) -> AIMessage:
        if step == 0:
            return call("get_claim", claim_id=claim_id)
        if step == CALCULATE_STEP:
            return calculate_call(claim_id, claimed_amount(messages))
        amount = calculated_payout(messages)
        if step == DECIDE_STEP:
            return call(
                "submit_decision",
                claim_id=claim_id,
                decision="approve",
                payout=amount,
                reason=DEMO_REASON,
                policy_section=DEMO_SECTION,
            )
        if step == PAY_STEP:
            return call("pay_claim", claim_id=claim_id, amount=amount)
        return AIMessage(content="Decision recorded by the demo agent.")


def call(name: str, **args: Any) -> AIMessage:  # noqa: ANN401
    """An AI message that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


def claimed_amount(messages: list[BaseMessage]) -> float:
    """Read the amount claimed from the get_claim result."""
    for message in messages:
        if isinstance(message, ToolMessage) and message.name == "get_claim":
            return json.loads(str(message.content))["amount_claimed"]
    raise ValueError("the claim was not read")


def demo_runner(claim_id: str, thread_id: str) -> None:
    """Run the agent on a claim with the scripted model."""
    run(claim_id, thread_id, DemoModel())


def demo_dispatch_runner(concurrency: int) -> dict[str, object]:
    """Run a bounded dispatch in-process with the scripted stand-in model.

    Used in place of `backend.runner.start_dispatch` for the e2e demo app, so
    Playwright can prove a real dispatch without an agent service or a model.
    """
    return dispatch(concurrency, llm_factory=StandInModel)


def demo_resume_dispatch_runner(run_id: str, concurrency: int) -> dict[str, object]:
    """Resume one persisted dispatch run in-process with the stand-in model."""
    client = backend_client()
    try:
        api = BackendApi(client)
        return run_dispatch(api, run_id, concurrency, llm_factory=StandInModel)
    finally:
        client.close()

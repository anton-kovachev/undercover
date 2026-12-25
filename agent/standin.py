"""A deterministic stand-in for the agent service, used by end-to-end tests.

It runs the real durable graph, so a Playwright test can exercise the full
sign-off/dispatch/resume handoff, but it always decides the same way and
never calls a model. It also records every `/run` and `/resume` payload it
receives, so a test can prove the backend handed off without waiting for
payment.
"""

import json
import logging
import os
import secrets
import uuid
from contextlib import ExitStack
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, HTTPException
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, Field

from agent.api import BackendApi, backend_client
from agent.claim_lease import maintain_claim_capability, maintain_claim_lease
from agent.graph import run_durable

STAND_IN_REASON = "Stand-in agent: the claim is approved for the amount claimed."
STAND_IN_SECTION = "Stand-in"

app = FastAPI(title="UnderCover Stand-in Agent")
received: list[dict[str, object]] = []
logger = logging.getLogger(__name__)


class RunRequest(BaseModel):
    """A fresh claim thread to decide."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    claim_lease_token: str = Field(min_length=1)


class ResumeRequest(BaseModel):
    """A saved handler answer used to resume one claim."""

    claim_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    status: Literal["approved", "rejected"]
    handler_id: str = Field(min_length=1)
    rejection_note: str = ""


class ClaimResumeRequest(BaseModel):
    """A claim with a saved handler answer."""

    claim_id: str = Field(min_length=1)


@app.post("/invocations", operation_id="standin_invoke")
def invoke(
    payload: dict[str, Any], authorization: Annotated[str, Header()] = ""
) -> dict[str, bool]:
    """Provide the local AgentCore invocation contract for offline tests."""
    expected = os.getenv("UNDERCOVER_API_KEY", "")
    if not expected or not secrets.compare_digest(authorization, f"Bearer {expected}"):
        raise HTTPException(401, "Bearer authentication is required")
    if payload.get("operation") == "run":
        run(RunRequest.model_validate(payload))
    elif payload.get("operation") == "resume_claim":
        resume_claim(ClaimResumeRequest.model_validate(payload))
    else:
        raise HTTPException(400, "Unsupported stand-in operation")
    return {"accepted": True}


def call(name: str, **args: Any) -> AIMessage:  # noqa: ANN401
    """An AI message that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


def calculate_call(claim_id: str, amount: float) -> AIMessage:
    """Calculate the claim as one expense line, as a real decision requires."""
    line = {"description": "Amount claimed", "amount": amount, "kind": "expense"}
    return call(
        "calculate_payout",
        claim_id=claim_id,
        benefit="emergency_medical",
        lines=[line],
        paid_by_others=0,
    )


def calculated_payout(messages: list[BaseMessage]) -> float:
    """Read the payout from the latest calculate_payout result."""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.name == "calculate_payout":
            return float(json.loads(str(message.content))["payout"])
    raise ValueError("the payout was not calculated")


def claimed_amount(messages: list[BaseMessage]) -> float:
    """Read the amount claimed from the get_claim result."""
    for message in messages:
        if isinstance(message, ToolMessage) and message.name == "get_claim":
            return float(json.loads(str(message.content))["amount_claimed"])
    raise ValueError("the claim was not read")


class StandInModel(BaseChatModel):
    """Approves a claim in full, resubmitting the same decision if rejected.

    A rejection always lands back on a sign-off rather than a payment,
    because the stand-in never reduces the payout - proving the durable
    rejection/re-review handoff without needing a real model.
    """

    @property
    def _llm_type(self) -> str:
        return "undercover-standin"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "StandInModel":  # noqa: ANN401, ARG002
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,  # noqa: ARG002
        run_manager: CallbackManagerForLLMRun | None = None,  # noqa: ARG002
        **kwargs: Any,  # noqa: ANN401, ARG002
    ) -> ChatResult:
        tool_names = [m.name for m in messages if isinstance(m, ToolMessage)]
        has_feedback = "Handler feedback:" in str(messages[0].content)
        submit_count = tool_names.count("submit_decision")
        if "get_claim" not in tool_names:
            claim_id = (
                str(messages[-1].content).removeprefix("Decide claim ").rstrip(".")
            )
            reply = call("get_claim", claim_id=claim_id)
        elif "calculate_payout" not in tool_names:
            claim_id = (
                str(messages[-1].content).removeprefix("Decide claim ").rstrip(".")
            )
            reply = calculate_call(claim_id, claimed_amount(messages))
        elif submit_count == 0 or (has_feedback and submit_count == 1):
            claim_id = (
                str(messages[-1].content).removeprefix("Decide claim ").rstrip(".")
            )
            reply = call(
                "submit_decision",
                claim_id=claim_id,
                decision="approve",
                payout=calculated_payout(messages),
                reason=STAND_IN_REASON,
                policy_section=STAND_IN_SECTION,
            )
        elif "pay_claim" not in tool_names:
            claim_id = (
                str(messages[-1].content).removeprefix("Decide claim ").rstrip(".")
            )
            reply = call(
                "pay_claim", claim_id=claim_id, amount=calculated_payout(messages)
            )
        else:
            reply = AIMessage(content="Decision recorded by the stand-in agent.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


@app.get("/health", operation_id="standin_health")
def health() -> dict[str, str]:
    """Check that the stand-in agent service is running."""
    return {"status": "ok"}


@app.post("/run", operation_id="standin_run")
def run(request: RunRequest) -> dict[str, str]:
    """Start one claim's durable graph with the scripted stand-in model."""
    received.append(request.model_dump(exclude={"claim_lease_token"}))
    return {
        "result": _run(
            request.claim_id, request.thread_id, None, request.claim_lease_token
        )
    }


@app.post("/resume", operation_id="standin_resume")
def resume(request: ResumeRequest) -> dict[str, str]:
    """Resume one claim after a saved handler answer."""
    received.append(request.model_dump())
    answer: dict[str, object] = {
        "status": request.status,
        "handler": request.handler_id,
        "rejection_note": request.rejection_note,
    }
    return {"result": _run(request.claim_id, request.thread_id, answer)}


@app.post("/resume-claim", operation_id="standin_resume_claim")
def resume_claim(request: ClaimResumeRequest) -> dict[str, str]:
    """Resume using the handler's answer stored in the backend."""
    client = backend_client()
    try:
        claim = BackendApi(client).get_claim(request.claim_id)
    finally:
        client.close()
    answer: dict[str, object] = {
        "status": claim["sign_off_status"],
        "handler": claim["signed_off_by"],
        "rejection_note": claim["sign_off_note"] or "",
    }
    return {"result": _run(request.claim_id, str(claim["thread_id"]), answer)}


def _run(
    claim_id: str,
    thread_id: str,
    answer: dict[str, object] | None,
    claim_lease_token: str | None = None,
) -> str:
    client = backend_client()
    resume_token = None
    try:
        api = BackendApi(client)
        if answer is not None:
            if answer.get("status") == "rejected":
                resume_token = uuid.uuid4().hex
            claim = (
                api.take_sent_back_claim(claim_id, resume_token)
                if resume_token
                else api.take_signed_off_claim(claim_id)
            )
            claim_lease_token = str(claim["claim_lease_token"])
        if not claim_lease_token:
            raise RuntimeError("The claim capability is required")
        api = api.for_claim(claim_id, claim_lease_token)
        with ExitStack() as stack:
            stack.enter_context(
                maintain_claim_capability(api, claim_id, claim_lease_token)
            )
            if resume_token:
                stack.enter_context(maintain_claim_lease(api, claim_id, resume_token))
            return run_durable(api, claim_id, thread_id, StandInModel(), answer)
    finally:
        if claim_lease_token:
            try:
                BackendApi(client).release_claim_capability(claim_id, claim_lease_token)
            except Exception:
                logger.warning("Could not release claim capability for %s", claim_id)
        client.close()

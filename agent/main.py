"""The UnderCover Agent."""

import logging
import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import ollama
import openai
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from agent.api import BackendApi, BackendError, backend_client
from agent.claim_context import current_claim
from agent.claim_lease import maintain_claim_capability
from agent.middleware import MODEL_CALL_LIMIT, TOOL_RETRIES, build_middleware, clip
from agent.tools import build_tools
from agent.tracing import start_trace

load_dotenv()

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
DEFAULT_AGENT_RUNTIME = "langchain"
OLLAMA_RUNTIME = "ollama"
DEFAULT_OLLAMA_MODEL = "gemma3:1b"
NO_DECISION_REASON = "The agent could not reach a decision."
NO_DECISION_SECTION = "None"


def provider_reasoning(message: dict[str, Any]) -> str | None:
    """Pull the reasoning text out of an OpenRouter chat message."""
    for key in ("reasoning", "reasoning_content"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value
    details = message.get("reasoning_details")
    if isinstance(details, list):
        parts = [
            str(part.get("text") or part.get("summary") or "")
            for part in details
            if isinstance(part, dict)
        ]
        text = "\n".join(part for part in parts if part)
        return text or None
    return None


class ReasoningChatOpenAI(ChatOpenAI):
    """ChatOpenAI that keeps the reasoning OpenRouter returns with a reply."""

    def _create_chat_result(
        self,
        response: dict | openai.BaseModel,
        generation_info: dict | None = None,
    ) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        raw = response if isinstance(response, dict) else response.model_dump()
        for generation, choice in zip(
            result.generations, raw.get("choices", []), strict=False
        ):
            text = provider_reasoning(choice.get("message") or {})
            if text and isinstance(generation.message, AIMessage):
                generation.message.additional_kwargs["reasoning"] = text
        return result


def model(
    configured_model: str = DEFAULT_MODEL, effort: str = "low"
) -> ReasoningChatOpenAI:
    """Return MODEL_NAME if set, else the configured model at its effort."""
    name = os.getenv("MODEL_NAME")
    return ReasoningChatOpenAI(
        model=name or configured_model,
        base_url=OPENROUTER_BASE_URL,
        api_key=SecretStr(os.environ["OPENROUTER_API_KEY"]),
        reasoning_effort=None if name else effort,
        timeout=float(os.getenv("MODEL_TIMEOUT_SECONDS", "120")),
    )


def model_for(configuration: dict[str, Any]) -> ChatOpenAI:
    """Build the model a configuration version asks for."""
    return model(str(configuration["model"]), str(configuration["reasoning_effort"]))


def screening_model() -> ChatOpenAI:
    """Build the fixed hidden-instruction screening model."""
    return model("openai/gpt-6-luna", "none")


def current_model() -> ChatOpenAI:
    """Build the model of the configuration version that is current now."""
    client = backend_client()
    try:
        return model_for(BackendApi(client).get_run_configuration())
    finally:
        client.close()


def agent_runtime() -> str:
    """Return the configured agent runtime."""
    runtime = os.getenv("AGENT_RUNTIME", DEFAULT_AGENT_RUNTIME)
    if runtime not in {DEFAULT_AGENT_RUNTIME, OLLAMA_RUNTIME}:
        raise ValueError(
            f"AGENT_RUNTIME must be 'langchain' or 'ollama', not {runtime!r}."
        )
    return runtime


def ollama_model() -> str:
    """Return the Ollama model named in OLLAMA_MODEL."""
    return os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)


def refer_undecided(api: BackendApi, claim_id: str) -> None:
    """Hand a claim to a handler if the agent ended without deciding."""
    claim: dict[str, Any] = api.get_claim(claim_id)
    if claim["decision"] is None:
        api.record_decision(
            claim_id,
            "refer",
            0,
            NO_DECISION_REASON,
            NO_DECISION_SECTION,
            "UnderCover Agent",
        )


def run(  # noqa: PLR0913, PLR0917
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel | None = None,
    client: httpx.Client | None = None,
    retry_delay: float = 1.0,
    run_id: str | None = None,
    evaluation_id: str | None = None,  # noqa: PLR0913
) -> str:
    """Run the agent on one claim and return its final reply."""
    http = client or backend_client()
    try:
        context = current_claim.get()
        if context is not None and context.claim_id == claim_id:
            api = BackendApi(http).for_claim(claim_id, context.token)
            try:
                with maintain_claim_capability(api, claim_id, context.token):
                    return run_with_api(
                        api,
                        claim_id,
                        thread_id,
                        llm,
                        retry_delay,
                        run_id,
                        evaluation_id,
                    )
            finally:
                try:
                    api.release_claim_capability(claim_id, context.token)
                except Exception:
                    logger.warning(
                        "Could not release claim capability for %s", claim_id
                    )
        return run_with_api(
            BackendApi(http),
            claim_id,
            thread_id,
            llm,
            retry_delay,
            run_id,
            evaluation_id,
        )
    finally:
        if client is None:
            http.close()


def run_with_api(  # noqa: PLR0913, PLR0917
    api: BackendApi,
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel | None,
    retry_delay: float,
    run_id: str | None = None,
    evaluation_id: str | None = None,  # noqa: PLR0913
) -> str:
    """Start the claim, run the agent over it and make sure it ends with a decision."""
    claim = api.get_claim(claim_id)
    effective_thread_id = thread_id
    if claim["status"] == "waiting" or (
        claim["status"] == "in_progress" and api.claim_id != claim_id
    ):
        started = (
            api.start_claim(claim_id)
            if api.owner is not None
            else api.start_direct_claim(claim_id)
        )
        effective_thread_id = str(started["thread_id"])
        token = str(started["claim_lease_token"])
        api = api.for_claim(claim_id, token)
        try:
            with maintain_claim_capability(api, claim_id, token):
                return _run_started_claim(
                    api,
                    claim_id,
                    effective_thread_id,
                    llm,
                    retry_delay,
                    run_id,
                    evaluation_id,
                )
        finally:
            try:
                api.release_claim_capability(claim_id, token)
            except Exception:
                logger.warning("Could not release claim capability for %s", claim_id)
    elif claim["status"] == "error":
        raise RuntimeError("Errored claims must be retried through the backend.")
    return _run_started_claim(
        api, claim_id, effective_thread_id, llm, retry_delay, run_id, evaluation_id
    )


def _run_started_claim(  # noqa: PLR0913, PLR0917
    api: BackendApi,
    claim_id: str,
    effective_thread_id: str,
    llm: BaseChatModel | None,
    retry_delay: float,
    run_id: str | None,
    evaluation_id: str | None,
) -> str:
    started = datetime.now(UTC)
    trace = start_trace(claim_id, effective_thread_id, run_id, evaluation_id)
    trace.event(
        "claim_started",
        {
            "claim_id": claim_id,
            "thread_id": effective_thread_id,
            "run_id": run_id,
            "evaluation_id": evaluation_id,
        },
    )
    try:
        if agent_runtime() == OLLAMA_RUNTIME:
            result = run_with_ollama(api, claim_id, retry_delay)
        else:
            result = run_with_langchain(
                api,
                claim_id,
                effective_thread_id,
                llm or model(),
                retry_delay,
                run_id,
                evaluation_id,
            )
        if not result.strip() and api.get_claim(claim_id)["decision"] is None:
            raise RuntimeError("The model returned an empty reply.")
        refer_undecided(api, claim_id)
        trace.event("claim_completed", {"reply": result})
    except Exception as error:
        trace.event("claim_failed", {"error": str(error)})
        logger.exception("The agent failed while processing claim %s", claim_id)
        description = (
            f"The agent could not finish claim {claim_id} automatically. "
            "A handler should review and retry."
        )
        api.mark_claim_error(claim_id, description)
        raise
    finally:
        completed = datetime.now(UTC)
        api.record_timing(
            {
                "timing_id": str(uuid.uuid4()),
                "claim_id": claim_id,
                "run_id": run_id,
                "evaluation_id": evaluation_id,
                "attempt": int(api.get_claim(claim_id).get("attempt_count", 1)),
                "status": api.get_claim(claim_id)["status"],
                "duration_seconds": (completed - started).total_seconds(),
                "started_at": started.isoformat(),
                "completed_at": completed.isoformat(),
            }
        )
        trace.close()
    return result


def run_with_langchain(  # noqa: PLR0913, PLR0917
    api: BackendApi,
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel,
    retry_delay: float,
    run_id: str | None = None,
    evaluation_id: str | None = None,  # noqa: PLR0913
) -> str:
    """Run the LangChain agent over a claim."""
    agent = create_agent(
        llm,
        tools=build_tools(api, claim_id),
        system_prompt=api.get_instructions(),
        middleware=build_middleware(
            api, claim_id, api.get_approval_limit(), retry_delay
        ),
        checkpointer=InMemorySaver(),
    )
    result = agent.invoke(
        {"messages": [{"role": "user", "content": f"Decide claim {claim_id}."}]},
        config={"configurable": {"thread_id": thread_id}},
    )
    for index, message in enumerate(result["messages"]):
        usage = getattr(message, "usage_metadata", None) or {}
        if not usage:
            continue
        api.record_model_usage(
            {
                "usage_id": f"{thread_id}:{index}",
                "claim_id": claim_id,
                "run_id": run_id,
                "evaluation_id": evaluation_id,
                "model": getattr(llm, "model_name", DEFAULT_MODEL),
                "reasoning_effort": os.getenv("MODEL_NAME") and "none" or "low",
                "input_tokens": int(usage.get("input_tokens", 0)),
                "output_tokens": int(usage.get("output_tokens", 0)),
                "cost": float(usage.get("cost", 0) or 0),
                "started_at": datetime.now(UTC).isoformat(),
                "completed_at": datetime.now(UTC).isoformat(),
                "attempt": 1,
            }
        )
    return result["messages"][-1].text


def ollama_tools(tools: dict[str, BaseTool]) -> list[dict[str, Any]]:
    """Return the agent tools in Ollama's function-calling format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.get_input_jsonschema(),
            },
        }
        for tool in tools.values()
    ]


def run_ollama_tool(
    api: BackendApi,
    claim_id: str,
    tool: BaseTool,
    arguments: dict[str, Any],
    retry_delay: float,
) -> str:
    """Run one Ollama-requested tool while applying the agent safeguards."""
    name = tool.name
    api.record_event(claim_id, "tool_call", clip(f"{name}({arguments})"))
    if name == "pay_claim" and arguments.get("amount", 0) > api.get_approval_limit():
        result = (
            f"Blocked: payouts over {api.get_approval_limit():.2f} need a handler's "
            "sign-off. Do not pay. Say that the claim waits for sign-off."
        )
    else:
        result = ""
        for attempt in range(TOOL_RETRIES + 1):
            try:
                result = tool.invoke(arguments)
                break
            except BackendError as error:
                result = f"Refused by the backend: {error}"
                break
            except httpx.TransportError:
                if attempt == TOOL_RETRIES:
                    raise
                time.sleep(retry_delay)
    text = result if isinstance(result, str) else str(result)
    api.record_event(claim_id, "tool_result", clip(f"{name}: {text}"))
    return text


def run_with_ollama(api: BackendApi, claim_id: str, retry_delay: float) -> str:
    """Run the Ollama chat agent over a claim."""
    tools = {tool.name: tool for tool in build_tools(api, claim_id)}
    messages: list[Any] = [
        {"role": "system", "content": api.get_instructions()},
        {"role": "user", "content": f"Decide claim {claim_id}."},
    ]
    for _ in range(MODEL_CALL_LIMIT):
        response = ollama.chat(
            model=ollama_model(),
            messages=messages,
            tools=ollama_tools(tools),
        )
        message = response.message
        messages.append(message)
        if message.content:
            api.record_event(claim_id, "agent_message", clip(message.content))
        if not message.tool_calls:
            return message.content or ""
        for tool_call in message.tool_calls:
            function = tool_call.function
            result = run_ollama_tool(
                api,
                claim_id,
                tools[function.name],
                dict(function.arguments),
                retry_delay,
            )
            messages.append(
                {"role": "tool", "tool_name": function.name, "content": result}
            )
    return "The agent stopped after reaching its model call limit."

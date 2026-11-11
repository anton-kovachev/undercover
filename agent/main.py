"""The UnderCover Agent."""

import os
import time
from typing import Any

import httpx
import ollama
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from agent.api import BackendApi, BackendError, backend_client
from agent.middleware import MODEL_CALL_LIMIT, TOOL_RETRIES, build_middleware, clip
from agent.tools import build_tools

load_dotenv(override=True)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-6-luna"
DEFAULT_AGENT_RUNTIME = "langchain"
OLLAMA_RUNTIME = "ollama"
DEFAULT_OLLAMA_MODEL = "gemma3:1b"
NO_DECISION_REASON = "The agent could not reach a decision."
NO_DECISION_SECTION = "None"


def model() -> ChatOpenAI:
    """Return the model named in MODEL_NAME, or GPT-6 Luna by default."""
    name = os.getenv("MODEL_NAME")
    return ChatOpenAI(
        model=name or DEFAULT_MODEL,
        base_url=OPENROUTER_BASE_URL,
        api_key=SecretStr(os.environ["OPENROUTER_API_KEY"]),
        reasoning_effort=None if name else "low",
    )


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
            claim_id, "refer", 0, NO_DECISION_REASON, NO_DECISION_SECTION
        )


def run(
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel | None = None,
    client: httpx.Client | None = None,
    retry_delay: float = 1.0,
) -> str:
    """Run the agent on one claim and return its final reply."""
    http = client or backend_client()
    try:
        return run_with_api(BackendApi(http), claim_id, thread_id, llm, retry_delay)
    finally:
        if client is None:
            http.close()


def run_with_api(
    api: BackendApi,
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel | None,
    retry_delay: float,
) -> str:
    """Start the claim, run the agent over it and make sure it ends with a decision."""
    api.start_claim(claim_id)
    try:
        if agent_runtime() == OLLAMA_RUNTIME:
            result = run_with_ollama(api, claim_id, retry_delay)
        else:
            result = run_with_langchain(
                api, claim_id, thread_id, llm or model(), retry_delay
            )
        refer_undecided(api, claim_id)
    except Exception as error:
        api.record_event(claim_id, "error", f"The agent failed: {error}")
        raise
    return result


def run_with_langchain(
    api: BackendApi,
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel,
    retry_delay: float,
) -> str:
    """Run the LangChain agent over a claim."""
    agent = create_agent(
        llm,
        tools=build_tools(api),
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
    tools = {tool.name: tool for tool in build_tools(api)}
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

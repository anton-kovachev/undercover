"""The UnderCover Agent."""

import os
from typing import Any

import httpx
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from agent.api import BackendApi, backend_client
from agent.middleware import build_middleware
from agent.tools import build_tools

load_dotenv(override=True)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-6-luna"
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
        return run_with_api(
            BackendApi(http), claim_id, thread_id, llm or model(), retry_delay
        )
    finally:
        if client is None:
            http.close()


def run_with_api(
    api: BackendApi,
    claim_id: str,
    thread_id: str,
    llm: BaseChatModel,
    retry_delay: float,
) -> str:
    """Start the claim, run the agent over it and make sure it ends with a decision."""
    api.start_claim(claim_id)
    agent = create_agent(
        llm,
        tools=build_tools(api),
        system_prompt=api.get_instructions(),
        middleware=build_middleware(
            api, claim_id, api.get_approval_limit(), retry_delay
        ),
        checkpointer=InMemorySaver(),
    )
    try:
        result = agent.invoke(
            {"messages": [{"role": "user", "content": f"Decide claim {claim_id}."}]},
            config={"configurable": {"thread_id": thread_id}},
        )
        refer_undecided(api, claim_id)
    except Exception as error:
        api.record_event(claim_id, "error", f"The agent failed: {error}")
        raise
    return result["messages"][-1].text

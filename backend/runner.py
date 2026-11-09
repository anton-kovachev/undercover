"""The default way the backend runs the agent."""

from collections.abc import Callable

from agent.main import run

AgentRunner = Callable[[str, str], None]


def run_real_agent(claim_id: str, thread_id: str) -> None:
    """Run the UnderCover Agent with the configured model."""
    run(claim_id, thread_id)

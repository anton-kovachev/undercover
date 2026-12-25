"""The default way the backend runs the agent."""

import os
from collections.abc import Callable

import httpx

from backend.invocation import invoke_agent

AgentRunner = Callable[[str, str], None]
ResumeRunner = Callable[[str, str, str, str, str], None]
DispatchRunner = Callable[[int], dict[str, object]]
ResumeDispatchRunner = Callable[[str, int], dict[str, object]]


def run_real_agent(claim_id: str, thread_id: str, claim_lease_token: str) -> None:
    """Run the UnderCover Agent with the configured model."""
    invoke_agent(
        {
            "operation": "run",
            "claim_id": claim_id,
            "thread_id": thread_id,
            "claim_lease_token": claim_lease_token,
        }
    )


def run_with_claim_capability(
    runner: AgentRunner, claim_id: str, thread_id: str, token: str
) -> None:
    """Pass the capability to Runtime or a separately injected local runner."""
    if runner is run_real_agent:
        run_real_agent(claim_id, thread_id, token)
        return
    from agent.claim_context import ClaimContext, current_claim  # noqa: PLC0415

    marker = current_claim.set(ClaimContext(claim_id, token))
    try:
        runner(claim_id, thread_id)
    finally:
        current_claim.reset(marker)


def resume_durable_agent(
    claim_id: str,
    thread_id: str,
    status: str,
    handler_id: str,
    note: str,
) -> None:
    """Ask the AgentCore app to resume a saved claim thread."""
    invoke_agent({"operation": "resume_claim", "claim_id": claim_id})


def start_dispatch(concurrency: int) -> dict[str, object]:
    """Ask the agent service to start a bounded dispatch."""
    with httpx.Client(
        base_url=os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002"),
        timeout=30,
    ) as client:
        response = client.post("/dispatch", json={"concurrency": concurrency})
        response.raise_for_status()
        return response.json()


def resume_dispatch(run_id: str, concurrency: int) -> dict[str, object]:
    """Ask the agent service to resume one persisted queue run."""
    with httpx.Client(
        base_url=os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002"),
        timeout=30,
    ) as client:
        response = client.post(
            f"/dispatch/{run_id}/resume", json={"concurrency": concurrency}
        )
        response.raise_for_status()
        return response.json()


def _agent_client() -> httpx.Client:
    return httpx.Client(
        base_url=os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002"), timeout=30
    )


def start_improvement(round_id: str) -> None:
    """Ask the agent service to start the improver on a round."""
    with _agent_client() as client:
        client.post(
            "/improvement/start", json={"round_id": round_id}
        ).raise_for_status()


def relay_improvement_decision(
    proposal_id: str, handler_id: str, approved: bool, reason: str
) -> None:
    """Send a handler's decision to the agent service, which records and resumes."""
    with _agent_client() as client:
        client.post(
            f"/improvement/proposals/{proposal_id}/decision",
            json={"handler_id": handler_id, "approved": approved, "reason": reason},
        ).raise_for_status()


def start_evaluation(set_label: str, concurrency: int, tiny: bool) -> dict[str, str]:
    """Ask the agent service to start an isolated evaluation."""
    with httpx.Client(
        base_url=os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002"),
        timeout=30,
    ) as client:
        response = client.post(
            "/evaluation",
            json={"set_label": set_label, "concurrency": concurrency, "tiny": tiny},
        )
        response.raise_for_status()
        return response.json()

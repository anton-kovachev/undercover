"""Jev-based grading for claim-agent explanations."""

import os
from dataclasses import dataclass
from typing import Any, cast

from openrouter import OpenRouter

GRADE_LETTERS = ("F", "C", "B", "A")
JEV_MODEL = "typesafe/jev-1.13"


@dataclass(frozen=True)
class JudgeResult:
    """The structured result returned by the explanation judge."""

    score: float
    letter: str
    same_grounds: float
    same_section: float
    cost: float


QUESTIONS: dict[str, dict[str, Any]] = {
    "grade": {
        "type": "score",
        "instructions": (
            "Grade how well the agent's decision, payout and explanation match "
            "the handler's decision and reason."
        ),
        "criteria": [
            "F: The outcome, grounds or payout are wrong.",
            "C: The outcome is mostly right but important grounds or payout are "
            "missing.",
            "B: The outcome, grounds and payout are correct with a minor omission.",
            "A: The outcome, grounds, relevant section and payout are clearly correct.",
        ],
    },
    "same_grounds": {
        "type": "noul",
        "instructions": "The agent gives the same main grounds as the handler.",
    },
    "same_section": {
        "type": "noul",
        "instructions": "The agent cites the same policy section as the handler.",
    },
}


def judge_explanation(  # noqa: PLR0913, PLR0917
    handler_decision: str,
    handler_payout: float,
    handler_reason: str,
    handler_reference: str,
    agent_decision: str | None,
    agent_payout: float | None,
    agent_reason: str | None,
    agent_section: str | None,
    policy_wording: str = "",
) -> JudgeResult | None:
    """Grade one explanation, or return no grade without a judge key."""
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key or not agent_decision or not agent_reason:
        return None
    client = OpenRouter(
        api_key=api_key,
        timeout_ms=10_000,
    )
    response = client.alpha.decisions.create(
        model=JEV_MODEL,
        state={
            "handler": {
                "decision": handler_decision,
                "payout": handler_payout,
                "reason": handler_reason,
                "reference": handler_reference,
            },
            "agent": {
                "decision": agent_decision,
                "payout": agent_payout,
                "reason": agent_reason,
                "section": agent_section,
            },
            "policy_wording": policy_wording,
        },
        questions=cast(Any, QUESTIONS),
        server_url=os.getenv("OPENROUTER_SERVER_URL", "https://openrouter.ai"),
        retries=None,
        timeout_ms=10_000,
    )
    answers: Any = response.answers
    probabilities = answers["grade"].probabilities
    likely = max(probabilities, key=probabilities.get)
    return JudgeResult(
        score=float(answers["grade"].score or 0),
        letter=GRADE_LETTERS[int(likely)],
        same_grounds=float(answers["same_grounds"].noul or 0),
        same_section=float(answers["same_section"].noul or 0),
        cost=float(response.usage.cost or 0),
    )

from collections.abc import Callable
from typing import Any

import pytest

from agent.api import BackendApi
from agent.context import McpBridge
from context.server import Library


@pytest.fixture(autouse=True)
def calculated_before_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    """Record the payout calculation an approval needs, as a real agent would."""
    original: Callable[..., Any] = BackendApi.record_decision

    def record_decision(
        self: BackendApi,
        claim_id: str,
        decision: str,
        payout: float,
        *rest: Any,  # noqa: ANN401
    ) -> Any:  # noqa: ANN401
        claim = self.get_claim(claim_id)
        if decision == "approve" and 0 < payout <= claim["amount_claimed"]:
            deductible = self.get_policy(claim["policy_id"])["plan"]["deductible"]
            line = {
                "description": "Expense",
                "amount": round(payout + deductible, 2),
                "kind": "expense",
            }
            self.calculate_payout(
                claim_id, claim["policy_id"], "emergency_medical", [line], 0
            )
        return original(self, claim_id, decision, payout, *rest)

    monkeypatch.setattr(BackendApi, "record_decision", record_decision)


@pytest.fixture(autouse=True)
def in_process_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer context lookups from the library itself, with no server running."""
    library = Library()

    def call(_: McpBridge, name: str, arguments: dict[str, Any]) -> str:
        return str(getattr(library, name)(**arguments))

    monkeypatch.setattr(McpBridge, "call", call)

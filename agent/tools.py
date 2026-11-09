"""The tools the UnderCover Agent uses to work on a claim."""

import ast
import operator
from collections.abc import Callable
from typing import Any, Literal

from langchain_core.tools import BaseTool, tool

from agent.api import BackendApi

BINARY_OPERATORS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def evaluate(node: ast.expr) -> float:
    """Evaluate plain arithmetic and nothing else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY_OPERATORS:
        return BINARY_OPERATORS[type(node.op)](
            evaluate(node.left), evaluate(node.right)
        )
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -evaluate(node.operand)
    raise ValueError("only numbers with + - * / and brackets are allowed")


def build_read_tools(api: BackendApi) -> list[BaseTool]:
    """Tools that read claims, policies and the wording."""

    @tool
    def get_claim(claim_id: str) -> dict[str, Any]:
        """Get a claim in full: the story, items, documents and amount claimed."""
        return api.get_claim(claim_id)

    @tool
    def get_policy(policy_id: str) -> dict[str, Any]:
        """Get a policy with its plan, dates and limits."""
        return api.get_policy(policy_id)

    @tool
    def get_claim_history(customer_id: str) -> list[dict[str, Any]]:
        """Get a customer's earlier claims."""
        return api.get_claim_history(customer_id)

    @tool
    def get_policy_wording() -> str:
        """Get the policy wording: the cover, limits and exclusions."""
        return api.get_policy_wording()

    @tool
    def calculate(expression: str) -> str:
        """Calculate an arithmetic expression such as 1200 - 250."""
        try:
            return str(evaluate(ast.parse(expression, mode="eval").body))
        except (ValueError, SyntaxError, ZeroDivisionError) as error:
            return f"Cannot calculate: {error}"

    return [get_claim, get_policy, get_claim_history, get_policy_wording, calculate]


def build_action_tools(api: BackendApi) -> list[BaseTool]:
    """Tools that change a claim."""

    @tool
    def submit_decision(
        claim_id: str,
        decision: Literal["approve", "decline", "refer"],
        payout: float,
        reason: str,
        policy_section: str,
    ) -> str:
        """Record the decision with the payout, a reason and the policy section."""
        claim = api.record_decision(claim_id, decision, payout, reason, policy_section)
        return f"Decision recorded. The claim is now {claim['status']}."

    @tool
    def pay_claim(claim_id: str, amount: float) -> str:
        """Pay an approved claim. Payouts over the limit need a handler's sign-off."""
        api.pay_claim(claim_id, amount)
        return f"Paid {amount:.2f}."

    return [submit_decision, pay_claim]


def build_tools(api: BackendApi) -> list[BaseTool]:
    """Build all of the agent's tools over a backend API."""
    return [*build_read_tools(api), *build_action_tools(api)]

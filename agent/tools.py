"""The tools the UnderCover Agent uses to work on a claim."""

import ast
import contextlib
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
PAYOUT_KINDS = {
    "item",
    "electronics",
    "cash",
    "expense",
    "hotel",
    "meals_without_receipts",
}
CATEGORY_TO_PAYOUT_KIND = {
    "accommodation": "hotel",
    "electronics": "electronics",
    "clothing": "item",
    "luggage": "item",
    "personal_item": "item",
    "toiletries": "item",
    "meals": "expense",
    "transport": "expense",
    "medical": "expense",
    "trip_cost": "expense",
    "document_fees": "expense",
    "rebooking": "expense",
    "other": "expense",
}
DESCRIPTION_TO_CATEGORY = {
    "hotel": "accommodation",
    "accommodation": "accommodation",
    "lodging": "accommodation",
    "electronic": "electronics",
    "electronics": "electronics",
    "meal": "meals",
    "meals": "meals",
    "food": "meals",
    "restaurant": "meals",
    "taxi": "transport",
    "transport": "transport",
    "train": "transport",
    "bus": "transport",
    "medical": "medical",
    "doctor": "medical",
    "hospital": "medical",
    "luggage": "luggage",
    "suitcase": "luggage",
    "clothing": "clothing",
    "shirt": "clothing",
    "shoes": "clothing",
    "toiletry": "toiletries",
}
PAYOUT_BENEFITS = {
    "trip_cancellation",
    "trip_interruption",
    "trip_delay",
    "baggage_delay",
    "baggage",
    "passport",
    "emergency_medical",
}
BENEFIT_ALIASES = {
    "flight_cancellation": "trip_cancellation",
    "flight_cancelled": "trip_cancellation",
    "trip_cancel": "trip_cancellation",
    "flight_interruption": "trip_interruption",
    "flight_delay": "trip_delay",
    "travel_delay": "trip_delay",
    "baggage_loss": "baggage",
    "lost_baggage": "baggage",
    "medical": "emergency_medical",
    "medical_expenses": "emergency_medical",
    "passport_loss": "passport",
}


def _benefit_token(value: str) -> str:
    return value.casefold().strip().replace("-", "_").replace(" ", "_")


def payout_benefit(benefit: str, claim_type: str) -> str:
    """Return the backend benefit name for a model or claim-type label."""
    for candidate in (benefit, claim_type):
        token = _benefit_token(candidate)
        if token in PAYOUT_BENEFITS:
            return token
        if token in BENEFIT_ALIASES:
            return BENEFIT_ALIASES[token]
    raise ValueError(f"Unsupported payout benefit: {benefit}")


def _category_from_claim_item(
    line: dict[str, Any], claim_items: list[dict[str, Any]]
) -> str | None:
    description = line.get("description")
    if isinstance(description, str):
        needle = description.casefold()
        matches = [
            item
            for item in claim_items
            if isinstance(item.get("description"), str)
            and (
                needle in item["description"].casefold()
                or item["description"].casefold() in needle
            )
        ]
        if len(matches) == 1 and isinstance(matches[0].get("category"), str):
            return matches[0]["category"]

    amount = line.get("amount")
    if isinstance(amount, int | float):
        matches = [item for item in claim_items if item.get("amount") == amount]
        if len(matches) == 1 and isinstance(matches[0].get("category"), str):
            return matches[0]["category"]
    return None


def _category_from_description(description: Any) -> str | None:
    if not isinstance(description, str):
        return None
    words = description.casefold().split()
    return next(
        (
            category
            for word, category in DESCRIPTION_TO_CATEGORY.items()
            if word in words or word in description.casefold()
        ),
        None,
    )


def _description_from_claim_item(
    line: dict[str, Any], claim_items: list[dict[str, Any]]
) -> str | None:
    amount = line.get("amount")
    category = line.get("category")
    matches = [
        item
        for item in claim_items
        if item.get("amount") == amount
        and (not category or item.get("category") == category)
    ]
    if len(matches) == 1 and isinstance(matches[0].get("description"), str):
        return matches[0]["description"]
    return None


def _line_description(
    line: dict[str, Any], claim_items: list[dict[str, Any]], index: int
) -> str:
    description = line.get("description")
    if isinstance(description, str) and description.strip():
        return description
    for key in ("name", "title", "label", "item", "detail"):
        value = line.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return _description_from_claim_item(line, claim_items) or f"Claim line {index + 1}"


def payout_lines(
    lines: list[dict[str, Any]],
    claim_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Normalize claim-item categories to the payout API's line kinds."""
    claim_items = claim_items or []
    normalized: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        item = dict(line)
        item["description"] = _line_description(item, claim_items, index)
        kind = item.get("kind")
        if kind not in PAYOUT_KINDS:
            category = item.get("category") or _category_from_claim_item(
                item, claim_items
            )
            category = category or _category_from_description(item.get("description"))
            item["kind"] = CATEGORY_TO_PAYOUT_KIND.get(category or "other", "expense")
        normalized.append(item)
    return normalized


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


def _record_source_read(
    api: BackendApi,
    claim_id: str | None,
    source: str,
    section_id: str,
    section: dict[str, Any],
) -> None:
    """Record that an agent read a named section, ignoring recording failures."""
    if claim_id is None:
        return
    title = str(section.get("title", section_id))
    with contextlib.suppress(Exception):
        api.record_claim_source(claim_id, source, section_id, title)


def build_read_tools(api: BackendApi, claim_id: str | None = None) -> list[BaseTool]:
    """Tools that read claims, policies and the wording."""

    @tool
    def get_claim(claim_id: str) -> dict[str, Any]:
        """Get a claim in full: the story, items, documents and amount claimed."""
        return api.get_claim(claim_id)

    @tool
    def get_policy(claim_id: str) -> dict[str, Any]:
        """Get the policy for a claim, including its plan and limits."""
        claim = api.get_claim(claim_id)
        return api.get_policy(str(claim["policy_id"]))

    @tool
    def get_claim_history(claim_id: str) -> list[dict[str, Any]]:
        """Get earlier claims for the customer who filed this claim."""
        claim = api.get_claim(claim_id)
        return api.get_claim_history(str(claim["customer_id"]))

    @tool
    def search_knowledge(query: str) -> list[dict[str, Any]]:
        """Find relevant policy wording or claims-manual sections."""
        return api.search_knowledge(query)

    @tool
    def get_knowledge_section(source: str, section_id: str) -> dict[str, Any]:
        """Read one named policy wording or claims-manual section."""
        section = api.get_knowledge_section(source, section_id)
        _record_source_read(api, claim_id, source, section_id, section)
        return section

    @tool
    def calculate(expression: str) -> str:
        """Calculate an arithmetic expression such as 1200 - 250."""
        try:
            return str(evaluate(ast.parse(expression, mode="eval").body))
        except (ValueError, SyntaxError, ZeroDivisionError) as error:
            return f"Cannot calculate: {error}"

    @tool
    def calculate_payout(
        claim_id: str,
        benefit: str,
        lines: list[dict[str, Any]],
        paid_by_others: float = 0,
    ) -> dict[str, Any]:
        """Calculate a payout using claim items and UnderCover's payout rules."""
        claim = api.get_claim(claim_id)
        return api.calculate_payout(
            str(claim["policy_id"]),
            payout_benefit(benefit, str(claim["claim_type"])),
            payout_lines(lines, claim.get("items", [])),
            paid_by_others,
        )

    return [
        get_claim,
        get_policy,
        get_claim_history,
        search_knowledge,
        get_knowledge_section,
        calculate,
        calculate_payout,
    ]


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


def build_durable_tools(api: BackendApi, claim_id: str | None = None) -> list[BaseTool]:
    """Build claim tools without exposing direct payment to the model."""

    @tool
    def submit_decision(
        claim_id: str,
        decision: Literal["approve", "decline", "refer"],
        payout: float,
        reason: str,
        policy_section: str,
    ) -> str:
        """Record the decision with the payout, reason and policy section."""
        claim = api.record_decision(claim_id, decision, payout, reason, policy_section)
        return f"Decision recorded. The claim is now {claim['status']}."

    return [*build_read_tools(api, claim_id), submit_decision]


def build_tools(api: BackendApi, claim_id: str | None = None) -> list[BaseTool]:
    """Build all of the agent's tools over a backend API."""
    return [*build_read_tools(api, claim_id), *build_action_tools(api)]

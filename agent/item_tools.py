"""Claim-scoped retrieval of earlier claimed items."""

import json
from typing import Any

from langchain_core.tools import BaseTool, tool

from agent.api import BackendApi
from agent.item_memory import ItemMatch, ItemMemory, ItemSearchOptions

MAX_QUERIES = 20
MAX_MATCHES = 20


def build_item_tools(
    api: BackendApi, claim_id: str | None, memory: ItemMemory
) -> list[BaseTool]:
    """Bind item searches to the current claim and its customer."""

    def search(
        query: str, category: str, minimum: float | None, maximum: float | None
    ) -> str:
        if claim_id is None:
            return "Claimed-item memory search refused: no claim is bound."
        try:
            claim = api.get_claim(claim_id)
            result = memory.search(
                str(claim["customer_id"]),
                query,
                claim_id,
                ItemSearchOptions(category=category, minimum=minimum, maximum=maximum),
            )
        except Exception as error:  # noqa: BLE001
            return f"Claimed-item memory search refused: {error}"
        return result.model_dump_json()

    @tool
    def search_claimed_items(query: str) -> str:
        """Search approximately for this customer's earlier claimed items."""
        return search(query, "", None, None)

    @tool
    def search_claimed_items_by_category(
        query: str, category: str, minimum: float, maximum: float
    ) -> str:
        """Search earlier items in a category and inclusive claimed-amount range."""
        if not category.strip():
            return "Claimed-item memory search refused: category is required."
        return search(query, category, minimum, maximum)

    return [search_claimed_items, search_claimed_items_by_category]


def earlier_item_context(
    claim: dict[str, Any], memory: ItemMemory
) -> tuple[str, int, bool]:
    """Find bounded earlier items for the already-screened current claim."""
    items = claim["items"]
    if not isinstance(items, list):
        raise ValueError("The claim items are invalid.")
    matches: dict[tuple[str, int], ItemMatch] = {}
    truncated = len(items) > MAX_QUERIES
    for item in items[:MAX_QUERIES]:
        description, category = item["description"], item["category"]
        result = memory.search(
            str(claim["customer_id"]),
            f"{description} {category}",
            str(claim["claim_id"]),
        )
        truncated = truncated or result.truncated
        for match in result.matches:
            matches[(match.claim_id, match.position)] = match
            if len(matches) >= MAX_MATCHES:
                truncated = True
                break
        if len(matches) >= MAX_MATCHES:
            break
    data = {
        "matches": [match.model_dump(mode="json") for match in matches.values()],
        "approximate": True,
        "truncated": truncated,
    }
    return json.dumps(data, ensure_ascii=True), len(matches), truncated

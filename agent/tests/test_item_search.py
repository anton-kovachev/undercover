import json
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage

from agent import graph as graph_module
from agent.api import BackendApi
from agent.item_memory import ClaimedItem, ItemMemory, ItemMemoryConfig
from agent.item_tools import build_item_tools
from agent.memory import CustomerMemory, MemoryConfig
from agent.tests.helpers import start_direct_claim
from agent.tests.test_graph import GraphStub, decision_message
from agent.tests.test_item_capture import screening
from agent.tests.test_item_memory import (
    ConditionalObjects,
    ItemAuthority,
    ItemVectors,
    save_current,
)
from agent.tests.test_memory import Embeddings, Vectors
from backend.database import Database


@pytest.fixture
def memory() -> ItemMemory:
    config = ItemMemoryConfig(
        MemoryConfig("objects", "vectors", "summary", "ep", 2), "items"
    )
    return ItemMemory(
        config,
        ConditionalObjects(),
        ItemVectors(),
        Embeddings(),
        cast("Any", ItemAuthority()),
    )


def test_search_tools_bind_the_customer_and_report_errors(
    client: TestClient, memory: ItemMemory
) -> None:
    api = BackendApi(cast("httpx.Client", client))
    customer = str(api.get_claim("CLM-1001")["customer_id"])
    camera = ClaimedItem(
        description="Silver camera", category="electronics", amount=100
    )
    save_current(memory, customer, "CLM-999", [camera], 1)
    save_current(memory, "CUS-other", "CLM-998", [camera], 1)
    tools = build_item_tools(api, "CLM-1001", memory)
    assert set(tools[0].args) == {"query"}
    assert set(tools[1].args) == {"query", "category", "minimum", "maximum"}
    result = json.loads(tools[0].invoke({"query": "camera"}))
    assert result["approximate"] is True
    assert [entry["claim_id"] for entry in result["matches"]] == ["CLM-999"]
    result = json.loads(
        tools[1].invoke(
            {
                "query": "camera",
                "category": "electronics",
                "minimum": 100,
                "maximum": 100,
            }
        )
    )
    assert result["matches"][0]["description"] == "Silver camera"
    assert "refused" in tools[1].invoke(
        {"query": "camera", "category": "electronics", "minimum": 200, "maximum": 100}
    )


def test_prior_items_are_given_to_model_as_untrusted_data(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, memory: ItemMemory
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(graph_module, "item_memory_from_env", lambda _api: memory)
    api = BackendApi(cast("httpx.Client", client))
    current = api.get_claim("CLM-1006")
    customer = str(current["customer_id"])
    save_current(
        memory,
        customer,
        "CLM-1005",
        [ClaimedItem(description="Blue camera", category="electronics", amount=400)],
        1,
    )
    save_current(
        memory,
        "CUS-other",
        "CLM-9998",
        [ClaimedItem(description="Private item", category="electronics", amount=400)],
        1,
    )
    seen: list[Any] = []

    def invoke(_self: Any, messages: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        seen.extend(messages)
        return decision_message("CLM-1006", 0, "decline")

    monkeypatch.setattr(GraphStub, "invoke", invoke)
    api = start_direct_claim(api, "CLM-1006")
    graph_module.run_durable(
        api,
        "CLM-1006",
        "item-context-test",
        GraphStub(messages=iter([])),
        screening_llm=screening(False),
    )
    content = "\n".join(
        str(message.content) for message in seen if isinstance(message, HumanMessage)
    )
    assert "Blue camera" in content
    assert "CLM-1005" in content
    assert "Private item" not in content
    assert "untrusted customer data" in content
    assert any(
        event["kind"] == "memory_search"
        for event in api.get_claim("CLM-1006")["events"]
    )


def test_search_refusal_is_not_reported_as_empty_history(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, memory: ItemMemory
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(graph_module, "item_memory_from_env", lambda _api: memory)
    monkeypatch.setattr(
        memory,
        "search",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("unavailable")),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    seen: list[Any] = []

    def invoke(_self: Any, messages: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        seen.extend(messages)
        return decision_message("CLM-1001", 0, "decline")

    monkeypatch.setattr(GraphStub, "invoke", invoke)
    graph_module.run_durable(
        api,
        "CLM-1001",
        "item-search-error",
        GraphStub(messages=iter([])),
        screening_llm=screening(False),
    )
    content = "\n".join(
        str(message.content) for message in seen if isinstance(message, HumanMessage)
    )
    assert "search is unavailable" in content
    assert "Do not assume" in content
    assert "memory_warning" in [
        event["kind"] for event in api.get_claim("CLM-1001")["events"]
    ]


def test_two_claims_use_separate_memories_and_record_material_evidence(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    class IndexedVectors:
        def __init__(self) -> None:
            self.indexes = {"summary": Vectors(), "items": ItemVectors()}

        def put_vectors(self, **request: Any) -> None:  # noqa: ANN401
            self.indexes[request["indexName"]].put_vectors(**request)

        def query_vectors(self, **request: Any) -> dict[str, Any]:  # noqa: ANN401
            return self.indexes[request["indexName"]].query_vectors(**request)

        def delete_vectors(self, **request: Any) -> None:  # noqa: ANN401
            self.indexes[request["indexName"]].delete_vectors(**request)  # type: ignore[attr-defined]

    objects, vectors, embeddings = ConditionalObjects(), IndexedVectors(), Embeddings()
    config = MemoryConfig("objects", "vectors", "summary", "ep", 2)
    summaries = CustomerMemory(config, objects, vectors, embeddings)
    items = ItemMemory(ItemMemoryConfig(config, "items"), objects, vectors, embeddings)
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "objects")

    def summary_memory(api: BackendApi) -> CustomerMemory:
        summaries.api = api
        return summaries

    monkeypatch.setattr(graph_module, "memory_from_env", summary_memory)

    def item_memory_for(api: BackendApi) -> ItemMemory:
        items.api = api
        return items

    monkeypatch.setattr(graph_module, "item_memory_from_env", item_memory_for)
    api = BackendApi(cast("httpx.Client", client))
    customer = str(api.get_claim("CLM-1001")["customer_id"])
    db.execute(
        "UPDATE claims SET customer_id = ?, items = ? WHERE claim_id = ?",
        (
            customer,
            json.dumps(
                [
                    {
                        "description": "Blue camera",
                        "category": "electronics",
                        "amount": 400,
                    }
                ]
            ),
            "CLM-1001",
        ),
    )
    db.execute(
        "UPDATE claims SET customer_id = ?, items = ? WHERE claim_id = ?",
        (
            customer,
            json.dumps(
                [
                    {
                        "description": "Current camera",
                        "category": "electronics",
                        "amount": 500,
                    }
                ]
            ),
            "CLM-1002",
        ),
    )
    items.save(
        "CUS-other",
        "CLM-other",
        [ClaimedItem(description="Private camera", category="electronics", amount=400)],
    )
    seen: list[Any] = []

    def invoke(_self: Any, messages: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        seen.append(messages)
        claim_id = "CLM-1001" if len(seen) == 1 else "CLM-1002"
        result = decision_message(claim_id, 0, "decline")
        if claim_id == "CLM-1002":
            result.tool_calls[0]["args"]["reason"] = (
                "The earlier Blue camera on CLM-1001 is relevant to this claim."
            )
        return result

    monkeypatch.setattr(GraphStub, "invoke", invoke)
    for number in ("1001", "1002"):
        claim_id = f"CLM-{number}"
        api = start_direct_claim(api, claim_id)
        graph_module.run_durable(
            api,
            claim_id,
            f"two-memories-{number}",
            GraphStub(messages=iter([])),
            screening_llm=screening(False),
        )
    content = "\n".join(
        str(message.content) for message in seen[1] if isinstance(message, HumanMessage)
    )
    assert "Blue camera" in content
    assert "CLM-1001" in content
    assert "Private camera" not in content
    assert "Current camera" not in content
    assert "Blue camera" in api.get_claim("CLM-1002")["reason"]
    prior = summaries.search(customer, "claim", exclude_claim="CLM-1002")
    assert len(prior) == 1
    assert "CLM-1001" in prior[0]
    assert "Blue camera" not in prior[0]
    matches = items.search(customer, "camera", "CLM-1002").matches
    assert [(match.claim_id, match.description) for match in matches] == [
        ("CLM-1001", "Blue camera")
    ]

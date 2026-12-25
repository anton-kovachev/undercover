from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel

from agent import graph as graph_module
from agent.api import BackendApi
from agent.item_memory import ItemMemory, ItemMemoryConfig
from agent.item_tasks import save_pending_items
from agent.memory import MemoryConfig
from agent.tests.helpers import start_direct_claim
from agent.tests.test_graph import GraphStub, decision_message
from agent.tests.test_item_memory import ConditionalObjects, ItemVectors
from agent.tests.test_memory import Embeddings
from agent.tests.test_screening import ScreeningModelStub, ScreeningStub, raw_answer
from backend.database import Database


@pytest.fixture
def capture_stores() -> tuple[ItemMemory, ConditionalObjects, ItemVectors]:
    objects, vectors = ConditionalObjects(), ItemVectors()
    config = ItemMemoryConfig(
        MemoryConfig("objects", "vectors", "summary", "ep", 2), "items"
    )
    return ItemMemory(config, objects, vectors, Embeddings()), objects, vectors


def screening(found: bool) -> BaseChatModel:
    checker = ScreeningStub([raw_answer(found, "Test screening result.")])
    return cast("BaseChatModel", ScreeningModelStub(checker))


def bound_item_memory(memory: ItemMemory, api: BackendApi) -> ItemMemory:
    memory.api = api
    return memory


@pytest.mark.parametrize(
    "case",
    [
        ("CLM-1001", "approve", 350.0),
        ("CLM-1001", "decline", 0.0),
        ("CLM-1001", "refer", 0.0),
        ("CLM-1003", "approve", 1250.0),
    ],
)
def test_items_are_saved_after_screening_before_each_decision(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
    case: tuple[str, str, float],
) -> None:
    memory, objects, vectors = capture_stores
    claim_id, decision, payout = case
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, claim_id)
    run = f"item-capture-{claim_id}-{decision}-{payout}"
    graph_module.run_durable(
        api,
        claim_id,
        run,
        GraphStub(messages=iter([decision_message(claim_id, payout, decision)])),
        screening_llm=screening(False),
    )
    assert objects.items
    assert vectors.items
    assert api.item_memory_tasks() == []


@pytest.mark.parametrize("found", [True, False])
def test_screened_out_or_unchecked_claims_do_not_queue_items(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
    found: bool,
) -> None:
    memory, objects, _ = capture_stores
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    graph_module.run_durable(
        api,
        "CLM-1001",
        f"item-screen-{found}",
        GraphStub(messages=iter([decision_message("CLM-1001", 0, "decline")])),
        screening_llm=screening(True) if found else None,
    )
    assert not objects.items
    assert api.item_memory_tasks() == []


def test_failed_index_stays_pending_and_reconcile_recovers(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
) -> None:
    memory, _, vectors = capture_stores
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    vectors.fail = True
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    graph_module.run_durable(
        api,
        "CLM-1001",
        "item-capture-failure",
        GraphStub(messages=iter([decision_message("CLM-1001", 350)])),
        screening_llm=screening(False),
    )
    assert api.get_claim("CLM-1001")["paid_amount"] == 350
    assert len(api.item_memory_tasks()) == 1
    assert "memory_warning" in [
        event["kind"] for event in api.get_claim("CLM-1001")["events"]
    ]
    vectors.fail = False
    assert save_pending_items(api, memory) == []
    assert api.item_memory_tasks() == []
    assert api.get_claim("CLM-1001")["paid_amount"] == 350


def test_screening_failure_never_queues_items(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
) -> None:
    memory, objects, _ = capture_stores
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    failed = cast(
        "BaseChatModel",
        ScreeningModelStub(ScreeningStub([ValueError("bad output")] * 3)),
    )
    with pytest.raises(RuntimeError, match="security check failed"):
        graph_module.run_durable(
            api,
            "CLM-1001",
            "item-screen-error",
            GraphStub(messages=iter([])),
            screening_llm=failed,
        )
    assert not objects.items
    assert api.item_memory_tasks() == []


def test_model_failure_after_screening_still_saves_items(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
) -> None:
    memory, objects, _ = capture_stores
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    with pytest.raises(RuntimeError, match="generator raised StopIteration"):
        graph_module.run_durable(
            api,
            "CLM-1001",
            "item-model-error",
            GraphStub(messages=iter([])),
            screening_llm=screening(False),
        )
    assert objects.items
    assert api.item_memory_tasks() == []


def test_screened_claim_without_items_creates_no_vectors(
    client: TestClient,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    capture_stores: tuple[ItemMemory, ConditionalObjects, ItemVectors],
) -> None:
    memory, objects, vectors = capture_stores
    db.execute("UPDATE claims SET items = '[]' WHERE claim_id = ?", ("CLM-1001",))
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph_module, "memory_from_env", lambda _api: None)
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda api: bound_item_memory(memory, api),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    graph_module.run_durable(
        api,
        "CLM-1001",
        "item-empty",
        GraphStub(messages=iter([decision_message("CLM-1001", 0, "decline")])),
        screening_llm=screening(False),
    )
    assert not objects.items
    assert not vectors.items
    assert api.item_memory_tasks() == []


def test_evaluation_graph_does_not_create_item_store(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DURABLE_CHECKPOINTER", "memory")
    monkeypatch.setattr(
        graph_module,
        "item_memory_from_env",
        lambda _api: pytest.fail("evaluation memory"),
    )
    api = BackendApi(cast("httpx.Client", client))
    api = start_direct_claim(api, "CLM-1001")
    graph_module.run_durable(
        api,
        "CLM-1001",
        "item-evaluation",
        GraphStub(messages=iter([decision_message("CLM-1001", 0, "decline")])),
        evaluation_id="EVAL-1",
        screening_llm=screening(False),
    )
    assert api.item_memory_tasks() == []

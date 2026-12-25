import hashlib
import io
import json
from typing import Any, cast

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

from agent.item_memory import (
    ClaimedItem,
    ItemMemory,
    ItemMemoryConfig,
    ItemSearchOptions,
    item_config_from_env,
)
from agent.memory import MemoryConfig, MemoryConfigError
from agent.tests.test_memory import Embeddings, Vectors


class ConditionalObjects:
    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}
        self.before_publish: Any = None

    def put_object(self, **request: Any) -> None:  # noqa: ANN401
        key = request["Key"]
        if key.endswith("/manifest.json") and self.before_publish is not None:
            callback, self.before_publish = self.before_publish, None
            callback()
        current = self.items.get(key)
        etag = (
            hashlib.md5(current, usedforsecurity=False).hexdigest() if current else None
        )
        if request.get("IfNoneMatch") == "*" and current is not None:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        if "IfMatch" in request and request["IfMatch"] != etag:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.items[key] = request["Body"]

    def get_object(self, **request: Any) -> dict[str, Any]:  # noqa: ANN401
        value = self.items.get(request["Key"])
        if value is None:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {
            "Body": io.BytesIO(value),
            "ETag": hashlib.md5(value, usedforsecurity=False).hexdigest(),
        }

    def delete_object(self, **request: Any) -> None:  # noqa: ANN401
        self.items.pop(request["Key"], None)


class ItemVectors(Vectors):
    def __init__(self) -> None:
        super().__init__()
        self.indexes: list[str] = []
        self.fail_delete = False
        self.queries: list[dict[str, Any]] = []

    def put_vectors(self, **request: Any) -> None:  # noqa: ANN401
        self.indexes.append(request["indexName"])
        super().put_vectors(**request)

    def delete_vectors(self, **request: Any) -> None:  # noqa: ANN401
        if self.fail_delete:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteVectors")
        for key in request["keys"]:
            self.items.pop(key, None)

    def query_vectors(self, **request: Any) -> dict[str, Any]:  # noqa: ANN401
        self.queries.append(request)
        conditions = request["filter"]["$and"]
        matches = list(self.items.values())
        for condition in conditions:
            for key, wanted in condition.items():
                if isinstance(wanted, dict):
                    matches = [
                        entry
                        for entry in matches
                        if all(
                            entry["metadata"][key] >= value
                            if operator == "$gte"
                            else entry["metadata"][key] <= value
                            for operator, value in wanted.items()
                        )
                    ]
                else:
                    matches = [
                        entry for entry in matches if entry["metadata"][key] == wanted
                    ]
        return {"vectors": matches[: request["topK"]]}


class ItemAuthority:
    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}

    def current_item_memory_task(self, claim_id: str) -> dict[str, Any] | None:
        return self.tasks.get(claim_id)


class RecordedEmbeddings(Embeddings):
    def __init__(self) -> None:
        self.inputs: list[str] = []

    def invoke_endpoint(self, **request: Any) -> dict[str, Any]:  # noqa: ANN401
        self.inputs.append(json.loads(request["Body"])["inputs"])
        return super().invoke_endpoint(**request)


@pytest.fixture
def item_stores() -> tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings]:
    objects, vectors, runtime = (
        ConditionalObjects(),
        ItemVectors(),
        RecordedEmbeddings(),
    )
    config = ItemMemoryConfig(
        MemoryConfig("objects", "vectors", "summary", "ep", 2), "items"
    )
    return (
        ItemMemory(config, objects, vectors, runtime, cast("Any", ItemAuthority())),
        objects,
        vectors,
        runtime,
    )


def item(description: str = "Camera", amount: float = 99.5) -> ClaimedItem:
    return ClaimedItem(description=description, category="electronics", amount=amount)


def save_current(
    memory: ItemMemory,
    customer_id: str,
    claim_id: str,
    items: list[ClaimedItem],
    revision: int,
) -> None:
    memory.save(customer_id, claim_id, items, revision=revision)
    authority = cast("ItemAuthority", memory.api)
    authority.tasks[claim_id] = {
        "customer_id": customer_id,
        "claim_id": claim_id,
        "revision": revision,
        "items": [record.model_dump(mode="json") for record in items],
        "status": "done",
    }


def test_item_config_is_opt_in_and_requires_distinct_complete_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "UNDERCOVER_ITEM_MEMORY_INDEX",
        "UNDERCOVER_MEMORY_BUCKET",
        "UNDERCOVER_MEMORY_VECTOR_BUCKET",
        "UNDERCOVER_MEMORY_INDEX",
        "UNDERCOVER_MEMORY_ENDPOINT",
        "UNDERCOVER_MEMORY_DIMENSION",
    ):
        monkeypatch.delenv(name, raising=False)
    assert item_config_from_env() is None
    monkeypatch.setenv("UNDERCOVER_ITEM_MEMORY_INDEX", "items")
    with pytest.raises(MemoryConfigError):
        item_config_from_env()
    for name, value in {
        "UNDERCOVER_MEMORY_BUCKET": "objects",
        "UNDERCOVER_MEMORY_VECTOR_BUCKET": "vectors",
        "UNDERCOVER_MEMORY_INDEX": "summary",
        "UNDERCOVER_MEMORY_ENDPOINT": "ep",
        "UNDERCOVER_MEMORY_DIMENSION": "2",
    }.items():
        monkeypatch.setenv(name, value)
    assert item_config_from_env() is not None
    monkeypatch.setenv("UNDERCOVER_ITEM_MEMORY_INDEX", "summary")
    with pytest.raises(MemoryConfigError, match="separate"):
        item_config_from_env()


def test_save_keeps_duplicate_occurrences_and_is_idempotent(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    memory.save("CUS-1", "CLM-1", [item(), item()], revision=1)
    memory.save("CUS-1", "CLM-1", [item(), item()], revision=1)
    assert len(objects.items) == 3
    assert len(vectors.items) == 2
    assert isinstance(vectors, ItemVectors)
    assert vectors.indexes == ["items", "items"]
    for vector in vectors.items.values():
        metadata = vector["metadata"]
        assert metadata["customer_id"] == "CUS-1"
        assert metadata["claim_id"] == "CLM-1"
        assert metadata["category"] == "electronics"
        assert metadata["amount"] == 99.5
        assert (
            json.loads(objects.items[metadata["object_key"]])["description"] == "Camera"
        )


def test_failed_index_does_not_publish_snapshot(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    memory.save("CUS-1", "CLM-1", [item()], revision=1)
    manifest = "customers/CUS-1/items/CLM-1/manifest.json"
    previous = objects.items[manifest]
    vectors.fail = True
    with pytest.raises(ClientError):
        memory.save("CUS-1", "CLM-1", [item("Laptop")], revision=2)
    assert objects.items[manifest] == previous
    vectors.fail = False
    memory.save("CUS-1", "CLM-1", [item("Laptop")], revision=2)
    assert objects.items[manifest] != previous


def test_replacing_and_removing_items_cleans_the_previous_snapshot(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    save_current(memory, "CUS-1", "CLM-1", [item(), item("Laptop")], revision=1)
    stale = next(iter(vectors.items.values()))["metadata"].copy()
    save_current(memory, "CUS-1", "CLM-1", [item("Laptop")], revision=2)
    assert len(vectors.items) == 1
    assert len(objects.items) == 2
    assert memory.verified(stale, "CUS-1", "CLm-other") is None
    save_current(memory, "CUS-1", "CLM-1", [], revision=3)
    assert len(vectors.items) == 0
    assert len(objects.items) == 1


def test_cleanup_failure_is_retryable(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    assert isinstance(vectors, ItemVectors)
    save_current(memory, "CUS-1", "CLM-1", [item()], revision=1)
    vectors.fail_delete = True
    with pytest.raises(ClientError):
        memory.save("CUS-1", "CLM-1", [item("Laptop")], revision=2)
    assert len(vectors.items) == 2
    vectors.fail_delete = False
    save_current(memory, "CUS-1", "CLM-1", [item("Laptop")], revision=2)
    assert len(vectors.items) == 1
    assert len(objects.items) == 2


def test_verification_rejects_another_customer_and_modified_objects(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    save_current(memory, "CUS-1", "CLM-1", [item()], revision=1)
    metadata = next(iter(vectors.items.values()))["metadata"]
    assert memory.verified(metadata, "CUS-1", "CLM-1") is None
    match = memory.verified(metadata, "CUS-1", "CLM-2")
    assert match is not None
    assert match.description == "Camera"
    with pytest.raises(ValueError, match="another customer"):
        memory.verified(metadata, "CUS-2", "CLM-2")
    key = metadata["object_key"]
    obj = json.loads(objects.items[key])
    obj["amount"] = 1
    objects.items[key] = json.dumps(obj).encode()
    with pytest.raises(ValueError, match="does not match"):
        memory.verified(metadata, "CUS-1", "CLM-2")
    obj["amount"] = metadata["amount"]
    obj["description"] = "Changed after indexing"
    objects.items[key] = json.dumps(obj).encode()
    with pytest.raises(ValueError, match="indexed version"):
        memory.verified(metadata, "CUS-1", "CLM-2")


def test_concurrent_snapshots_cannot_overwrite_the_winner(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, vectors, _ = item_stores
    memory.save("CUS-1", "CLM-1", [item()], revision=1)
    objects.before_publish = lambda: memory.save(
        "CUS-1", "CLM-1", [item("Winner")], revision=2
    )
    with pytest.raises(ClientError, match="PreconditionFailed"):
        memory.save("CUS-1", "CLM-1", [item("Loser")], revision=2)
    manifest = json.loads(objects.items["customers/CUS-1/items/CLM-1/manifest.json"])
    key = f"customers/CUS-1/items/CLM-1/{manifest['version']}/0.json"
    assert json.loads(objects.items[key])["description"] == "Winner"
    loser = next(
        vector["metadata"]
        for vector in vectors.items.values()
        if vector["metadata"]["version"] != manifest["version"]
    )
    assert memory.verified(loser, "CUS-1", "CLM-2") is None


def test_reordered_items_replace_the_old_snapshot(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, _, vectors, _ = item_stores
    memory.save("CUS-1", "CLM-1", [item(), item("Laptop")], revision=1)
    old = [value["metadata"].copy() for value in vectors.items.values()]
    memory.save("CUS-1", "CLM-1", [item("Laptop"), item()], revision=2)
    assert len(vectors.items) == 2
    assert all(memory.verified(value, "CUS-1", "CLM-2") is None for value in old)


def test_older_revision_cannot_replace_a_newer_snapshot(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, _, _ = item_stores
    memory.save("CUS-1", "CLM-1", [item("New")], revision=2)
    memory.save("CUS-1", "CLM-1", [item("Old")], revision=1)
    manifest = json.loads(objects.items["customers/CUS-1/items/CLM-1/manifest.json"])
    key = f"customers/CUS-1/items/CLM-1/{manifest['version']}/0.json"
    assert manifest["revision"] == 2
    assert json.loads(objects.items[key])["description"] == "New"
    with pytest.raises(ValueError, match="cannot be changed"):
        memory.save("CUS-1", "CLM-1", [item("Other")], revision=2)


def test_search_filters_by_customer_category_amount_and_excludes_current_claim(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, _, vectors, _ = item_stores
    save_current(
        memory, "CUS-1", "CLM-1", [item("Camera", 100), item("Laptop", 900)], 1
    )
    save_current(memory, "CUS-1", "CLM-2", [item("Current camera", 100)], 1)
    save_current(memory, "CUS-2", "CLM-3", [item("Other camera", 100)], 1)
    result = memory.search(
        "CUS-1",
        "camera",
        "CLM-2",
        ItemSearchOptions(category="electronics", minimum=100, maximum=100),
    )
    assert [match.description for match in result.matches] == ["Camera"]
    assert result.matches[0].claim_id == "CLM-1"
    assert result.approximate
    assert not result.truncated
    assert isinstance(vectors, ItemVectors)
    assert vectors.queries[-1]["indexName"] == "items"
    assert vectors.queries[-1]["filter"] == {
        "$and": [
            {"customer_id": "CUS-1"},
            {"amount": {"$gte": 100, "$lte": 100}},
            {"category": "electronics"},
        ]
    }


def test_search_requires_and_checks_the_current_backend_generation(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, _, _, _ = item_stores
    snapshot = [item("Blue camera")]
    save_current(memory, "CUS-1", "CLM-1", snapshot, revision=1)
    authority = cast("ItemAuthority", memory.api)

    authority.tasks["CLM-1"]["revision"] = 2
    assert memory.search("CUS-1", "camera", "CLM-2").matches == []

    authority.tasks["CLM-1"]["revision"] = 1
    authority.tasks["CLM-1"]["items"] = [item("Changed camera").model_dump(mode="json")]
    assert memory.search("CUS-1", "camera", "CLM-2").matches == []

    memory.api = None
    with pytest.raises(RuntimeError, match="publication authority"):
        memory.search("CUS-1", "camera", "CLM-2")


def test_search_embeds_product_name_and_type_queries(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, _, _, runtime = item_stores
    save_current(memory, "CUS-1", "CLM-1", [item("Canon camera")], 1)
    memory.search("CUS-1", "Canon", "CLM-2")
    memory.search("CUS-1", "camera", "CLM-2")
    assert isinstance(runtime, RecordedEmbeddings)
    assert runtime.inputs[-2:] == ["Canon", "camera"]


def test_vector_search_never_trusts_another_customers_results(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory, _, vectors, _ = item_stores
    memory.save("CUS-2", "CLM-2", [item("Private camera")], revision=1)
    forged = list(vectors.items.values())
    monkeypatch.setattr(vectors, "query_vectors", lambda **_kwargs: {"vectors": forged})
    with pytest.raises(ValueError, match="another customer"):
        memory.search("CUS-1", "camera", "CLM-1")


def test_search_keeps_duplicate_occurrences_and_reports_limits(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, _, _, _ = item_stores
    save_current(memory, "CUS-1", "CLM-1", [item(), item()], 1)
    result = memory.search("CUS-1", "camera", "CLM-2", ItemSearchOptions(limit=1))
    assert len(result.matches) == 1
    assert result.truncated
    result = memory.search("CUS-1", "camera", "CLM-2", ItemSearchOptions(limit=2))
    assert [match.position for match in result.matches] == [0, 1]


@pytest.mark.parametrize(("minimum", "maximum"), [(-1, 10), (10, 5), (0, float("inf"))])
def test_search_rejects_invalid_amount_ranges(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
    minimum: float,
    maximum: float,
) -> None:
    with pytest.raises(ValueError, match="valid amount range"):
        item_stores[0].search(
            "CUS-1",
            "camera",
            "CLM-2",
            ItemSearchOptions(minimum=minimum, maximum=maximum),
        )


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), -1])
def test_invalid_amount_is_rejected(amount: float) -> None:
    with pytest.raises(ValidationError):
        item(amount=amount)


def test_invalid_embedding_leaves_no_published_manifest(
    item_stores: tuple[ItemMemory, ConditionalObjects, Vectors, Embeddings],
) -> None:
    memory, objects, _, runtime = item_stores
    runtime.value = [[0.0, 0.0]]
    with pytest.raises(ValueError, match="invalid vector"):
        memory.save("CUS-1", "CLM-1", [item()])
    assert "customers/CUS-1/items/CLM-1/manifest.json" not in objects.items

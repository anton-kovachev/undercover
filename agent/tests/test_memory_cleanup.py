"""Reset reconciliation removes only artifacts in the recorded generation."""

import io
import json
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import reconcile
from agent.item_memory import ItemMemory, ItemMemoryConfig
from agent.memory import CustomerMemory, MemoryConfig
from agent.memory_cleanup import cleanup_task
from backend.claims import now
from backend.database import Database


class SharedClient:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return cast("httpx.Response", self.client.request(method, url, **kwargs))

    def close(self) -> None:
        pass


class VersionedObjects:
    def __init__(self) -> None:
        self.versions: dict[str, list[dict[str, Any]]] = {}
        self.page_size = 2
        self.fail_deletes = False

    def add(self, key: str, record: dict[str, Any]) -> str:
        version_id = f"v{sum(len(items) for items in self.versions.values()) + 1}"
        self.versions.setdefault(key, []).insert(
            0,
            {
                "Key": key,
                "VersionId": version_id,
                "IsLatest": True,
                "Body": json.dumps(record).encode(),
                "kind": "Versions",
            },
        )
        for item in self.versions[key][1:]:
            item["IsLatest"] = False
        return version_id

    def get_object(self, **request: Any) -> dict[str, Any]:
        versions = self.versions.get(request["Key"], [])
        version_id = request.get("VersionId")
        for item in versions:
            if version_id is None and item["IsLatest"]:
                return {"Body": io.BytesIO(item["Body"]), "ETag": item["VersionId"]}
            if item["VersionId"] == version_id:
                return {"Body": io.BytesIO(item["Body"]), "ETag": version_id}
        raise AssertionError(f"Unknown object version: {request}")

    def list_object_versions(self, **request: Any) -> dict[str, Any]:
        entries = [
            item.copy()
            for key in sorted(self.versions)
            if key.startswith(request["Prefix"])
            for item in self.versions[key]
        ]
        marker = request.get("VersionIdMarker")
        key_marker = request.get("KeyMarker")
        if key_marker is not None:
            try:
                index = next(
                    index
                    for index, item in enumerate(entries)
                    if item["Key"] == key_marker and item["VersionId"] == marker
                )
            except StopIteration:
                raise AssertionError("Invalid S3 pagination marker.") from None
            entries = entries[index + 1 :]
        page = entries[: self.page_size]
        result: dict[str, Any] = {
            "Versions": page,
            "DeleteMarkers": [],
            "IsTruncated": len(entries) > len(page),
        }
        if result["IsTruncated"]:
            result["NextKeyMarker"] = page[-1]["Key"]
            result["NextVersionIdMarker"] = page[-1]["VersionId"]
        return result

    def delete_objects(self, **request: Any) -> dict[str, Any]:
        if self.fail_deletes:
            return {"Errors": [{"Code": "AccessDenied"}]}
        for item in request["Delete"]["Objects"]:
            self.versions[item["Key"]] = [
                version
                for version in self.versions.get(item["Key"], [])
                if version["VersionId"] != item["VersionId"]
            ]
            if not self.versions[item["Key"]]:
                self.versions.pop(item["Key"])
        return {}


class PagedVectors:
    def __init__(self, values: list[dict[str, Any]], page_size: int = 2) -> None:
        self.values = values
        self.page_size = page_size
        self.list_calls = 0
        self.deleted: list[str] = []

    def list_vectors(self, **request: Any) -> dict[str, Any]:
        self.list_calls += 1
        start = int(request.get("nextToken", "0"))
        page = self.values[start : start + self.page_size]
        next_start = start + len(page)
        result: dict[str, Any] = {"vectors": page}
        if next_start < len(self.values):
            result["nextToken"] = str(next_start)
        return result

    def delete_vectors(self, **request: Any) -> None:
        self.deleted.extend(request["keys"])


def memory_config() -> MemoryConfig:
    return MemoryConfig("object-bucket", "vector-bucket", "summary", "endpoint", 2)


def summary_record(customer_id: str, claim_id: str, task_id: str) -> dict[str, Any]:
    return {
        "customer_id": customer_id,
        "claim_id": claim_id,
        "task_id": task_id,
        "text": "safe structured memory",
    }


def test_summary_cleanup_paginates_and_preserves_new_and_other_claims() -> None:
    customer_id, claim_id = "CUS-3001", "CLM-1001"
    objects = VersionedObjects()
    old_key = f"customers/{customer_id}/claim/{claim_id}/MEM-OLD.json"
    new_key = f"customers/{customer_id}/claim/{claim_id}/MEM-NEW.json"
    other_key = f"customers/{customer_id}/claim/CLM-1003/MEM-OTHER.json"
    legacy_key = f"customers/{customer_id}/claim/{claim_id}.json"
    for key, task_id in (
        (old_key, "MEM-OLD"),
        (new_key, "MEM-NEW"),
        (other_key, "MEM-OTHER"),
        (legacy_key, ""),
    ):
        objects.add(key, summary_record(customer_id, claim_id, task_id))
    vectors = PagedVectors(
        [
            {
                "key": vector_key,
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": vector_claim,
                    **({"task_id": task_id} if task_id is not None else {}),
                },
            }
            for vector_key, task_id, vector_claim in (
                ("old-vector", "MEM-OLD", claim_id),
                ("new-vector", "MEM-NEW", claim_id),
                ("other-vector", "MEM-OTHER", "CLM-1003"),
                ("legacy-vector", None, claim_id),
            )
        ]
    )
    memory = CustomerMemory(memory_config(), objects, vectors, runtime=None)

    cleanup_task(
        memory,
        None,
        {
            "customer_id": customer_id,
            "claim_id": claim_id,
            "summary_task_ids": ["MEM-OLD"],
            "item_revision": None,
        },
    )

    assert old_key not in objects.versions
    assert legacy_key not in objects.versions
    assert new_key in objects.versions
    assert other_key in objects.versions
    assert set(vectors.deleted) == {"old-vector", "legacy-vector"}
    assert vectors.list_calls == 2


def test_item_cleanup_keeps_newer_snapshot_and_deletes_old_revision() -> None:
    customer_id, claim_id = "CUS-3001", "CLM-1001"
    config = memory_config()
    objects = VersionedObjects()
    prefix = f"customers/{customer_id}/items/{claim_id}"
    manifest_key = f"{prefix}/manifest.json"
    objects.add(manifest_key, {"version": "oldversion", "count": 1, "revision": 1})
    objects.add(manifest_key, {"version": "middleversion", "count": 1, "revision": 2})
    objects.add(manifest_key, {"version": "newversion", "count": 1, "revision": 3})
    old_key = f"{prefix}/oldversion/0.json"
    middle_key = f"{prefix}/middleversion/0.json"
    new_key = f"{prefix}/newversion/0.json"
    objects.add(
        old_key,
        {"version": "oldversion", "revision": 1, "description": "old"},
    )
    objects.add(
        middle_key,
        {"version": "middleversion", "revision": 2, "description": "middle"},
    )
    objects.add(
        new_key,
        {"version": "newversion", "revision": 3, "description": "new"},
    )
    vectors = PagedVectors(
        [
            {
                "key": "old-item",
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": claim_id,
                    "revision": 1,
                    "object_key": old_key,
                },
            },
            {
                "key": "middle-item",
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": claim_id,
                    "revision": 2,
                    "object_key": middle_key,
                },
            },
            {
                "key": "new-item",
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": claim_id,
                    "revision": 3,
                    "object_key": new_key,
                },
            },
            {
                "key": "other-claim",
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": "CLM-1003",
                    "revision": 1,
                },
            },
        ]
    )
    items = ItemMemory(ItemMemoryConfig(config, "items"), objects, vectors, None)

    cleanup_task(
        CustomerMemory(config, objects, PagedVectors([]), None),
        items,
        {
            "customer_id": customer_id,
            "claim_id": claim_id,
            "summary_task_ids": [],
            "item_revision": 1,
        },
    )

    current_manifest = json.loads(
        objects.get_object(Bucket="object-bucket", Key=manifest_key)["Body"].read()
    )
    assert current_manifest["revision"] == 3
    assert old_key not in objects.versions
    assert middle_key in objects.versions
    assert new_key in objects.versions
    assert vectors.deleted == ["old-item"]


def test_partial_s3_delete_fails_cleanup_for_retry() -> None:
    customer_id, claim_id = "CUS-3001", "CLM-1001"
    objects = VersionedObjects()
    old_key = f"customers/{customer_id}/claim/{claim_id}/MEM-OLD.json"
    objects.add(old_key, summary_record(customer_id, claim_id, "MEM-OLD"))
    objects.fail_deletes = True
    memory = CustomerMemory(memory_config(), objects, PagedVectors([]), None)

    with pytest.raises(RuntimeError, match="did not delete every"):
        cleanup_task(
            memory,
            None,
            {
                "customer_id": customer_id,
                "claim_id": claim_id,
                "summary_task_ids": ["MEM-OLD"],
                "item_revision": None,
            },
        )
    assert old_key in objects.versions

    objects.fail_deletes = False
    cleanup_task(
        memory,
        None,
        {
            "customer_id": customer_id,
            "claim_id": claim_id,
            "summary_task_ids": ["MEM-OLD"],
            "item_revision": None,
        },
    )
    assert old_key not in objects.versions


def test_unknown_old_manifest_blocks_cleanup_instead_of_reporting_success() -> None:
    customer_id, claim_id = "CUS-3001", "CLM-1001"
    config = memory_config()
    objects = VersionedObjects()
    prefix = f"customers/{customer_id}/items/{claim_id}"
    manifest_key = f"{prefix}/manifest.json"
    objects.add(manifest_key, {"version": "legacy", "count": 1})
    objects.add(manifest_key, {"version": "current", "count": 1, "revision": 3})
    old_key = f"{prefix}/legacy/0.json"
    objects.add(old_key, {"version": "legacy", "description": "legacy"})
    items = ItemMemory(
        ItemMemoryConfig(config, "items"),
        objects,
        PagedVectors([]),
        runtime=None,
    )

    with pytest.raises(RuntimeError, match="manifest version"):
        cleanup_task(
            CustomerMemory(config, objects, PagedVectors([]), None),
            items,
            {
                "customer_id": customer_id,
                "claim_id": claim_id,
                "summary_task_ids": [],
                "item_revision": 1,
            },
        )

    assert old_key in objects.versions


def test_cleanup_refuses_legacy_outbox_without_generation_metadata() -> None:
    objects = VersionedObjects()
    memory = CustomerMemory(memory_config(), objects, PagedVectors([]), None)

    with pytest.raises(RuntimeError, match="generation metadata is unavailable"):
        cleanup_task(
            memory,
            None,
            {
                "customer_id": "CUS-3001",
                "claim_id": "CLM-1001",
                "summary_task_ids": None,
                "item_revision": None,
            },
        )

    assert objects.versions == {}


def test_reconcile_retries_a_partial_cleanup_in_a_later_run(
    client: TestClient,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer_id, claim_id = "CUS-3001", "CLM-1001"
    stamp = now()
    db.execute(
        "INSERT INTO memory_cleanup_tasks "
        "(cleanup_id, claim_id, customer_id, summary_task_ids, item_revision, "
        "status, created_at) VALUES (?, ?, ?, ?, NULL, 'pending', ?)",
        ("CLEAN-RETRY", claim_id, customer_id, '["MEM-OLD"]', stamp),
    )
    objects = VersionedObjects()
    old_key = f"customers/{customer_id}/claim/{claim_id}/MEM-OLD.json"
    objects.add(old_key, {"task_id": "MEM-OLD"})
    objects.fail_deletes = True
    memory = CustomerMemory(memory_config(), objects, PagedVectors([]), None)
    monkeypatch.setattr(
        reconcile,
        "backend_client",
        lambda: cast("httpx.Client", SharedClient(client)),
    )
    monkeypatch.setattr(reconcile, "memory_from_env", lambda _api: memory)
    monkeypatch.setattr(reconcile, "item_memory_from_env", lambda _api: None)

    warnings = reconcile.reconcile_once()
    failed = db.fetch_one(
        "SELECT status, attempts, last_error FROM memory_cleanup_tasks "
        "WHERE cleanup_id = ?",
        ("CLEAN-RETRY",),
    )
    assert warnings == [f"Memory cleanup for {claim_id} needs retry (RuntimeError)."]
    assert failed is not None
    assert failed["status"] == "pending"
    assert failed["attempts"] == 1
    assert failed["last_error"] == "RuntimeError"
    assert old_key in objects.versions

    objects.fail_deletes = False
    assert reconcile.reconcile_once() == []
    completed = db.fetch_one(
        "SELECT status, attempts FROM memory_cleanup_tasks WHERE cleanup_id = ?",
        ("CLEAN-RETRY",),
    )
    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["attempts"] == 2
    assert old_key not in objects.versions

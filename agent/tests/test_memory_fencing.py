"""Memory publication follows the backend's current decision generation."""

import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any, cast

import httpx
import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from agent.api import BackendApi, BackendError
from agent.item_memory import ClaimedItem, ItemMemory, ItemMemoryConfig
from agent.memory import CustomerMemory, MemoryConfig, _digest, summary
from backend.database import Database
from backend.item_memory import screening_fingerprint
from backend.memory import MemoryTaskRepository
from backend.seed import seed
from backend.settings import DATA_DIR
from backend.work_coordination import WorkCoordinator


class Objects:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put_object(self, **request: Any) -> None:
        key = request["Key"]
        if request.get("IfNoneMatch") == "*" and key in self.data:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        if request.get("IfMatch") and request["IfMatch"] != str(hash(self.data[key])):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.data[key] = request["Body"]

    def get_object(self, **request: Any) -> dict[str, Any]:
        if request["Key"] not in self.data:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data = self.data[request["Key"]]
        return {"Body": io.BytesIO(data), "ETag": str(hash(data))}

    def delete_object(self, **request: Any) -> None:
        self.data.pop(request["Key"], None)


class Vectors:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}

    def put_vectors(self, **request: Any) -> None:
        for vector in request["vectors"]:
            self.data[vector["key"]] = vector

    def query_vectors(self, **request: Any) -> dict[str, Any]:
        customer_id = request["filter"]["customer_id"]
        return {
            "vectors": [
                vector
                for vector in self.data.values()
                if vector["metadata"]["customer_id"] == customer_id
            ]
        }

    def delete_vectors(self, **request: Any) -> None:
        for key in request["keys"]:
            self.data.pop(key, None)


class Embeddings:
    def invoke_endpoint(self, **_request: Any) -> dict[str, Any]:
        return {"Body": io.BytesIO(json.dumps([[0.5, 0.5]]).encode())}


def test_stale_snapshot_cannot_publish_or_replace_new_decision(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "enabled")
    claim_id = "CLM-1001"
    endpoint = f"/api/claims/{claim_id}"
    api = BackendApi(cast("httpx.Client", client))
    memory = CustomerMemory(
        MemoryConfig("bucket", "vectors", "index", "endpoint", 2),
        Objects(),
        Vectors(),
        Embeddings(),
        api,
    )

    def decide(reason: str) -> dict[str, Any]:
        started = client.post(f"{endpoint}/start-direct")
        assert started.status_code == 200
        response = client.post(
            f"{endpoint}/decision",
            json={
                "claim_lease_token": started.json()["claim_lease_token"],
                "decision": "decline",
                "payout": 0,
                "reason": reason,
                "policy_section": "3",
                "decided_by": "Agent",
            },
        )
        assert response.status_code == 200
        return api.memory_tasks()[0]

    old = decide("old")
    memory.save(old["customer_id"], claim_id, summary(old["payload"]), old["task_id"])
    assert client.post(f"{endpoint}/reset").status_code == 200
    current = decide("new")
    assert current["task_id"] != old["task_id"]
    with pytest.raises(BackendError):
        api.finish_memory_task(old["task_id"])
    memory.save(
        current["customer_id"],
        claim_id,
        summary(current["payload"]),
        current["task_id"],
    )
    api.finish_memory_task(current["task_id"])
    memory.save(old["customer_id"], claim_id, summary(old["payload"]), old["task_id"])
    assert memory.search(old["customer_id"], "claim") == [summary(current["payload"])]
    assert (
        memory.read_current(old["customer_id"], claim_id)["task_id"]
        == current["task_id"]
    )


def test_summary_generation_is_immutable() -> None:
    memory = CustomerMemory(
        MemoryConfig("bucket", "vectors", "index", "endpoint", 2),
        Objects(),
        Vectors(),
        Embeddings(),
    )
    memory.save("CUS-1", "CLM-1", "original", "MEM-1")
    memory.save("CUS-1", "CLM-1", "original", "MEM-1")
    with pytest.raises(ValueError, match="generation cannot be changed"):
        memory.save("CUS-1", "CLM-1", "replacement", "MEM-1")


def _decide_again(client: TestClient, endpoint: str) -> None:
    token = client.post(f"{endpoint}/start-direct").json()["claim_lease_token"]
    response = client.post(
        f"{endpoint}/decision",
        json={
            "claim_lease_token": token,
            "decision": "decline",
            "payout": 0,
            "reason": "Not covered",
            "policy_section": "3",
            "decided_by": "Agent",
        },
    )
    assert response.status_code == 200


def test_legacy_summary_requires_matching_current_task_and_customer(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "enabled")
    endpoint = "/api/claims/CLM-1001"
    token = client.post(f"{endpoint}/start-direct").json()["claim_lease_token"]
    response = client.post(
        f"{endpoint}/decision",
        json={
            "claim_lease_token": token,
            "decision": "decline",
            "payout": 0,
            "reason": "Not covered",
            "policy_section": "3",
            "decided_by": "Agent",
        },
    )
    assert response.status_code == 200
    api = BackendApi(cast("httpx.Client", client))
    task = api.memory_tasks()[0]
    api.finish_memory_task(task["task_id"])
    text = summary(task["payload"])
    customer_id, claim_id = task["customer_id"], task["claim_id"]
    key = f"customers/{customer_id}/claim/{claim_id}.json"
    objects, vectors = Objects(), Vectors()
    objects.put_object(
        Key=key,
        Body=json.dumps(
            {
                "customer_id": customer_id,
                "claim_id": claim_id,
                "text": text,
                "version": _digest(text),
            }
        ).encode(),
    )
    vectors.put_vectors(
        vectors=[
            {
                "key": "legacy",
                "metadata": {
                    "customer_id": customer_id,
                    "claim_id": claim_id,
                    "object_key": key,
                    "version": _digest(text),
                },
            }
        ]
    )
    memory = CustomerMemory(
        MemoryConfig("bucket", "vectors", "index", "endpoint", 2),
        objects,
        vectors,
        Embeddings(),
        api,
    )
    assert memory.search(customer_id, "claim") == [text]
    assert memory.read_current(customer_id, claim_id)["text"] == text
    with pytest.raises(ValueError, match="another customer's memory"):
        memory._verified(vectors.data["legacy"]["metadata"], "CUS-OTHER", None)
    forged = {**vectors.data["legacy"]["metadata"], "customer_id": "CUS-OTHER"}
    with pytest.raises(ValueError, match="does not match its customer"):
        memory._verified(forged, "CUS-OTHER", None)
    db.execute("DELETE FROM memory_tasks WHERE claim_id = ?", (claim_id,))
    assert memory.search(customer_id, "claim") == [text]
    record = json.loads(objects.data[key])
    record["text"] = "Outdated"
    record["version"] = _digest(record["text"])
    objects.data[key] = json.dumps(record).encode()
    assert memory.search(customer_id, "claim") == []
    assert client.post(f"{endpoint}/reset").status_code == 200
    assert memory.search(customer_id, "claim") == []
    with pytest.raises(LookupError, match="No current memory"):
        memory.read_current(customer_id, claim_id)
    record["text"] = text
    record["version"] = _digest(text)
    objects.data[key] = json.dumps(record).encode()
    monkeypatch.delenv("UNDERCOVER_MEMORY_BUCKET")
    _decide_again(client, endpoint)
    assert memory.search(customer_id, "claim") == []
    with pytest.raises(LookupError, match="No current memory"):
        memory.read_current(customer_id, claim_id)
    assert client.post(f"{endpoint}/reset").status_code == 200
    monkeypatch.setenv("UNDERCOVER_MEMORY_BUCKET", "enabled")
    _decide_again(client, endpoint)
    task = api.memory_tasks()[0]
    api.finish_memory_task(task["task_id"])
    assert memory.search(customer_id, "claim") == []
    with pytest.raises(LookupError, match="No current memory"):
        memory.read_current(customer_id, claim_id)


def test_stale_item_snapshot_cannot_publish_after_input_changes(
    client: TestClient, db: Database
) -> None:
    claim_id = "CLM-1001"
    endpoint = f"/api/claims/{claim_id}"
    token = client.post(f"{endpoint}/start-direct").json()["claim_lease_token"]
    api = BackendApi(cast("httpx.Client", client))
    vectors = Vectors()
    memory = ItemMemory(
        ItemMemoryConfig(
            MemoryConfig("bucket", "vectors", "summary", "endpoint", 2), "items"
        ),
        Objects(),
        vectors,
        Embeddings(),
        api,
    )

    def queue() -> dict[str, Any]:
        claim = client.get(endpoint).json()
        response = client.post(
            f"/api/item-memory-tasks/{claim_id}/queue",
            json={
                "claim_lease_token": token,
                "fingerprint": screening_fingerprint(claim),
            },
        )
        assert response.status_code == 200
        return response.json()

    old = queue()
    memory.save(
        old["customer_id"],
        claim_id,
        [ClaimedItem.model_validate(item) for item in old["items"]],
        revision=old["revision"],
    )
    old_vector = next(iter(vectors.data.values()))["metadata"]
    db.execute(
        "UPDATE claims SET items = ? WHERE claim_id = ?",
        (
            json.dumps([{"description": "New", "category": "bag", "amount": 20}]),
            claim_id,
        ),
    )
    assert (
        client.post(
            f"/api/item-memory-tasks/{claim_id}/{old['revision']}/done"
        ).status_code
        == 409
    )
    assert memory.verified(old_vector, old["customer_id"], "CLM-OTHER") is None
    current = queue()
    assert current["revision"] > old["revision"]
    memory.save(
        current["customer_id"],
        claim_id,
        [ClaimedItem.model_validate(item) for item in current["items"]],
        revision=current["revision"],
    )
    assert (
        client.post(
            f"/api/item-memory-tasks/{claim_id}/{current['revision']}/done"
        ).status_code
        == 200
    )
    new_vector = next(iter(vectors.data.values()))["metadata"]
    match = memory.verified(new_vector, current["customer_id"], "CLM-OTHER")
    assert match is not None
    assert match.description == "New"
    memory.save(
        old["customer_id"],
        claim_id,
        [ClaimedItem.model_validate(item) for item in old["items"]],
        revision=old["revision"],
    )
    assert memory.verified(new_vector, current["customer_id"], "CLM-OTHER") == match
    db.execute(
        "UPDATE item_memory_tasks SET screened_fingerprint = '' WHERE claim_id = ?",
        (claim_id,),
    )
    assert memory.verified(new_vector, current["customer_id"], "CLM-OTHER") is None
    live = client.get(endpoint).json()
    fingerprint = screening_fingerprint(live)
    db.execute(
        "INSERT INTO item_memory_backfill "
        "(claim_id, status, fingerprint, error, attempts, updated_at) "
        "VALUES (?, 'queued', ?, '', 1, 'now')",
        (claim_id, fingerprint),
    )
    assert memory.verified(new_vector, current["customer_id"], "CLM-OTHER") == match
    db.execute(
        "UPDATE item_memory_backfill SET fingerprint = ? WHERE claim_id = ?",
        ("0" * 64, claim_id),
    )
    assert memory.verified(new_vector, current["customer_id"], "CLM-OTHER") is None


@pytest.mark.skipif(
    not os.getenv("POSTGRES_INTEGRATION_TEST_URL"),
    reason="Requires a disposable PostgreSQL test database",
)
def test_postgres_memory_publication_serializes_with_decision_replacement() -> None:
    db = Database(os.environ["POSTGRES_INTEGRATION_TEST_URL"], durable=True)
    seed(db, DATA_DIR)
    work = WorkCoordinator(db)
    work.initialize()
    repo = MemoryTaskRepository(db)
    claim_id = "CLM-1002"

    def replace_decision(reason: str) -> None:
        db.execute(
            "UPDATE claims SET status = 'decided', decision = 'decline', "
            "payout = 0, reason = ?, policy_section = '3' WHERE claim_id = ?",
            (reason, claim_id),
        )
        db.execute("DELETE FROM memory_tasks WHERE claim_id = ?", (claim_id,))
        claim = db.fetch_one("SELECT * FROM claims WHERE claim_id = ?", (claim_id,))
        assert claim is not None
        repo.queue(dict(claim))

    with db.transaction():
        work.lock()
        replace_decision("old")
    old = next(task for task in repo.pending() if task.claim_id == claim_id)
    entered, finish, publishing = Event(), Event(), Event()

    def replace() -> None:
        with db.transaction():
            work.lock()
            replace_decision("new")
            entered.set()
            assert finish.wait(5)

    def publish_old() -> bool:
        publishing.set()
        return repo.finish(old.task_id, None)

    with ThreadPoolExecutor(max_workers=2) as executor:
        transition = executor.submit(replace)
        assert entered.wait(5)
        stale = executor.submit(publish_old)
        assert publishing.wait(5)
        assert not stale.done()
        finish.set()
        transition.result(timeout=5)
        assert not stale.result(timeout=5)

    current = next(task for task in repo.pending() if task.claim_id == claim_id)
    assert current.task_id != old.task_id
    assert repo.finish(current.task_id, None)
    published = repo.current(claim_id)
    assert published is not None
    assert published.payload["reason"] == "new"

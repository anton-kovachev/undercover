from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel

from agent import item_backfill
from agent.api import BackendApi
from agent.item_backfill import run_batch
from agent.item_memory import ItemMemory, ItemMemoryConfig
from agent.item_tasks import save_pending_items
from agent.memory import MemoryConfig
from agent.screening import ScreeningOutcome
from agent.tests.test_item_memory import ConditionalObjects, ItemVectors
from agent.tests.test_memory import Embeddings
from agent.tests.test_screening import ScreeningModelStub, ScreeningStub, raw_answer
from backend.database import Database
from backend.item_memory import screening_fingerprint


def checker(responses: list[object]) -> BaseChatModel:
    return cast("BaseChatModel", ScreeningModelStub(ScreeningStub(responses)))


def test_backfill_screens_and_resumes_without_changing_claims(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = BackendApi(cast("httpx.Client", client))
    initial = api.get_claim("CLM-1001")
    result = run_batch(
        api,
        checker(
            [
                raw_answer(False, "Normal claim."),
                raw_answer(True, "Instruction found."),
                ValueError("unavailable"),
                ValueError("unavailable"),
                ValueError("unavailable"),
            ]
        ),
        3,
    )
    assert result["queued"] == 1
    assert result["flagged"] == 1
    assert result["failed"] == 1
    assert result["pending_items"] == 1
    assert api.get_claim("CLM-1001") == initial
    monkeypatch.setattr(api, "item_backfill_batch", lambda _limit: ["CLM-1003"])
    result = run_batch(api, checker([raw_answer(False, "Normal claim.")]), 1)
    assert result["failed"] == 0
    assert result["queued"] == 2
    assert result["pending_items"] == 2
    assert api.get_claim("CLM-1001") == initial


def test_backfill_reconciliation_indexes_only_screened_items(
    client: TestClient,
) -> None:
    api = BackendApi(cast("httpx.Client", client))
    memory = ItemMemory(
        ItemMemoryConfig(
            MemoryConfig("objects", "vectors", "summary", "ep", 2), "items"
        ),
        ConditionalObjects(),
        ItemVectors(),
        Embeddings(),
        api,
    )
    original = api.get_claim("CLM-1001")
    progress = run_batch(
        api,
        checker([raw_answer(False, "Normal claim."), raw_answer(True, "Instruction.")]),
        2,
    )
    assert progress["queued"] == 1
    assert progress["flagged"] == 1
    assert progress["pending_items"] == 1
    assert save_pending_items(api, memory) == []
    assert save_pending_items(api, memory) == []
    matches = memory.search(str(original["customer_id"]), "item", "other").matches
    assert len(matches) == len(original["items"])
    assert all(match.claim_id == "CLM-1001" for match in matches)
    assert api.item_backfill_progress()["pending_items"] == 0
    assert api.get_claim("CLM-1001") == original


def test_interrupted_backfill_requeues_idempotently(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = BackendApi(cast("httpx.Client", client))
    original = api.record_item_backfill

    def interrupted(_claim_id: str, _result: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(api, "record_item_backfill", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        run_batch(api, checker([raw_answer(False, "Normal claim.")]), 1)
    task = api.item_memory_tasks()[0]
    monkeypatch.setattr(api, "record_item_backfill", original)
    progress = run_batch(api, checker([raw_answer(False, "Normal claim.")]), 1)
    assert progress["queued"] == 1
    assert len(api.item_memory_tasks()) == 1
    assert api.item_memory_tasks()[0]["revision"] == task["revision"]


def test_empty_claims_and_evaluation_copies_are_handled_separately(
    client: TestClient, db: Database
) -> None:
    db.execute("UPDATE claims SET items = '[]' WHERE claim_id = ?", ("CLM-1001",))
    db.execute(
        "INSERT INTO evaluations "
        "(evaluation_id, set_label, concurrency, model, reasoning_effort, "
        "status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("EVAL-B", "evaluation", 1, "model", "low", "planned", "created"),
    )
    db.execute(
        "INSERT INTO evaluation_claims "
        "(evaluation_id, copy_claim_id, source_claim_id) VALUES (?, ?, ?)",
        ("EVAL-B", "CLM-1002", "CLM-1001"),
    )
    api = BackendApi(cast("httpx.Client", client))
    assert "CLM-1002" not in api.item_backfill_batch(50)
    result = run_batch(api, checker([raw_answer(False, "Normal claim.")]), 1)
    assert result["empty"] == 1
    assert result["pending_items"] == 0
    token = api.acquire_item_backfill_lease()
    try:
        assert (
            client.post(
                "/api/item-memory-backfill/CLM-1002",
                json={
                    "status": "flagged",
                    "fingerprint": "0" * 64,
                    "error": "",
                    "token": token,
                },
            ).status_code
            == 404
        )
    finally:
        api.release_item_backfill_lease(token)


def test_backfill_rejects_bad_batch_size(client: TestClient) -> None:
    api = BackendApi(cast("httpx.Client", client))
    with pytest.raises(ValueError, match="batch size"):
        run_batch(api, checker([]), 0)
    assert client.get("/api/item-memory-backfill/batch/51").status_code == 422
    assert (
        client.get(
            "/api/item-memory-backfill/progress", headers={"X-API-Key": ""}
        ).status_code
        == 401
    )


def test_backfill_does_not_queue_claim_changed_during_screening(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = item_backfill.screen_claim

    def screen_after_change(
        claim: dict[str, Any], model: BaseChatModel
    ) -> ScreeningOutcome:
        db.execute(
            "UPDATE claims SET story = ? WHERE claim_id = ?",
            ("Changed after screening started.", claim["claim_id"]),
        )
        return original(claim, model)

    monkeypatch.setattr(item_backfill, "screen_claim", screen_after_change)
    api = BackendApi(cast("httpx.Client", client))
    progress = run_batch(api, checker([raw_answer(False, "Normal claim.")]), 1)
    assert progress["failed"] == 1
    assert progress["queued"] == 0
    assert api.item_memory_tasks() == []


def test_backfill_lease_excludes_concurrent_and_expired_operators(
    client: TestClient, db: Database
) -> None:
    api = BackendApi(cast("httpx.Client", client))
    stale = api.acquire_item_backfill_lease()
    assert client.post("/api/item-memory-backfill/lease").status_code == 409
    db.execute("UPDATE item_memory_backfill_lease SET expires_at = 0")
    current = api.acquire_item_backfill_lease()
    fingerprint = screening_fingerprint(api.get_claim("CLM-1001"))
    assert (
        client.post(
            "/api/item-memory-backfill/queue/CLM-1001",
            json={"fingerprint": fingerprint, "token": stale},
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/item-memory-backfill/CLM-1001",
            json={
                "status": "flagged",
                "fingerprint": fingerprint,
                "error": "",
                "token": stale,
            },
        ).status_code
        == 409
    )
    api.release_item_backfill_lease(stale)
    assert client.post("/api/item-memory-backfill/lease").status_code == 409
    assert api.queue_backfill_item("CLM-1001", fingerprint, current) is not None
    api.release_item_backfill_lease(current)


def test_reset_fences_an_in_flight_backfill(client: TestClient) -> None:
    api = BackendApi(cast("httpx.Client", client))
    claim_id = "CLM-1001"
    assert client.post(f"/api/claims/{claim_id}/start-direct").status_code == 200
    token = api.acquire_item_backfill_lease()
    fingerprint = screening_fingerprint(api.get_claim(claim_id))

    assert client.post(f"/api/claims/{claim_id}/reset").status_code == 200
    assert (
        client.post(
            f"/api/item-memory-backfill/queue/{claim_id}",
            json={"fingerprint": fingerprint, "token": token},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/item-memory-backfill/{claim_id}",
            json={
                "status": "flagged",
                "fingerprint": fingerprint,
                "error": "",
                "token": token,
            },
        ).status_code
        == 409
    )
    assert api.item_memory_tasks() == []
    current = api.acquire_item_backfill_lease()
    api.release_item_backfill_lease(current)


def test_failed_bulk_reset_preserves_backfill_lease(client: TestClient) -> None:
    api = BackendApi(cast("httpx.Client", client))
    claim_id = "CLM-1001"
    assert client.post(f"/api/claims/{claim_id}/start-direct").status_code == 200
    token = api.acquire_item_backfill_lease()
    fingerprint = screening_fingerprint(api.get_claim(claim_id))
    assert (
        client.post(
            "/api/claims/reset", json={"claim_ids": [claim_id, "missing"]}
        ).status_code
        == 404
    )
    assert api.queue_backfill_item(claim_id, fingerprint, token) is not None
    api.release_item_backfill_lease(token)

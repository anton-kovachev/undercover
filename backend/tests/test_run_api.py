import pytest
from fastapi.testclient import TestClient

from backend import invocation
from backend.main import create_app
from backend.settings import Settings
from backend.tests.claim_helpers import owned, start_claim


def test_run_starts_the_agent_in_the_background(settings: Settings) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings, runner=lambda claim, thread: runs.append((claim, thread))
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        response = client.post("/api/claims/CLM-1001/run")
        assert response.status_code == 200
        body = response.json()
        assert body["claim_id"] == "CLM-1001"
        assert body["thread_id"].startswith("CLM-1001-")
        assert runs == [("CLM-1001", body["thread_id"])]
        assert client.get("/api/claims/CLM-1001").json()["status"] == "in_progress"


def test_run_twice_rejects_a_second_owner(client: TestClient) -> None:
    first = client.post("/api/claims/CLM-1001/run")
    assert first.status_code == 200
    second = client.post("/api/claims/CLM-1001/run")
    assert second.status_code == 409
    assert (
        first.json()["thread_id"]
        == client.get("/api/claims/CLM-1001").json()["thread_id"]
    )


def test_run_recovery_uses_the_persisted_thread(settings: Settings) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings, runner=lambda claim, thread: runs.append((claim, thread))
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        first = client.post("/api/claims/CLM-1001/run").json()
        app.state.db.execute(
            "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
            ("CLM-1001",),
        )
        recovered = client.post("/api/claims/CLM-1001/run")

        assert recovered.status_code == 200
        assert recovered.json()["thread_id"] == first["thread_id"]
        assert runs == [("CLM-1001", first["thread_id"])] * 2
        assert (
            client.get("/api/claims/CLM-1001").json()["thread_id"] == first["thread_id"]
        )


def test_run_recovery_without_a_thread_is_refused(settings: Settings) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings, runner=lambda claim, thread: runs.append((claim, thread))
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        assert client.post("/api/claims/CLM-1001/run").status_code == 200
        app.state.db.execute(
            "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
            ("CLM-1001",),
        )
        app.state.db.execute(
            "UPDATE claims SET thread_id = NULL WHERE claim_id = ?", ("CLM-1001",)
        )
        recovered = client.post("/api/claims/CLM-1001/run")

        assert recovered.status_code == 409
        assert len(runs) == 1


def test_run_on_an_unknown_claim_is_not_found(client: TestClient) -> None:
    assert client.post("/api/claims/CLM-9999/run").status_code == 404


def test_provider_failure_has_an_error_status_and_can_retry(
    settings: Settings,
) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings, runner=lambda claim, thread: runs.append((claim, thread))
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        assert start_claim(client, "CLM-1001").status_code == 200
        failed = client.post(
            "/api/claims/CLM-1001/error",
            json=owned(
                client, "CLM-1001", {"reason": "The inference provider timed out."}
            ),
        )
        assert failed.status_code == 200
        assert failed.json()["status"] == "error"
        assert failed.json()["error_reason"] == "The inference provider timed out."

        retried = client.post("/api/claims/CLM-1001/retry")
        status = client.get("/api/claims/CLM-1001").json()["status"]

    assert retried.status_code == 200
    assert len(runs) == 1
    assert status == "in_progress"


def test_bulk_retry_resets_failed_claims_and_starts_one_dispatch(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatches: list[dict[str, object]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: dispatches.append(payload) or {"accepted": True},
    )
    app = create_app(
        settings,
        runner=lambda claim, thread: None,
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        assert start_claim(client, "CLM-1001").status_code == 200
        assert (
            client.post(
                "/api/claims/CLM-1001/error",
                json=owned(
                    client,
                    "CLM-1001",
                    {"reason": "Timeout while calling the inference provider."},
                ),
            ).status_code
            == 200
        )

        response = client.post(
            "/api/claims/retry-failed",
            json={"concurrency": 4},
        )

        assert response.status_code == 200
        assert response.json()["status"] == "started"
        assert response.json()["retried_count"] == 1
        assert response.json()["run_id"].startswith("RUN-")
        assert dispatches[0]["operation"] == "work_run"
        assert dispatches[0]["run_id"] == response.json()["run_id"]
        assert client.get("/api/claims/CLM-1001").json()["status"] == "waiting"


def test_individual_retry_runs_only_the_requested_claim(settings: Settings) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings,
        runner=lambda claim, thread: runs.append((claim, thread)),
    )
    with TestClient(app, headers={"X-API-Key": "test-agent-key"}) as client:
        for claim_id in ("CLM-1001", "CLM-1002"):
            assert start_claim(client, claim_id).status_code == 200
            assert (
                client.post(
                    f"/api/claims/{claim_id}/error",
                    json=owned(client, claim_id, {"reason": f"Failure for {claim_id}"}),
                ).status_code
                == 200
            )

        response = client.post("/api/claims/CLM-1001/retry")

    assert response.status_code == 200
    assert [claim_id for claim_id, _ in runs] == ["CLM-1001"]

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import invocation
from backend.database import Database
from backend.evaluations import EvaluationRepository


@pytest.fixture
def accepted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    lock = Lock()

    def invoke(payload: dict[str, object]) -> dict[str, object]:
        with lock:
            calls.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(invocation, "invoke_agent", invoke)
    return calls


def _dispatch(client: TestClient) -> Any:
    return client.post("/api/dispatches", json={"concurrency": 3})


def _evaluation(client: TestClient) -> Any:
    return client.post(
        "/api/evaluations/run",
        json={"set_label": "held_out", "tiny": True, "concurrency": 2},
    )


def _round(client: TestClient) -> Any:
    return client.post("/api/improvement/rounds", json={"reason": "Improve"})


def _owner(payload: dict[str, object], kind: str, key: str) -> dict[str, object]:
    return {
        "kind": kind,
        "work_id": payload[key],
        "lease_token": payload["lease_token"],
    }


def test_concurrent_different_starts_create_only_one(
    client: TestClient, accepted: list[dict[str, object]], db: Database
) -> None:
    barrier = Barrier(2)

    def start(kind: str) -> int:
        barrier.wait()
        return (
            _dispatch(client) if kind == "dispatch" else _evaluation(client)
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(start, ["dispatch", "evaluation"]))
    assert sorted(statuses) == [200, 409]
    assert len(accepted) == 1
    counts = db.fetch_one(
        "SELECT (SELECT COUNT(*) FROM harness_runs) + "
        "(SELECT COUNT(*) FROM evaluations) AS total"
    )
    assert counts is not None
    assert counts["total"] == 1


@pytest.mark.parametrize("start", [_dispatch, _evaluation, _round])
def test_each_work_kind_blocks_other_starts_and_has_owner_heartbeat(
    client: TestClient, accepted: list[dict[str, object]], start: Any
) -> None:
    assert start(client).status_code == 200
    assert _dispatch(client).status_code == 409
    assert _evaluation(client).status_code == 409
    assert _round(client).status_code == 409
    payload = accepted[0]
    kind = (
        "round"
        if payload["operation"] == "work_round"
        else "evaluation"
        if str(payload["run_id"]).startswith("EVAL-")
        else "dispatch"
    )
    body = _owner(payload, kind, "round_id" if kind == "round" else "run_id")
    assert client.post("/api/work/heartbeat", json=body).status_code == 200
    assert (
        client.post(
            "/api/work/heartbeat", json={**body, "lease_token": "bad"}
        ).status_code
        == 409
    )
    assert client.post("/api/work/release", json=body).status_code == 409


def test_stale_round_and_its_evaluation_are_stopped_before_takeover(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    response = _round(client)
    assert response.status_code == 200
    round_id = response.json()["round_id"]
    db.execute(
        "INSERT INTO evaluations (evaluation_id, set_label, concurrency, model, "
        "reasoning_effort, status, created_at, round_id) "
        "VALUES ('EVAL-ROUND', 'held_out', 1, 'model', 'low', 'running', 'now', ?)",
        (round_id,),
    )
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert _dispatch(client).status_code == 200
    row = db.fetch_one(
        "SELECT status, error_reason FROM improvement_rounds WHERE round_id = ?",
        (round_id,),
    )
    assert row is not None
    assert (row["status"], row["error_reason"]) == (
        "stopped",
        "The agent stopped answering",
    )
    evaluation = db.fetch_one("SELECT status, summary FROM evaluations")
    assert evaluation is not None
    assert (evaluation["status"], evaluation["summary"]) == (
        "stopped",
        "The agent stopped answering",
    )
    assert (
        client.post(
            "/api/work/heartbeat", json=_owner(accepted[0], "round", "round_id")
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "error_type",
    [
        invocation.AgentDeliveryError,
        invocation.AgentRefusal,
        invocation.AgentDeliveryUncertain,
    ],
)
def test_delivery_failure_stops_only_on_definite_failure(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    db: Database,
    error_type: type[Exception],
) -> None:
    def fail(_: dict[str, object]) -> dict[str, object]:
        raise error_type("unavailable")

    monkeypatch.setattr(invocation, "invoke_agent", fail)
    expected_status = 409 if error_type is invocation.AgentRefusal else 503
    assert _evaluation(client).status_code == expected_status
    evaluation = db.fetch_one("SELECT status FROM evaluations")
    slot = db.fetch_one("SELECT kind FROM work_coordination")
    assert evaluation is not None
    assert slot is not None
    if issubclass(error_type, invocation.AgentDeliveryError):
        assert evaluation["status"] == "stopped"
        assert slot["kind"] is None
    else:
        assert evaluation["status"] == "running"
        assert slot["kind"] == "evaluation"
        assert _dispatch(client).status_code == 409


@pytest.mark.parametrize("start", [_dispatch, _round])
def test_refusal_returns_conflict_and_releases_the_slot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db: Database, start: Any
) -> None:
    def refuse(_: dict[str, object]) -> dict[str, object]:
        raise invocation.AgentRefusal("busy")

    monkeypatch.setattr(invocation, "invoke_agent", refuse)
    assert start(client).status_code == 409
    row = db.fetch_one("SELECT kind FROM work_coordination")
    assert row is not None
    assert row["kind"] is None


def test_review_failure_is_cleared_and_uncertain_review_is_kept(
    client: TestClient,
    db: Database,
    accepted: list[dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    round_id = _round(client).json()["round_id"]
    owner = _owner(accepted[0], "round", "round_id")
    proposal = client.post(
        f"/api/improvement/rounds/{round_id}/proposals/recipe",
        json={
            "recipe": "New",
            "change_summary": "Better",
            "reason": "Improve",
            **{"lease_token": owner["lease_token"]},
        },
    )
    assert proposal.status_code == 200
    proposal_id = proposal.json()["proposal_id"]

    def fail(_: dict[str, object]) -> dict[str, object]:
        raise invocation.AgentRefusal("refused")

    monkeypatch.setattr(invocation, "invoke_agent", fail)
    response = client.post(
        f"/api/improvement/proposals/{proposal_id}/decision",
        json={"approved": True, "reason": "Good"},
    )
    assert response.status_code == 409
    assert (
        client.get(f"/api/improvement/proposals/{proposal_id}").json()["status"]
        == "pending"
    )
    assert (
        client.get(f"/api/improvement/rounds/{round_id}").json()["status"]
        == "waiting_for_recipe_approval"
    )

    def uncertain(_: dict[str, object]) -> dict[str, object]:
        raise invocation.AgentDeliveryUncertain("timeout")

    monkeypatch.setattr(invocation, "invoke_agent", uncertain)
    assert (
        client.post(
            f"/api/improvement/proposals/{proposal_id}/decision",
            json={"approved": True, "reason": "Good"},
        ).status_code
        == 503
    )
    assert (
        client.get(f"/api/improvement/proposals/{proposal_id}").json()["status"]
        == "approved"
    )
    assert _dispatch(client).status_code == 409
    row = db.fetch_one(
        "SELECT review_applied FROM improvement_proposals WHERE proposal_id = ?",
        (proposal_id,),
    )
    assert row is not None
    assert row["review_applied"] == 0


def test_review_activation_requires_the_new_lease_and_is_idempotent(
    client: TestClient, accepted: list[dict[str, object]], db: Database
) -> None:
    round_id = _round(client).json()["round_id"]
    previous = _owner(accepted[0], "round", "round_id")
    response = client.post(
        f"/api/improvement/rounds/{round_id}/proposals/recipe",
        json={
            "recipe": "New recipe",
            "change_summary": "Better",
            "reason": "Improve",
            "lease_token": previous["lease_token"],
        },
    )
    proposal_id = response.json()["proposal_id"]
    assert (
        client.post(
            f"/api/improvement/proposals/{proposal_id}/decision",
            json={"approved": True, "reason": "Good"},
        ).status_code
        == 200
    )
    assert accepted[-1]["operation"] == "carry_round_on"
    owner = _owner(accepted[-1], "round", "round_id")
    endpoint = f"/api/improvement/proposals/{proposal_id}/activate-review"
    assert client.post(endpoint, json=previous).status_code == 409
    assert client.post(endpoint, json=owner).status_code == 200
    assert client.post(endpoint, json=owner).status_code == 200
    row = db.fetch_one("SELECT COUNT(*) AS n FROM recipe_versions")
    assert row is not None
    assert row["n"] == 2


def test_legacy_agent_creation_cannot_bypass_coordination(client: TestClient) -> None:
    assert client.post("/api/runs", json={"claim_cap": 1}).status_code == 409
    assert (
        client.post(
            "/api/evaluations",
            json={"set_label": "held_out", "tiny": True, "concurrency": 1},
        ).status_code
        == 409
    )


def test_bulk_retry_uncertain_keeps_claims_for_the_persisted_run(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("UPDATE claims SET status = 'error' WHERE claim_id = 'CLM-1001'")

    def uncertain(_: dict[str, object]) -> dict[str, object]:
        raise invocation.AgentDeliveryUncertain("timeout")

    monkeypatch.setattr(invocation, "invoke_agent", uncertain)
    assert (
        client.post("/api/claims/retry-failed", json={"concurrency": 2}).status_code
        == 503
    )
    row = db.fetch_one("SELECT status FROM claims WHERE claim_id = 'CLM-1001'")
    assert row is not None
    assert row["status"] == "waiting"
    slot = db.fetch_one("SELECT kind, work_id FROM work_coordination")
    assert slot is not None
    assert slot["kind"] == "dispatch"
    assert slot["work_id"] is not None


def test_bulk_retry_definite_failure_restores_retry_metadata(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute(
        "UPDATE claims SET status = 'error', dispatch_status = 'failed' "
        "WHERE claim_id = 'CLM-1001'"
    )
    db.execute(
        "INSERT INTO claim_harness "
        "(claim_id, attempt_count, next_attempt_at, retry_disabled, failure_reason) "
        "VALUES ('CLM-1001', 2, '2027-01-01', 1, 'provider')"
    )

    def fail(_: dict[str, object]) -> dict[str, object]:
        raise invocation.AgentDeliveryError("offline")

    monkeypatch.setattr(invocation, "invoke_agent", fail)
    assert (
        client.post("/api/claims/retry-failed", json={"concurrency": 2}).status_code
        == 503
    )
    row = db.fetch_one(
        "SELECT c.status, c.dispatch_status, h.attempt_count, h.next_attempt_at, "
        "h.retry_disabled, h.failure_reason FROM claims c JOIN claim_harness h "
        "ON c.claim_id = h.claim_id WHERE c.claim_id = 'CLM-1001'"
    )
    assert row is not None
    assert tuple(row) == ("error", "failed", 2, "2027-01-01", 1, "provider")


def test_stale_dispatch_stop_reason_is_persisted(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert _evaluation(client).status_code == 200
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "stopped"
    assert run["summary"] == "The agent stopped answering"
    assert (
        client.post(
            "/api/work/release",
            json=_owner(accepted[0], "dispatch", "run_id"),
        ).status_code
        == 409
    )


def test_stale_dispatch_makes_its_interrupted_claim_available_again(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    row = db.fetch_one("SELECT claim_id FROM harness_todos WHERE run_id = ?", (run_id,))
    assert row is not None
    claim_id = row["claim_id"]
    assert (
        client.post(
            f"/api/runs/{run_id}/claims/{claim_id}/start",
            json=_owner(accepted[0], "dispatch", "run_id"),
        ).status_code
        == 200
    )
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    next_run = _dispatch(client)
    assert next_run.status_code == 200
    row = db.fetch_one(
        "SELECT status FROM harness_todos WHERE run_id = ? AND claim_id = ?",
        (next_run.json()["run_id"], claim_id),
    )
    assert row is not None
    assert row["status"] == "to_do"


def test_release_after_completion_allows_a_different_work_kind(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    owner = _owner(accepted[0], "dispatch", "run_id")
    db.execute(
        "UPDATE harness_runs SET status = 'completed' WHERE run_id = ?", (run_id,)
    )
    assert client.post("/api/work/release", json=owner).status_code == 200
    assert _evaluation(client).status_code == 200


def test_stale_worker_cannot_finish_or_fail_a_round(
    client: TestClient, accepted: list[dict[str, object]], db: Database
) -> None:
    round_id = _round(client).json()["round_id"]
    owner = _owner(accepted[0], "round", "round_id")
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert _evaluation(client).status_code == 200
    assert (
        client.post(
            f"/api/improvement/rounds/{round_id}/finish", json=owner
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/improvement/rounds/{round_id}/fail",
            json={"reason": "old failure", "lease_token": owner["lease_token"]},
        ).status_code
        == 409
    )
    assert (
        client.get(f"/api/improvement/rounds/{round_id}").json()["status"] == "stopped"
    )


def test_completing_a_dispatch_releases_its_owned_slot(
    client: TestClient, accepted: list[dict[str, object]], db: Database
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    db.execute("UPDATE harness_todos SET status = 'done' WHERE run_id = ?", (run_id,))
    token = accepted[0]["lease_token"]
    assert (
        client.post(
            f"/api/runs/{run_id}/complete",
            json={"summary": "Done", "lease_token": "wrong"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/runs/{run_id}/complete",
            json={"summary": "Done", "lease_token": token},
        ).status_code
        == 200
    )
    assert _evaluation(client).status_code == 200


def test_stale_dispatch_cannot_mutate_claim_todos_or_activity(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    token = accepted[0]["lease_token"]
    row = db.fetch_one("SELECT claim_id FROM harness_todos WHERE run_id = ?", (run_id,))
    assert row is not None
    claim_id = row["claim_id"]
    owner = _owner(accepted[0], "dispatch", "run_id")
    endpoint = f"/api/runs/{run_id}/claims/{claim_id}"
    assert client.post(f"{endpoint}/start", json=owner).status_code == 200
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert _evaluation(client).status_code == 200
    assert (
        client.post(
            f"{endpoint}/complete", json={"summary": "done", "lease_token": token}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{endpoint}/retry", json={"reason": "retry", "lease_token": token}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{endpoint}/left-for-handler",
            json={"reason": "hold", "lease_token": token},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/runs/{run_id}/activity",
            json={
                "claim_id": claim_id,
                "source": "agent",
                "kind": "test",
                "message": "old",
                "lease_token": token,
            },
        ).status_code
        == 409
    )


def test_stale_evaluation_result_and_post_judge_writes_are_fenced(
    client: TestClient,
    db: Database,
    accepted: list[dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluation_id = _evaluation(client).json()["evaluation_id"]
    owner = _owner(accepted[0], "evaluation", "run_id")
    copy = client.get(f"/api/evaluations/{evaluation_id}").json()["claims"][0][
        "copy_claim_id"
    ]

    def expire_during_judging(_: object, __: str) -> list[object]:
        db.execute(
            "UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0"
        )
        assert _dispatch(client).status_code == 200
        return []

    monkeypatch.setattr(EvaluationRepository, "_judge_rows", expire_during_judging)
    assert (
        client.post(
            f"/api/evaluations/{evaluation_id}/complete", json=owner
        ).status_code
        == 409
    )
    body = {
        "decision": "decline",
        "payout": 0,
        "reason": "No",
        "status": "decided",
        "cost": 0,
        "duration_seconds": 0,
        **owner,
    }
    assert (
        client.post(
            f"/api/evaluations/{evaluation_id}/claims/{copy}/result", json=body
        ).status_code
        == 409
    )
    assert client.get(f"/api/evaluations/{evaluation_id}").json()["status"] == "stopped"


def test_stale_round_cannot_update_progress_cost_or_conclusion(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    round_id = _round(client).json()["round_id"]
    owner = _owner(accepted[0], "round", "round_id")
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert _dispatch(client).status_code == 200
    prefix = f"/api/improvement/rounds/{round_id}"
    assert (
        client.post(
            f"{prefix}/progress",
            json={"progress": "old", "lease_token": owner["lease_token"]},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{prefix}/cost", json={"cost": 999, "lease_token": owner["lease_token"]}
        ).status_code
        == 409
    )
    assert client.post(f"{prefix}/conclude", json=owner).status_code == 409


@pytest.mark.parametrize("start", [_dispatch, _evaluation, _round])
def test_owned_failure_stops_and_releases_work(
    client: TestClient, accepted: list[dict[str, object]], start: Any
) -> None:
    response = start(client)
    assert response.status_code == 200
    payload = accepted[0]
    if payload["operation"] == "work_round":
        owner = _owner(payload, "round", "round_id")
        status_path = f"/api/improvement/rounds/{owner['work_id']}"
    elif str(payload["run_id"]).startswith("EVAL-"):
        owner = _owner(payload, "evaluation", "run_id")
        status_path = f"/api/evaluations/{owner['work_id']}"
    else:
        owner = _owner(payload, "dispatch", "run_id")
        status_path = f"/api/runs/{owner['work_id']}"
    assert (
        client.post(
            "/api/work/fail",
            json={**owner, "lease_token": "wrong", "reason": "failure"},
        ).status_code
        == 409
    )
    assert (
        client.post("/api/work/fail", json={**owner, "reason": "failure"}).status_code
        == 200
    )
    assert client.get(status_path).json()["status"] == "stopped"
    assert _evaluation(client).status_code == 200


def test_failed_dispatch_recovers_interrupted_claim_and_rejects_stale_owner(
    client: TestClient, db: Database, accepted: list[dict[str, object]]
) -> None:
    run_id = _dispatch(client).json()["run_id"]
    owner = _owner(accepted[0], "dispatch", "run_id")
    row = db.fetch_one("SELECT claim_id FROM harness_todos WHERE run_id = ?", (run_id,))
    assert row is not None
    claim_id = row["claim_id"]
    assert (
        client.post(
            f"/api/runs/{run_id}/claims/{claim_id}/start", json=owner
        ).status_code
        == 200
    )
    db.execute("UPDATE work_coordination SET started_at_us = 0, heartbeat_at_us = 0")
    assert (
        client.post("/api/work/fail", json={**owner, "reason": "old"}).status_code
        == 409
    )
    assert _dispatch(client).status_code == 200
    next_run = accepted[-1]["run_id"]
    new_owner = _owner(accepted[-1], "dispatch", "run_id")
    assert (
        client.post("/api/work/fail", json={**owner, "reason": "old"}).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/runs/{next_run}/claims/{claim_id}/start", json=new_owner
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/work/fail", json={**new_owner, "reason": "failure"}
        ).status_code
        == 200
    )
    third_run = _dispatch(client)
    assert third_run.status_code == 200
    todo = db.fetch_one(
        "SELECT status FROM harness_todos WHERE run_id = ? AND claim_id = ?",
        (third_run.json()["run_id"], claim_id),
    )
    assert todo is not None
    assert todo["status"] == "to_do"

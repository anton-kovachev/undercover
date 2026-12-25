import pytest
from fastapi.testclient import TestClient

from backend import invocation
from backend.database import Database
from backend.evaluations import EvaluationRepository
from backend.main import create_app
from backend.seed import seed
from backend.settings import DATA_DIR, Environment, Settings
from backend.workflow import WorkflowError


def test_tiny_evaluation_creates_isolated_copies() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    evaluation = EvaluationRepository(db).create("held_out", 5, True)
    assert len(evaluation.claims) == 5
    assert all(
        claim.copy_claim_id.startswith(evaluation.evaluation_id)
        for claim in evaluation.claims
    )
    assert db.fetch_one("SELECT COUNT(*) AS n FROM claims")["n"] == 31  # type: ignore[index]
    db.close()


def test_scoreboard_metrics_follow_hand_worked_rules() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    repository = EvaluationRepository(db)
    evaluation = repository.create("held_out", 5, True)
    first = evaluation.claims[0]
    repository.record_result(
        evaluation.evaluation_id,
        first.copy_claim_id,
        first.handler_decision.value,
        first.handler_payout + 2,
        "wrong amount",
        "decided",
        cost=0.25,
        duration_seconds=2,
    )
    result = repository.complete(evaluation.evaluation_id)
    metrics = result.metrics
    assert metrics.accuracy is not None
    assert metrics.decision_accuracy is not None
    assert metrics.mistake_cost is not None
    assert metrics.accuracy < 1
    assert metrics.decision_accuracy <= 1
    assert metrics.mistake_cost >= 2
    assert result.metrics.model_cost_per_claim == 0.05
    db.close()


def test_evaluation_routes_create_and_list_without_queue_mutation(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invocation, "invoke_agent", lambda _: {"accepted": True})
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=str(tmp_path / "eval.db"),
        backend_url="http://testserver",
        log_level="WARNING",
        allow_sqlite=True,
        api_key="test-agent-key",
    )
    with TestClient(
        create_app(settings), headers={"X-API-Key": "test-agent-key"}
    ) as client:
        before = client.get("/api/claims").json()
        response = client.post(
            "/api/evaluations/run",
            json={"set_label": "held_out", "tiny": True, "concurrency": 5},
        )
        assert response.status_code == 200
        evaluation = client.get(
            f"/api/evaluations/{response.json()['evaluation_id']}"
        ).json()
        assert len(evaluation["claims"]) == 5
        after = client.get("/api/claims").json()
        assert len(after) == len(before)
        assert [claim["claim_id"] for claim in after] == [
            claim["claim_id"] for claim in before
        ]


def test_stopping_a_running_evaluation_halts_it_without_scores() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    repository = EvaluationRepository(db)
    evaluation = repository.create("held_out", 5, True)
    repository.start(evaluation.evaluation_id)

    stopped = repository.stop(evaluation.evaluation_id, "Stopped by a handler")

    assert stopped.status == "stopped"
    assert stopped.metrics.accuracy is None
    db.close()


def test_stopping_an_already_stopped_evaluation_is_idempotent() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    repository = EvaluationRepository(db)
    evaluation = repository.create("held_out", 5, True)
    repository.start(evaluation.evaluation_id)
    repository.stop(evaluation.evaluation_id, "Interrupted by a restart")

    stopped_again = repository.stop(evaluation.evaluation_id, "Stopped by a handler")

    assert stopped_again.status == "stopped"


def test_stopping_a_completed_evaluation_is_refused() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    repository = EvaluationRepository(db)
    evaluation = repository.create("held_out", 5, True)
    repository.start(evaluation.evaluation_id)
    repository.complete(evaluation.evaluation_id)

    with pytest.raises(WorkflowError):
        repository.stop(evaluation.evaluation_id, "Too late")
    db.close()


def test_completing_an_evaluation_stopped_mid_run_does_not_overwrite_the_stop() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    repository = EvaluationRepository(db)
    evaluation = repository.create("held_out", 5, True)
    repository.start(evaluation.evaluation_id)
    repository.stop(evaluation.evaluation_id, "Stopped by a handler")

    result = repository.complete(evaluation.evaluation_id)

    assert result.status == "stopped"
    db.close()

import pytest

from backend.configuration import ConfigurationRepository
from backend.database import Database
from backend.improvement import ImprovementRepository
from backend.seed import seed
from backend.settings import DATA_DIR


def _repositories() -> tuple[Database, ImprovementRepository, ConfigurationRepository]:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    configuration = ConfigurationRepository(db)
    return db, ImprovementRepository(db, configuration), configuration


def _evaluation(
    db: Database, round_id: str, version: int, set_label: str, accuracy: float
) -> None:
    db.execute(
        "INSERT INTO evaluations (evaluation_id, set_label, concurrency, model, "
        "reasoning_effort, status, created_at, configuration_version, round_id, "
        "tiny, accuracy, average_grade, model_cost_per_claim, time_per_claim) "
        "VALUES (?, ?, 1, 'm', 'low', 'completed', 'now', ?, ?, 0, ?, 2.0, 1.0, 10)",
        (f"E-{version}-{set_label}", set_label, version, round_id, accuracy),
    )


def test_approved_change_is_kept_when_scores_improve() -> None:
    db, improvement, configuration = _repositories()
    round_record = improvement.start("Accuracy is low", "H-1")
    proposal = improvement.propose_configuration(
        round_record.round_id,
        "Be precise.",
        "openai/gpt-6-luna",
        "low",
        "Tighter wording",
        "Fewer misses",
    )
    improvement.decide_proposal(proposal.proposal_id, "H-1", True, "Fine")
    tried = improvement.get(round_record.round_id)
    assert tried.status == "evaluating"
    assert tried.tried_version == 2
    assert configuration.current_configuration().version == 1
    for set_label in ("evaluation", "held_out"):
        _evaluation(db, round_record.round_id, 1, set_label, 0.7)
        _evaluation(db, round_record.round_id, 2, set_label, 0.9)
    done = improvement.conclude(round_record.round_id)
    assert done.verdict == "kept"
    assert configuration.current_configuration().version == 2
    assert done.cost == 0


def test_change_without_scores_is_rolled_back() -> None:
    _, improvement, configuration = _repositories()
    round_record = improvement.start("Try", "H-1")
    proposal = improvement.propose_configuration(
        round_record.round_id, "x", "openai/gpt-6-luna", "low", "s", "r"
    )
    improvement.decide_proposal(proposal.proposal_id, "H-1", True, "ok")
    done = improvement.conclude(round_record.round_id)
    assert done.verdict == "rolled_back"
    assert configuration.current_configuration().version == 1


def test_disallowed_model_is_refused_and_recipe_is_versioned() -> None:
    _, improvement, configuration = _repositories()
    round_record = improvement.start("Try", "H-1")
    with pytest.raises(ValueError, match="not an allowed model"):
        improvement.propose_configuration(
            round_record.round_id, "x", "other/model", "low", "s", "r"
        )
    proposal = improvement.propose_recipe(
        round_record.round_id, "New recipe", "Clearer", "Because"
    )
    improvement.decide_proposal(proposal.proposal_id, "H-1", True, "ok")
    assert configuration.current_recipe().version == 2
    assert improvement.finish(round_record.round_id).status == "finished"


def test_round_snapshots_the_full_recipe_content_at_start() -> None:
    _, improvement, configuration = _repositories()
    round_record = improvement.start("Try", "H-1")
    current_recipe = configuration.current_recipe()
    assert round_record.recipe_version == current_recipe.version
    assert round_record.recipe_snapshot == current_recipe.recipe
    # Changing the recipe afterwards must not rewrite the round's snapshot.
    proposal = improvement.propose_recipe(
        round_record.round_id, "A totally different recipe", "Clearer", "Because"
    )
    improvement.decide_proposal(proposal.proposal_id, "H-1", True, "ok")
    reloaded = improvement.get(round_record.round_id)
    assert reloaded.recipe_snapshot == current_recipe.recipe
    assert reloaded.recipe_snapshot != configuration.current_recipe().recipe


def test_evaluation_is_refused_when_the_budget_cannot_pay(monkeypatch) -> None:
    monkeypatch.delenv("MODEL_NAME", raising=False)
    db, improvement, _ = _repositories()
    round_record = improvement.start("Try", "H-1")
    db.execute(
        "UPDATE improvement_rounds SET cost = 0.47 WHERE round_id = ?",
        (round_record.round_id,),
    )
    with pytest.raises(ValueError, match="budget is left"):
        improvement.create_evaluation(round_record.round_id, "held_out", False, 5, 1)
    created = improvement.create_evaluation(
        round_record.round_id, "held_out", True, 5, 1
    )
    assert created.round_id == round_record.round_id
    assert created.tiny


def test_round_cost_sums_improver_evaluation_and_judge_spend() -> None:
    """The round-stop condition must see total spend, not improver cost alone."""
    db, improvement, _ = _repositories()
    round_record = improvement.start("Try", "H-1")
    budget = round_record.settings_snapshot.round_budget
    improver_only_cost = budget * 0.4
    db.execute(
        "UPDATE improvement_rounds SET cost = ? WHERE round_id = ?",
        (improver_only_cost, round_record.round_id),
    )
    # Below budget when only the improver's own cost is counted.
    assert improvement.get(round_record.round_id).cost == pytest.approx(
        improver_only_cost
    )
    db.execute(
        "INSERT INTO evaluations (evaluation_id, set_label, concurrency, model, "
        "reasoning_effort, status, created_at, configuration_version, round_id, "
        "tiny) VALUES ('EVAL-X', 'held_out', 1, 'm', 'low', 'completed', 'now', "
        "1, ?, 0)",
        (round_record.round_id,),
    )
    db.execute(
        "INSERT INTO evaluation_claims "
        "(evaluation_id, copy_claim_id, source_claim_id, cost, judge_cost) "
        "VALUES ('EVAL-X', 'CLM-1001', 'CLM-1001', ?, ?)",
        (budget * 0.35, budget * 0.35),
    )
    total = improvement.get(round_record.round_id).cost
    assert total == pytest.approx(improver_only_cost + budget * 0.7)


def test_unexpected_round_failure_is_terminal_and_visible() -> None:
    _, improvement, _ = _repositories()
    round_record = improvement.start("Try", "H-1")

    failed = improvement.fail(round_record.round_id, "The model timed out")

    assert failed.status == "error"
    assert failed.error_reason == "The model timed out"
    assert improvement.current() is None

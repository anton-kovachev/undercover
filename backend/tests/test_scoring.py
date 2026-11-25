from backend.configuration import DEFAULT_SETTINGS
from backend.scoring import compare, keep_or_roll_back

S = DEFAULT_SETTINGS


def _scores(accuracy: float, grade: float, cost: float, time: float) -> dict:
    measures = {"accuracy": accuracy, "grade": grade, "cost": cost, "time": time}
    return {"evaluation": dict(measures), "held_out": dict(measures)}


def test_accuracy_uses_points_and_cost_uses_fractions() -> None:
    assert compare(0.70, 0.85, "accuracy", S) == "better"
    assert compare(0.70, 0.75, "accuracy", S) == "same"
    assert compare(0.70, 0.55, "accuracy", S) == "worse"
    assert compare(1.0, 0.8, "cost", S) == "better"
    assert compare(1.0, 1.1, "cost", S) == "same"
    assert compare(1.0, 2.5, "cost", S) == "worse"
    assert compare(10, 13, "time", S) == "worse"


def test_keep_needs_something_better_and_nothing_worse() -> None:
    before = _scores(0.7, 1.5, 1.0, 10)
    kept, why = keep_or_roll_back(before, _scores(0.9, 1.5, 1.0, 10), S)
    assert kept == "kept"
    assert "accuracy" in why
    assert keep_or_roll_back(before, before, S)[0] == "rolled_back"
    worse = _scores(0.9, 1.5, 3.0, 10)
    verdict, why = keep_or_roll_back(before, worse, S)
    assert verdict == "rolled_back"
    assert "cost" in why


def test_missing_scores_and_missed_objectives_roll_back() -> None:
    before = _scores(0.7, 1.5, 1.0, 10)
    partial = {"evaluation": before["evaluation"]}
    assert "Missing" in keep_or_roll_back(before, partial, S)[1]
    low = _scores(0.5, 1.5, 0.5, 5)
    assert "objective" in keep_or_roll_back(_scores(0.5, 1.5, 1.0, 10), low, S)[1]

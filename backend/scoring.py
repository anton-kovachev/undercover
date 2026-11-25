"""The keep-or-roll-back rule and the scores of a configuration version."""

from statistics import mean
from typing import Literal

from backend.database import Database
from backend.models import PlatformSettings

Measure = Literal["accuracy", "grade", "cost", "time"]
MEASURES: tuple[Measure, ...] = ("accuracy", "grade", "cost", "time")
SETS = ("evaluation", "held_out")
_COLUMNS: dict[Measure, str] = {
    "accuracy": "accuracy",
    "grade": "average_grade",
    "cost": "model_cost_per_claim",
    "time": "time_per_claim",
}


def version_scores(db: Database, version: int) -> dict[str, dict[str, float]]:
    """Average the whole-set evaluations a round ran for one version, per set."""
    scores: dict[str, dict[str, float]] = {}
    for set_label in SETS:
        rows = db.fetch_all(
            "SELECT accuracy, average_grade, model_cost_per_claim, time_per_claim "
            "FROM evaluations WHERE configuration_version = ? AND set_label = ? "
            "AND tiny = 0 AND round_id IS NOT NULL AND status = 'completed'",
            (version, set_label),
        )
        if not rows:
            continue
        measures: dict[str, float] = {}
        for measure, column in _COLUMNS.items():
            values = [float(row[column]) for row in rows if row[column] is not None]
            if values:
                measures[measure] = mean(values)
        scores[set_label] = measures
    return scores


_HEADLINE = {
    "accuracy": "accuracy",
    "grade": "average_grade",
    "cost": "cost_per_claim",
    "time": "time_per_claim",
}


def headline(scores: dict[str, dict[str, float]]) -> dict[str, float]:
    """Show the held-out measures under the names the dashboard charts use."""
    held_out = scores.get("held_out", {})
    return {_HEADLINE[key]: value for key, value in held_out.items()}


def _limits(settings: PlatformSettings, measure: Measure) -> tuple[float, float, bool]:
    """Return noise, tolerance and whether the change is a fraction of the old value."""
    noise = getattr(settings, f"{measure}_noise")
    tolerance = getattr(settings, f"{measure}_tolerance")
    return float(noise), float(tolerance), measure in {"cost", "time"}


def compare(
    old: float, new: float, measure: Measure, settings: PlatformSettings
) -> Literal["better", "same", "worse"]:
    """Judge one measure; accuracy and grade by points, cost and time by fraction."""
    noise, tolerance, relative = _limits(settings, measure)
    if relative:
        better_when = new < old * (1 - noise)
        worse_when = new > old * (1 + tolerance)
    elif measure in {"accuracy", "grade"}:
        better_when = new > old + noise
        worse_when = new < old - tolerance
    else:
        raise ValueError(f"Unknown measure {measure}")
    if better_when:
        return "better"
    return "worse" if worse_when else "same"


def _classify(
    old: float | None,
    new: float | None,
    measure: Measure,
    settings: PlatformSettings,
) -> str:
    """Return missing, miss, better, worse or same for one measure."""
    if new is None or old is None:
        return "missing"
    if measure == "accuracy" and new < settings.minimum_accuracy:
        return "miss"
    if measure == "grade" and new < settings.minimum_grade:
        return "miss"
    return compare(old, new, measure, settings)


_REASONS = (
    ("missing", "Missing scores: "),
    ("miss", "Below the objective: "),
    ("worse", "Worse than before: "),
)


def keep_or_roll_back(
    before: dict[str, dict[str, float]],
    after: dict[str, dict[str, float]],
    settings: PlatformSettings,
) -> tuple[Literal["kept", "rolled_back"], str]:
    """Apply the rule: no objective missed, nothing worse, something better."""
    found: dict[str, list[str]] = {}
    for set_label in SETS:
        for measure in MEASURES:
            outcome = _classify(
                before.get(set_label, {}).get(measure),
                after.get(set_label, {}).get(measure),
                measure,
                settings,
            )
            found.setdefault(outcome, []).append(f"{set_label} {measure}")
    for outcome, text in _REASONS:
        if found.get(outcome):
            return "rolled_back", text + ", ".join(found[outcome])
    if not found.get("better"):
        return "rolled_back", "Nothing was clearly better"
    return "kept", "Better: " + ", ".join(found["better"])

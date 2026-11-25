import ast
import json
import runpy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest


@pytest.mark.parametrize("category", ["timing", "none"])
def test_line_item_judge_uses_its_own_rubric_and_preserves_category(
    category: str, tmp_path: Path
) -> None:
    notebook_path = Path(__file__).resolve().parents[2] / "labs/week2day5.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    sources = ["".join(cell["source"]) for cell in notebook["cells"]]
    item_source = next(s for s in sources if "LINE_ITEM_POLICY_RUBRIC = {" in s)
    claim_source = next(s for s in sources if 'RUBRIC = {\n    "F": "different' in s)
    score_source = next(s for s in sources if s.startswith("def score_table("))
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            answers={
                "grade": SimpleNamespace(score=0.0, probabilities={"0": 1.0}),
                "same_grounds": SimpleNamespace(noul=0.5),
                "same_section": SimpleNamespace(noul=0.5),
                "policy_mismatch": SimpleNamespace(
                    choice=category, probabilities={category: 1.0}, confidence=1.0
                ),
            },
            usage=SimpleNamespace(cost=0.01),
        )

    client = SimpleNamespace(
        alpha=SimpleNamespace(decisions=SimpleNamespace(create=create))
    )
    expected = {
        "decision": "decline",
        "payout": 0.0,
        "reason": "The waiting period was not met.",
        "reference": "Section 3",
        "reasons_per_line_item": [
            {"description": "Meal", "outcome": "not_covered", "reason": "Too early"}
        ],
    }
    namespace: dict[str, Any] = {
        "Any": Any,
        "json": json,
        "pd": pd,
        "OpenRouter": lambda **kwargs: client,
        "openrouter_api_key": "test",
        "LineItemReason": SimpleNamespace,
        "policy_wording": "Trip delay has a waiting period.",
        "labels": {"CLM-test": expected},
        "is_right": lambda *_: True,
        "mistake_cost": lambda *_: 0,
    }
    score_function = ast.parse(score_source).body[0]
    extracted = tmp_path / "notebook_cells.py"
    extracted.write_text(
        f"{item_source}\n{claim_source}\n{ast.unparse(score_function)}\n",
        encoding="utf-8",
    )
    namespace = runpy.run_path(str(extracted), init_globals=namespace)

    now = datetime.now()
    line_item = SimpleNamespace(
        description="Meal",
        model_dump_json=lambda: '{"description":"Meal","outcome":"covered"}',
        model_dump=lambda **_: {"description": "Meal", "outcome": "covered"},
    )
    table = namespace["score_table"](
        [
            {
                "claim_id": "CLM-test",
                "decision": "approve",
                "payout": 10.0,
                "rationale": "Covered",
                "cost": 0.0,
                "started": now,
                "finished": now,
                "reasons_per_line_item": [line_item],
            }
        ]
    )
    item = table.iloc[0]["line_item_judgments"][0]
    assert item["description"] == "Meal"
    assert item["letter"] == "F"
    assert item["policy_mismatch"] == category
    assert item["policy_mismatch_confidence"] == 1.0
    assert calls[0]["questions"] is namespace["LINE_ITEM_JUDGE_QUESTIONS"]
    assert calls[0]["questions"]["policy_mismatch"]["type"] == "choice"
    assert calls[0]["state"]["policy_wording"] == namespace["policy_wording"]
    assert calls[1]["questions"] is namespace["JUDGE_QUESTIONS"]


def test_policy_mismatch_counts_per_claim_and_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notebook_path = Path(__file__).resolve().parents[2] / "labs/week2day5.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    sources = ["".join(cell["source"]) for cell in notebook["cells"]]
    item_source = next(s for s in sources if "LINE_ITEM_POLICY_RUBRIC = {" in s)
    score_source = next(s for s in sources if s.startswith("def score_table("))
    rubric_assignment = next(
        node
        for node in ast.parse(item_source).body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "LINE_ITEM_POLICY_RUBRIC"
            for target in node.targets
        )
    )
    rubric = ast.literal_eval(rubric_assignment.value)
    labels = {
        "CLM-1": {
            "decision": "decline",
            "payout": 0.0,
            "reasons_per_line_item": [
                {"description": name} for name in ("Hotel", "Meal", "Taxi")
            ],
        },
        "CLM-2": {
            "decision": "approve",
            "payout": 50.0,
            "reasons_per_line_item": [{"description": "Shirt"}],
        },
        "CLM-3": {
            "decision": "refer",
            "payout": 0.0,
            "reasons_per_line_item": [{"description": "Bag"}],
        },
    }

    def judge_line_item(
        item: SimpleNamespace, expected: dict[str, Any]
    ) -> dict[str, str]:
        return {"policy_mismatch": "none" if item.description == "Shirt" else "timing"}

    namespace: dict[str, Any] = {
        "pd": pd,
        "labels": labels,
        "LINE_ITEM_POLICY_RUBRIC": rubric,
        "judge_line_item": judge_line_item,
        "judge": lambda *_: {"grade": 2.0},
        "is_right": lambda *_: True,
        "mistake_cost": lambda *_: 0,
    }
    extracted = tmp_path / "scoring.py"
    extracted.write_text(score_source, encoding="utf-8")
    namespace = runpy.run_path(str(extracted), init_globals=namespace)
    now = datetime.now()

    def answer(claim_id: str, descriptions: list[str] | None) -> dict[str, Any]:
        return {
            "claim_id": claim_id,
            "decision": labels[claim_id]["decision"],
            "payout": labels[claim_id]["payout"],
            "rationale": "Decision rationale",
            "cost": 0.0,
            "started": now,
            "finished": now,
            "reasons_per_line_item": (
                [
                    SimpleNamespace(
                        description=name,
                        model_dump=lambda name=name, **_: {"description": name},
                    )
                    for name in descriptions
                ]
                if descriptions is not None
                else None
            ),
        }

    table = namespace["score_table"](
        [
            answer("CLM-1", ["Hotel", "Meal", "Hotel", "Unknown"]),
            answer("CLM-2", ["Shirt"]),
            answer("CLM-3", None),
        ]
    )
    first = table.set_index("claim_id").loc["CLM-1"]
    assert first["policy_mismatch_timing"] == 2
    assert first["policy_mismatch_none"] == 0
    assert first["line_items_expected"] == 3
    assert first["line_items_judged"] == 2
    scores = namespace["run_scores"](table)
    assert scores["policy_mismatch_timing"] == 2
    assert scores["policy_mismatch_none"] == 1
    assert scores["policy_mismatch_exclusion"] == 0
    assert scores["line_items_expected"] == 5
    assert scores["line_items_judged"] == 3
    assert scores["line_items_missing"] == 2
    assert scores["line_items_missing_pct"] == 40
    assert scores["policy_mismatch_timing_pct"] == pytest.approx(200 / 3)
    assert scores["policy_mismatch_exclusion_pct"] == 0
    assert "policy_mismatch_none_pct" not in scores
    assert type(scores["policy_mismatch_timing"]) is int
    assert json.loads(json.dumps(scores))["policy_mismatch_timing"] == 2
    assert first["unjudged_line_items"] == [{"description": "Taxi"}]
    output = capsys.readouterr().out
    assert "Unmatched line item for claim_id CLM-1: Unknown" in output
    assert "Unmatched line item for claim_id CLM-1: Hotel" in output
    assert "No reasons provided for claim_id CLM-3" in output

    empty = table.copy()
    empty["line_items_expected"] = 0
    empty["line_items_judged"] = 0
    empty_scores = namespace["run_scores"](empty)
    assert empty_scores["line_items_missing_pct"] is None
    assert empty_scores["policy_mismatch_timing_pct"] is None


def test_improver_receives_metrics_and_enforces_thresholds(tmp_path: Path) -> None:
    notebook_path = Path(__file__).resolve().parents[2] / "labs/week2day5.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    sources = ["".join(cell["source"]) for cell in notebook["cells"]]
    item_source = next(s for s in sources if "LINE_ITEM_POLICY_RUBRIC = {" in s)
    assignment = next(
        node
        for node in ast.parse(item_source).body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "LINE_ITEM_POLICY_RUBRIC"
            for target in node.targets
        )
    )
    rubric = ast.literal_eval(assignment.value)
    config = next(s for s in sources if s.startswith("POLICY_MISMATCH_METRICS ="))
    comparison = next(s for s in sources if s.startswith("def compare("))
    helpers = next(s for s in sources if s.startswith("rounds = []"))
    report_source = next(s for s in sources if s.startswith("@tool\ndef read_results"))
    baseline = {
        "accuracy": 0.8,
        "grade": 2.0,
        "cost_per_claim": 0.1,
        "seconds_per_claim": 5.0,
        "line_items_missing_pct": 10.0,
        **{
            f"policy_mismatch_{category}_pct": 20.0
            for category in rubric
            if category != "none"
        },
    }
    counts = {f"policy_mismatch_{category}": 0 for category in rubric}
    counts["policy_mismatch_timing"] = 1
    item = {
        "description": "Meal",
        "policy_mismatch": "timing",
        "agent_item": {"reason": "Covered"},
        "handler_item": {"reason": "Waiting period"},
    }
    table = pd.DataFrame(
        [
            {
                "claim_id": "CLM-test",
                "right": True,
                "grade": 2.0,
                "letter": "B",
                "agent": "approve",
                "agent_payout": 10.0,
                "rationale": "Covered",
                "line_item_judgments": [item],
                "unjudged_line_items": [{"description": "Taxi"}],
                "line_items_expected": 2,
                "line_items_judged": 1,
                **counts,
            }
        ]
    )
    namespace: dict[str, Any] = {
        "pd": pd,
        "json": json,
        "tool": lambda fn: fn,
        "LINE_ITEM_POLICY_RUBRIC": rubric,
        "scoreboard": [
            {"version": 1, "set": set_name, **baseline}
            for set_name in ("evaluation", "held-out")
        ],
        "tables": {(1, "evaluation"): table},
        "labels": {
            "CLM-test": {
                "decision": "decline",
                "payout": 0.0,
                "reason": "Waiting period",
                "reference": "Section 3",
            }
        },
        "claims": {"CLM-test": {"summary": "Delay"}},
        "versions": [{"version": 1}],
        "current": 1,
        "SETS": {"evaluation": [], "held-out": []},
        "spent": 0.0,
    }
    extracted = tmp_path / "improver_cells.py"
    extracted.write_text(
        "\n".join((config, comparison, helpers, report_source)), encoding="utf-8"
    )
    namespace = runpy.run_path(str(extracted), init_globals=namespace)
    report = json.loads(namespace["read_results"]())
    assert report["scores"]["evaluation"]["policy_mismatch_timing_pct"] == 20
    assert report["scores"]["held-out"]["line_items_missing_pct"] == 10
    assert report["evaluation_set"]["line_item_issues"][0]["line_item_judgments"] == [
        item
    ]
    assert report["evaluation_set"]["line_item_issues"][0]["unjudged_line_items"] == [
        {"description": "Taxi"}
    ]
    assert "evaluation_set" not in report["scores"]["held-out"]
    assert namespace["OBJECTIVES"]["policy_mismatch_timing_pct"] == 30
    assert namespace["OBJECTIVES"]["line_items_missing_pct"] == 15
    assert namespace["NOISE"]["policy_mismatch_timing_pct"] == 3
    assert namespace["NOISE"]["line_items_missing_pct"] == 5

    assert_promotion_rules(namespace, baseline)
    namespace["scoreboard"].append(
        {
            "version": 1,
            "set": "held-out",
            **baseline,
            "policy_mismatch_timing_pct": None,
        }
    )
    report = json.loads(namespace["read_results"]())
    assert report["scores"]["held-out"]["policy_mismatch_timing_pct"] is None


def test_evaluation_response_serializes_existing_numpy_scores(tmp_path: Path) -> None:
    notebook_path = Path(__file__).resolve().parents[2] / "labs/week2day5.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    sources = ["".join(cell["source"]) for cell in notebook["cells"]]
    helpers = next(s for s in sources if s.startswith("rounds = []"))
    evaluation = next(s for s in sources if s.startswith("@tool\ndef run_evaluation"))
    scoreboard: list[dict[str, Any]] = [
        {"version": 1, "set": "held-out", "accuracy": 0.8, "cost_per_claim": 0.1}
    ]

    def evaluate(config: dict[str, Any], set_name: str) -> None:
        scoreboard.append(
            {
                "version": config["version"],
                "set": set_name,
                "accuracy": 0.9,
                "cost_per_claim": 0.1,
                "policy_mismatch_timing": np.int64(2),
                "cost_of_mistakes": np.int64(30),
                "line_items_missing_pct": np.float32(12.5),
            }
        )

    namespace: dict[str, Any] = {
        "pd": pd,
        "json": json,
        "tool": lambda fn: fn,
        "scoreboard": scoreboard,
        "versions": [
            {"version": 1},
            {
                "version": 2,
                "model": "test",
                "reasoning_effort": "low",
                "reason": "test",
            },
        ],
        "recipes": ["test"],
        "current": 1,
        "SETS": {"held-out": [1]},
        "spent": 0.0,
        "BUDGET": 10.0,
        "evaluate": evaluate,
        "keep_or_roll_back": lambda *_: (True, "improved"),
    }
    extracted = tmp_path / "evaluation_cells.py"
    extracted.write_text(f"{helpers}\n{evaluation}", encoding="utf-8")
    namespace = runpy.run_path(str(extracted), init_globals=namespace)
    response = namespace["run_evaluation"]()
    scores = json.loads(response.split("\n", 1)[1])
    assert scores["evaluation_after"]["policy_mismatch_timing"] == 2
    assert type(scores["evaluation_after"]["policy_mismatch_timing"]) is int
    assert scores["evaluation_after"]["cost_of_mistakes"] == 30
    assert scores["evaluation_after"]["line_items_missing_pct"] == 12.5
    assert len(namespace["rounds"]) == 1
    assert namespace["run_evaluation"]() == (
        "There's no new version to evaluate. Propose a change first."
    )
    assert len(scoreboard) == 4


def test_show_rounds_compares_line_item_scores(tmp_path: Path) -> None:
    notebook_path = Path(__file__).resolve().parents[2] / "labs/week2day5.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    sources = ["".join(cell["source"]) for cell in notebook["cells"]]
    source = next(s for s in sources if s.startswith("def show_rounds():"))
    function = ast.parse(source).body[0]
    extracted = tmp_path / "show_rounds.py"
    extracted.write_text(ast.unparse(function), encoding="utf-8")
    before = {
        "accuracy": 0.8,
        "grade": 2.0,
        "line_items_expected": 10,
        "line_items_judged": 7,
        "line_items_missing": 3,
        "line_items_missing_pct": 30.0,
        "policy_mismatch_timing_pct": 14.285,
        "policy_mismatch_exclusion_pct": None,
    }
    after = {
        **before,
        "line_items_judged": 9,
        "line_items_missing": 1,
        "line_items_missing_pct": 10.0,
        "policy_mismatch_timing_pct": 11.11,
        "policy_mismatch_exclusion_pct": 0.0,
    }
    round_info = {
        "round": 1,
        "recipe_version": 1,
        "version": 2,
        "model": "test",
        "reasoning_effort": "low",
        "kept": True,
        "why": "improved",
    }
    namespace = runpy.run_path(
        str(extracted),
        init_globals={
            "pd": pd,
            "rounds": [
                {**round_info, "held_out_before": before, "held_out_after": after},
                {
                    **round_info,
                    "round": 2,
                    "held_out_before": {"accuracy": 0.8, "grade": 2.0},
                    "held_out_after": {"accuracy": 0.8, "grade": 2.0},
                },
            ],
            "POLICY_MISMATCH_METRICS": [
                "policy_mismatch_timing_pct",
                "policy_mismatch_exclusion_pct",
            ],
        },
    )
    table = namespace["show_rounds"]()
    first = table.iloc[0]
    assert first["line_items_expected_before"] == 10
    assert first["line_items_judged_before"] == 7
    assert first["line_items_judged_after"] == 9
    assert first["line_items_missing_before"] == 3
    assert first["line_items_missing_after"] == 1
    assert first["line_items_missing_pct_before"] == 30
    assert first["line_items_missing_pct_after"] == 10
    assert first["policy_mismatch_timing_pct_before"] == 14.28
    assert first["policy_mismatch_timing_pct_after"] == 11.11
    assert pd.isna(first["policy_mismatch_exclusion_pct_before"])
    assert first["policy_mismatch_exclusion_pct_after"] == 0
    assert pd.isna(table.iloc[1]["line_items_missing_before"])
    assert first["kept"]


def assert_promotion_rules(namespace: dict[str, Any], baseline: dict[str, Any]) -> None:
    improved = {**baseline, "policy_mismatch_timing_pct": 16.0}
    assert namespace["keep_or_roll_back"](improved, baseline)[0]
    at_noise = {**baseline, "policy_mismatch_timing_pct": 17.0}
    assert not namespace["keep_or_roll_back"](at_noise, baseline)[0]
    too_high = {**improved, "policy_mismatch_exclusion_pct": 31.0}
    kept, reason = namespace["keep_or_roll_back"](too_high, baseline)
    assert not kept
    assert "missed the objectives" in reason
    missing_too_high = {**improved, "line_items_missing_pct": 15.01}
    kept, reason = namespace["keep_or_roll_back"](missing_too_high, baseline)
    assert not kept
    assert "missed the objectives" in reason
    regression = {**improved, "line_items_missing_pct": 12.01}
    assert not namespace["keep_or_roll_back"](regression, baseline)[0]
    missing = {**improved, "policy_mismatch_timing_pct": None}
    kept, reason = namespace["keep_or_roll_back"](missing, baseline)
    assert not kept
    assert "scores unavailable" in reason
    improved_missing = {**baseline, "line_items_missing_pct": 4.0}
    assert namespace["keep_or_roll_back"](improved_missing, baseline)[0]

"""Isolated evaluation copies and scoreboard calculations."""

import json
import logging
import os
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from typing import Any

from backend.claims import now
from backend.database import Database, Record
from backend.judge import JudgeResult, judge_explanation
from backend.models import (
    DecisionType,
    Evaluation,
    EvaluationClaim,
    EvaluationMetric,
    EvaluationStatus,
)
from backend.work_coordination import WorkCoordinator, WorkLease
from backend.workflow import CONFLICT, WorkflowError

logger = logging.getLogger(__name__)


def _decision(value: object | None) -> DecisionType | None:
    """Convert a stored decision to its public enum."""
    return DecisionType(str(value)) if value is not None else None


def _normalise_set(set_label: str, tiny: bool) -> tuple[str, bool]:
    """Map the earlier whole and tiny labels onto the two labelled sets."""
    if set_label == "whole":
        return "evaluation", False
    if set_label == "tiny":
        return "held_out", True
    return set_label, tiny


class EvaluationRepository:
    """Persist evaluation sets, isolated copies and scoreboard measures."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._judge = judge_explanation

    def seed_set(
        self,
        set_label: str,
        decisions: list[Record],
        claims: dict[str, Record],
    ) -> None:
        """Store answer keys and held-out claim payloads idempotently."""
        for decision in decisions:
            source = claims.get(str(decision["claim_id"]))
            self._db.execute(
                "INSERT INTO evaluation_sets "
                "(set_label, source_claim_id, source_claim, handler_decision, "
                "handler_payout, handler_reason, handler_reference, tiny) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(set_label, source_claim_id) DO UPDATE SET "
                "source_claim = excluded.source_claim, "
                "handler_decision = excluded.handler_decision, "
                "handler_payout = excluded.handler_payout, "
                "handler_reason = excluded.handler_reason, "
                "handler_reference = excluded.handler_reference, "
                "tiny = excluded.tiny",
                (
                    set_label,
                    decision["claim_id"],
                    json.dumps(source) if source else None,
                    decision["decision"],
                    decision["payout"],
                    decision.get("reason", ""),
                    decision.get("reference", ""),
                    bool(decision.get("tiny")),
                ),
            )

    def create(  # noqa: PLR0913, PLR0917
        self,
        set_label: str,
        concurrency: int,
        tiny: bool = False,
        configuration_version: int | None = None,
        round_id: str | None = None,
        evaluation_id: str | None = None,
    ) -> Evaluation:
        """Create isolated copies for a labelled set, whole or just its tiny claims."""
        set_label, tiny = _normalise_set(set_label, tiny)
        rows = self._db.fetch_all(
            "SELECT * FROM evaluation_sets WHERE set_label = ? "
            "AND (? = 0 OR tiny) ORDER BY source_claim_id",
            (set_label, int(tiny)),
        )
        if not rows:
            raise ValueError(f"Evaluation set {set_label!r} is empty")
        evaluation_id = evaluation_id or f"EVAL-{uuid.uuid4().hex[:8].upper()}"
        timestamp = now()
        configured_model = os.getenv("MODEL_NAME")
        configuration = (
            self._db.fetch_one(
                "SELECT version, model, reasoning_effort FROM agent_configurations "
                "WHERE is_current = ?",
                (True,),
            )
            if configuration_version is None
            else self._db.fetch_one(
                "SELECT version, model, reasoning_effort FROM agent_configurations "
                "WHERE version = ?",
                (configuration_version,),
            )
        )
        if configuration is None:
            raise ValueError("Claim-agent configuration version not found")
        model = configured_model or str(configuration["model"])
        reasoning = (
            "default" if configured_model else str(configuration["reasoning_effort"])
        )
        self._db.execute(
            "INSERT INTO evaluations "
            "(evaluation_id, set_label, concurrency, model, reasoning_effort, "
            "status, created_at, configuration_version, round_id, tiny) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                evaluation_id,
                set_label,
                concurrency,
                model,
                reasoning,
                EvaluationStatus.PLANNED,
                timestamp,
                int(configuration["version"]),
                round_id,
                int(tiny),
            ),
        )
        for row in rows:
            source_id = str(row["source_claim_id"])
            copy_id = f"{evaluation_id}-{source_id}"
            source = json.loads(row["source_claim"]) if row["source_claim"] else None
            if source is None:
                source_row = self._db.fetch_one(
                    "SELECT * FROM claims WHERE claim_id = ?", (source_id,)
                )
                if source_row is None:
                    raise ValueError(f"Source claim {source_id} not found")
                source = dict(source_row)
                source["items"] = json.loads(str(source["items"]))
                source["documents"] = json.loads(str(source["documents"]))
            self._insert_copy(copy_id, source)
            self._db.execute(
                "INSERT INTO evaluation_claims "
                "(evaluation_id, copy_claim_id, source_claim_id) VALUES (?, ?, ?)",
                (evaluation_id, copy_id, source_id),
            )
        return self.get(evaluation_id)

    def start(self, evaluation_id: str) -> Evaluation:
        """Mark an evaluation as running."""
        timestamp = now()
        row = self._db.fetch_one(
            "UPDATE evaluations SET status = ?, started_at = ? "
            "WHERE evaluation_id = ? AND status = ? RETURNING evaluation_id",
            (
                EvaluationStatus.RUNNING,
                timestamp,
                evaluation_id,
                EvaluationStatus.PLANNED,
            ),
        )
        if row is None and self.get(evaluation_id).status != EvaluationStatus.RUNNING:
            raise WorkflowError(CONFLICT, f"Evaluation {evaluation_id} is not eligible")
        return self.get(evaluation_id)

    def record_result(  # noqa: PLR0913, PLR0917
        self,
        evaluation_id: str,
        copy_claim_id: str,
        decision: str | None,
        payout: float | None,
        reason: str | None,
        status: str,
        cost: float = 0,
        duration_seconds: float = 0,
    ) -> None:
        """Persist one isolated claim result, taking cost and time from records."""
        if not cost and not duration_seconds:
            cost, duration_seconds = self._recorded_work(evaluation_id, copy_claim_id)
        answer = self._db.fetch_one(
            "SELECT es.handler_decision, es.handler_payout "
            "FROM evaluation_claims ec JOIN evaluations e "
            "ON e.evaluation_id = ec.evaluation_id "
            "JOIN evaluation_sets es ON es.set_label = e.set_label "
            "AND es.source_claim_id = ec.source_claim_id "
            "WHERE ec.evaluation_id = ? AND ec.copy_claim_id = ?",
            (evaluation_id, copy_claim_id),
        )
        miss = self._miss_classification(
            str(answer["handler_decision"]) if answer else "refer",
            float(answer["handler_payout"]) if answer else 0,
            decision or "refer",
            payout or 0,
        )
        self._db.execute(
            "UPDATE evaluation_claims SET agent_decision = ?, agent_payout = ?, "
            "agent_reason = ?, status = ?, cost = ?, duration_seconds = ?, "
            "miss_classification = ? "
            "WHERE evaluation_id = ? AND copy_claim_id = ?",
            (
                decision,
                payout,
                reason,
                status,
                cost,
                duration_seconds,
                miss,
                evaluation_id,
                copy_claim_id,
            ),
        )

    def _recorded_work(
        self, evaluation_id: str, copy_claim_id: str
    ) -> tuple[float, float]:
        """Sum the model cost and active time recorded for one evaluation claim."""
        usage = self._db.fetch_one(
            "SELECT COALESCE(SUM(cost), 0) AS cost FROM model_usage "
            "WHERE evaluation_id = ? AND claim_id = ?",
            (evaluation_id, copy_claim_id),
        )
        timing = self._db.fetch_one(
            "SELECT COALESCE(SUM(duration_seconds), 0) AS seconds FROM claim_timing "
            "WHERE evaluation_id = ? AND claim_id = ?",
            (evaluation_id, copy_claim_id),
        )
        return (
            float(usage["cost"]) if usage else 0,
            float(timing["seconds"]) if timing else 0,
        )

    def _judge_rows(self, evaluation_id: str) -> list[tuple[Any, JudgeResult | None]]:
        """Grade evaluation claims without holding a database transaction."""
        rows = self._db.fetch_all(
            "SELECT ec.*, es.handler_decision, es.handler_payout, "
            "es.handler_reason, es.handler_reference "
            "FROM evaluation_claims ec JOIN evaluation_sets es "
            "ON es.source_claim_id = ec.source_claim_id "
            "AND es.set_label = (SELECT set_label FROM evaluations "
            "WHERE evaluation_id = ?) WHERE ec.evaluation_id = ?",
            (evaluation_id, evaluation_id),
        )

        def judge_row(row: Any) -> tuple[Any, JudgeResult | None]:
            try:
                return row, self._judge(
                    str(row["handler_decision"]),
                    float(row["handler_payout"]),
                    str(row["handler_reason"]),
                    str(row["handler_reference"]),
                    row["agent_decision"],
                    float(row["agent_payout"])
                    if row["agent_payout"] is not None
                    else None,
                    row["agent_reason"],
                    row["agent_section"],
                )
            except Exception:
                logger.exception("Judge failed for %s", row["copy_claim_id"])
                return row, None

        with ThreadPoolExecutor(max_workers=min(25, max(1, len(rows)))) as pool:
            return list(pool.map(judge_row, rows))

    def _record_grades(
        self, evaluation_id: str, judged_rows: list[tuple[Any, JudgeResult | None]]
    ) -> None:
        for row, result in judged_rows:
            if row["agent_decision"] is None:
                self._db.execute(
                    "UPDATE evaluation_claims SET grade = 0, grade_letter = 'F' "
                    "WHERE evaluation_id = ? AND copy_claim_id = ?",
                    (evaluation_id, row["copy_claim_id"]),
                )
            elif result is not None:
                self._save_judge_result(
                    evaluation_id, str(row["copy_claim_id"]), result
                )

    def judge_claims(self, evaluation_id: str) -> None:
        """Grade decided evaluation claims and persist judge measures."""
        self._record_grades(evaluation_id, self._judge_rows(evaluation_id))

    def complete(
        self, evaluation_id: str, lease: WorkLease | None = None
    ) -> Evaluation:
        """Calculate and persist scoreboard measures for an evaluation."""
        evaluation = self.get(evaluation_id)
        if evaluation.status == EvaluationStatus.STOPPED:
            # A handler's stop request won the race with this run finishing
            # its last claim; leave it stopped rather than scoring it.
            return evaluation
        rows = self._db.fetch_all(
            "SELECT ec.*, es.handler_decision, es.handler_payout "
            "FROM evaluation_claims ec JOIN evaluation_sets es "
            "ON es.set_label = (SELECT set_label FROM evaluations "
            "WHERE evaluation_id = ?) "
            "AND es.source_claim_id = ec.source_claim_id "
            "WHERE ec.evaluation_id = ?",
            (evaluation_id, evaluation_id),
        )
        metrics = self._metrics(rows)
        judged_rows = self._judge_rows(evaluation_id)
        transaction = self._db.transaction() if lease is not None else nullcontext()
        with transaction:
            if lease is not None:
                WorkCoordinator(self._db).require_active(lease)
                if self.get(evaluation_id).status != EvaluationStatus.RUNNING:
                    raise WorkflowError(CONFLICT, "The evaluation is no longer running")
            return self._finish_evaluation(
                evaluation_id, rows, metrics, judged_rows, lease
            )

    def _finish_evaluation(
        self,
        evaluation_id: str,
        rows: list[Any],
        metrics: dict[str, float],
        judged_rows: list[tuple[Any, JudgeResult | None]],
        lease: WorkLease | None,
    ) -> Evaluation:
        self._record_grades(evaluation_id, judged_rows)
        judged = self._db.fetch_all(
            "SELECT grade, judge_cost FROM evaluation_claims "
            "WHERE evaluation_id = ? AND grade IS NOT NULL",
            (evaluation_id,),
        )
        average_grade = (
            sum(float(row["grade"]) for row in judged) / len(judged) if judged else None
        )
        grade_coverage = len(judged) / len(rows) if rows else 0
        judge_cost = sum(float(row["judge_cost"]) for row in judged)
        total = len(rows)
        duration = sum(float(row["duration_seconds"]) for row in rows)
        cost = sum(float(row["cost"]) for row in rows)
        timestamp = now()
        self._db.execute(
            "UPDATE evaluations SET status = ?, completed_at = ?, summary = ?, "
            "decision_accuracy = ?, accuracy = ?, mistake_cost = ?, "
            "straight_through_rate = ?, model_cost_per_claim = ?, time_per_claim = ?, "
            "whole_run_time = ?, average_grade = ?, grade_coverage = ?, judge_cost = ? "
            "WHERE evaluation_id = ? AND status IN ('planned', 'running')",
            (
                EvaluationStatus.COMPLETED,
                timestamp,
                f"Evaluated {total} claims.",
                metrics["decision_accuracy"],
                metrics["accuracy"],
                metrics["mistake_cost"],
                metrics["straight_through_rate"],
                cost / total if total else 0,
                duration / total if total else 0,
                duration,
                average_grade,
                grade_coverage,
                judge_cost,
                evaluation_id,
            ),
        )
        result = self.get(evaluation_id)
        if lease is not None and lease.kind == "evaluation":
            WorkCoordinator(self._db).release(lease)
        return result

    def stop(self, evaluation_id: str, reason: str) -> Evaluation:
        """Mark a running evaluation stopped before it finished; it gets no scores.

        Idempotent so both a handler's request and the agent service's own
        end-of-run report can call this without racing each other.
        """
        evaluation = self.get(evaluation_id)
        if evaluation.status == EvaluationStatus.STOPPED:
            return evaluation
        if evaluation.status == EvaluationStatus.COMPLETED:
            raise WorkflowError(
                CONFLICT, f"Evaluation {evaluation_id} already completed"
            )
        updated = self._db.fetch_one(
            "UPDATE evaluations SET status = ?, completed_at = ?, summary = ? "
            "WHERE evaluation_id = ? AND status IN (?, ?) RETURNING evaluation_id",
            (
                EvaluationStatus.STOPPED,
                now(),
                reason,
                evaluation_id,
                EvaluationStatus.PLANNED,
                EvaluationStatus.RUNNING,
            ),
        )
        if (
            updated is None
            and self.get(evaluation_id).status == EvaluationStatus.COMPLETED
        ):
            raise WorkflowError(
                CONFLICT, f"Evaluation {evaluation_id} already completed"
            )
        return self.get(evaluation_id)

    def list(self) -> list[Evaluation]:
        """List evaluations newest first."""
        rows = self._db.fetch_all(
            "SELECT evaluation_id FROM evaluations ORDER BY created_at DESC"
        )
        return [self.get(str(row["evaluation_id"])) for row in rows]

    def get(self, evaluation_id: str) -> Evaluation:
        """Return one evaluation and its claim comparisons."""
        row = self._db.fetch_one(
            "SELECT * FROM evaluations WHERE evaluation_id = ?", (evaluation_id,)
        )
        if row is None:
            raise ValueError(f"Evaluation {evaluation_id} not found")
        values = dict(row)
        claim_rows = self._db.fetch_all(
            "SELECT ec.*, es.handler_decision, es.handler_payout "
            "FROM evaluation_claims ec JOIN evaluation_sets es "
            "ON es.set_label = ? AND es.source_claim_id = ec.source_claim_id "
            "WHERE ec.evaluation_id = ? ORDER BY ec.source_claim_id",
            (values["set_label"], evaluation_id),
        )
        claims = [
            EvaluationClaim(
                evaluation_id=evaluation_id,
                copy_claim_id=str(claim["copy_claim_id"]),
                source_claim_id=str(claim["source_claim_id"]),
                handler_decision=DecisionType(str(claim["handler_decision"])),
                handler_payout=float(claim["handler_payout"]),
                agent_decision=_decision(claim["agent_decision"]),
                agent_payout=(
                    float(claim["agent_payout"])
                    if claim["agent_payout"] is not None
                    else None
                ),
                agent_reason=claim["agent_reason"],
                status=str(claim["status"]),
                cost=float(claim["cost"]),
                duration_seconds=float(claim["duration_seconds"]),
                miss_classification=claim["miss_classification"],
                agent_section=claim["agent_section"],
                grade=claim["grade"],
                grade_letter=claim["grade_letter"],
                same_grounds=claim["same_grounds"],
                same_section=claim["same_section"],
                judge_cost=float(claim["judge_cost"]),
            )
            for claim in claim_rows
        ]
        metric = EvaluationMetric(
            decision_accuracy=values["decision_accuracy"],
            accuracy=values["accuracy"],
            mistake_cost=values["mistake_cost"],
            straight_through_rate=values["straight_through_rate"],
            model_cost_per_claim=values["model_cost_per_claim"],
            time_per_claim=values["time_per_claim"],
            whole_run_time=values["whole_run_time"],
            average_grade=values["average_grade"],
            grade_coverage=float(values["grade_coverage"]),
            judge_cost=float(values["judge_cost"]),
        )
        return Evaluation(
            evaluation_id=evaluation_id,
            set_label=str(values["set_label"]),
            concurrency=int(values["concurrency"]),
            model=str(values["model"]),
            reasoning_effort=str(values["reasoning_effort"]),
            status=EvaluationStatus(str(values["status"])),
            created_at=str(values["created_at"]),
            started_at=values["started_at"],
            completed_at=values["completed_at"],
            summary=values["summary"],
            metrics=metric,
            claims=claims,
            configuration_version=int(values["configuration_version"]),
            tiny=bool(values["tiny"]),
            round_id=values["round_id"],
        )

    def _insert_copy(self, copy_id: str, source: Record) -> None:
        """Insert a clean claim copy outside the live queue."""
        self._db.execute(
            "INSERT OR IGNORE INTO claims "
            "(claim_id, policy_id, customer_id, claim_type, submitted_on, "
            "incident_date, incident_location, summary, story, items, "
            "amount_claimed, documents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                copy_id,
                source["policy_id"],
                source["customer_id"],
                source["claim_type"],
                source["submitted_on"],
                source["incident_date"],
                source["incident_location"],
                source["summary"],
                source["story"],
                json.dumps(source["items"]),
                source["amount_claimed"],
                json.dumps(source["documents"]),
            ),
        )

    def _save_judge_result(
        self, evaluation_id: str, copy_claim_id: str, result: JudgeResult
    ) -> None:
        """Persist one explanation-judge response."""
        self._db.execute(
            "UPDATE evaluation_claims SET grade = ?, grade_letter = ?, "
            "same_grounds = ?, same_section = ?, judge_cost = ? "
            "WHERE evaluation_id = ? AND copy_claim_id = ?",
            (
                result.score,
                result.letter,
                result.same_grounds,
                result.same_section,
                result.cost,
                evaluation_id,
                copy_claim_id,
            ),
        )

    @staticmethod
    def _metrics(rows: Sequence[Any]) -> dict[str, float]:  # noqa: C901
        """Calculate the scoreboard measures from persisted comparison rows."""
        total = len(rows)
        if not total:
            return {
                "decision_accuracy": 0,
                "accuracy": 0,
                "mistake_cost": 0,
                "straight_through_rate": 0,
            }
        decision_matches = 0
        accurate = 0
        mistake_cost = 0.0
        straight_through = 0
        for row in rows:
            handler = str(row["handler_decision"])
            agent = str(row["agent_decision"] or "refer")
            handler_payout = float(row["handler_payout"])
            agent_payout = float(row["agent_payout"] or 0)
            if agent == handler:
                decision_matches += 1
                if handler != "approve" or abs(agent_payout - handler_payout) <= 1:
                    accurate += 1
            if agent != "refer":
                straight_through += 1
            if agent != handler:
                if handler == "decline" and agent == "approve":
                    mistake_cost += agent_payout
                elif handler == "approve" and agent == "decline":
                    mistake_cost += 1500
                elif agent == "refer":
                    mistake_cost += 50
            elif handler == "approve":
                mistake_cost += abs(agent_payout - handler_payout)
        return {
            "decision_accuracy": decision_matches / total,
            "accuracy": accurate / total,
            "mistake_cost": mistake_cost,
            "straight_through_rate": straight_through / total,
        }

    @staticmethod
    def _miss_classification(  # noqa: PLR0911
        handler: str, handler_payout: float, agent: str, agent_payout: float
    ) -> str | None:
        """Classify a result for the comparison table."""
        if agent == handler and (
            handler != "approve" or abs(agent_payout - handler_payout) <= 1
        ):
            return None
        if agent == "refer":
            return "needless_referral" if handler != "refer" else None
        if handler == "approve" and agent == "decline":
            return "wrongful_decline"
        if handler == "decline" and agent == "approve":
            return "wrongful_approval"
        if handler == "approve" and agent == "approve":
            return "wrong_payout"
        if handler == "refer" and agent == "approve":
            return "wrongful_approval"
        return "decision_mismatch"

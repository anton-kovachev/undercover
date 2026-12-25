"""Durable improvement-round state and proposal operations."""

from __future__ import annotations

import json
import os
import uuid
from difflib import unified_diff
from typing import Any, cast

from backend.claims import now
from backend.configuration import ConfigurationRepository
from backend.database import Database, Record
from backend.evaluations import EvaluationRepository
from backend.models import (
    Evaluation,
    ImprovementProposal,
    ImprovementRound,
    PlatformSettings,
)
from backend.scoring import headline, keep_or_roll_back, version_scores

ESTIMATED_INPUT_TOKENS = 20_000
ESTIMATED_OUTPUT_TOKENS = 2_000


class ImprovementRepository:
    """Persist improvement rounds independently from the improver process."""

    def __init__(self, db: Database, configuration: ConfigurationRepository) -> None:
        self._db = db
        self._configuration = configuration

    def start(
        self, reason: str, started_by: str, round_id: str | None = None
    ) -> ImprovementRound:
        """Create one durable round using immutable startup snapshots."""
        active = self._db.fetch_one(
            "SELECT round_id FROM improvement_rounds WHERE status NOT IN (?, ?, ?)",
            ("finished", "stopped", "error"),
        )
        if active:
            raise ValueError(f"Improvement round {active['round_id']} is already open")
        current = self._configuration.current_configuration()
        recipe = self._configuration.current_recipe()
        settings = self._configuration.settings().settings
        timestamp = now()
        round_id = round_id or f"ROUND-{uuid.uuid4().hex[:8].upper()}"
        self._db.execute(
            "INSERT INTO improvement_rounds "
            "(round_id, status, recipe_version, recipe_snapshot, settings_snapshot, "
            "current_version, reason, started_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                round_id,
                "running",
                recipe.version,
                recipe.recipe,
                json.dumps(settings.model_dump()),
                current.version,
                reason,
                started_by,
                timestamp,
                timestamp,
            ),
        )
        return self.get(round_id)

    def current(self) -> ImprovementRound | None:
        """Return the newest open round, if one exists."""
        row = self._db.fetch_one(
            "SELECT round_id FROM improvement_rounds "
            "WHERE status NOT IN (?, ?, ?) ORDER BY created_at DESC LIMIT 1",
            ("finished", "stopped", "error"),
        )
        return self.get(str(row["round_id"])) if row else None

    def list(self) -> list[ImprovementRound]:
        """Return rounds newest first."""
        rows = self._db.fetch_all(
            "SELECT round_id FROM improvement_rounds ORDER BY created_at DESC"
        )
        return [self.get(str(row["round_id"])) for row in rows]

    def get(self, round_id: str) -> ImprovementRound:
        """Return one round and its persisted state."""
        row = self._db.fetch_one(
            "SELECT * FROM improvement_rounds WHERE round_id = ?", (round_id,)
        )
        if row is None:
            raise ValueError(f"Improvement round {round_id} not found")
        return self._round(dict(row))

    def stop(self, round_id: str) -> ImprovementRound:
        """Stop a round before it can start more work."""
        self._require_open(round_id)
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, updated_at = ? "
            "WHERE round_id = ?",
            ("stopped", now(), round_id),
        )
        return self.get(round_id)

    def fail(self, round_id: str, reason: str) -> ImprovementRound:
        """Record an unexpected improver failure as a terminal round state."""
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, "
            "error_reason = ?, updated_at = ? "
            "WHERE round_id = ? AND status NOT IN (?, ?, ?)",
            ("error", reason, now(), round_id, "finished", "stopped", "error"),
        )
        return self.get(round_id)

    def propose_configuration(  # noqa: PLR0913, PLR0917
        self,
        round_id: str,
        instructions: str,
        model: str,
        reasoning_effort: str,
        change_summary: str,
        reason: str,
    ) -> ImprovementProposal:  # noqa: PLR0913
        """Persist a configuration proposal and wait for handler approval."""
        self._require_open(round_id)
        self._require_allowed_model(model, reasoning_effort)
        current = self._configuration.current_configuration()
        proposal_id = f"PROPOSAL-{uuid.uuid4().hex[:8].upper()}"
        diff = "\n".join(
            unified_diff(
                current.instructions.splitlines(),
                instructions.splitlines(),
                fromfile=f"version-{current.version}",
                tofile=f"proposal-{proposal_id}",
                lineterm="",
            )
        )
        return self._save_proposal(
            proposal_id,
            round_id,
            "configuration",
            change_summary,
            instructions,
            None,
            model,
            reasoning_effort,
            diff,
            reason,
        )

    def decide_proposal(
        self,
        proposal_id: str,
        handler_id: str,
        approved: bool,
        reason: str,
    ) -> ImprovementProposal:
        """Apply a proposal decision atomically."""
        with self._db.transaction():
            return self._decide_proposal(proposal_id, handler_id, approved, reason)

    def _decide_proposal(
        self,
        proposal_id: str,
        handler_id: str,
        approved: bool,
        reason: str,
    ) -> ImprovementProposal:
        """Record a handler decision without applying an unapproved proposal."""
        proposal = self._db.fetch_one(
            "SELECT * FROM improvement_proposals WHERE proposal_id = ?",
            (proposal_id,),
        )
        if proposal is None:
            raise ValueError(f"Improvement proposal {proposal_id} not found")
        if str(proposal["status"]) != "pending":
            raise ValueError("Improvement proposal has already been decided")
        status = "approved" if approved else "rejected"
        round_id = str(proposal["round_id"])
        self._db.execute(
            "UPDATE improvement_proposals SET status = ?, handler_id = ?, "
            "handler_reason = ?, decided_at = ? WHERE proposal_id = ?",
            (status, handler_id, reason, now(), proposal_id),
        )
        round_status = "running"
        if approved and str(proposal["kind"]) == "configuration":
            created = self._configuration.create_version(
                str(proposal["instructions"]),
                str(proposal["model"]),
                str(proposal["reasoning_effort"]),
                str(proposal["change_summary"]),
                "improver",
                handler_id,
            )
            before = version_scores(self._db, self.get(round_id).current_version)
            self._db.execute(
                "UPDATE improvement_rounds SET tried_version = ?, "
                "before_scores = ? WHERE round_id = ?",
                (created.version, json.dumps(headline(before)), round_id),
            )
            round_status = "evaluating"
        elif approved:
            row = self._db.fetch_one("SELECT MAX(version) AS v FROM recipe_versions")
            version = int(row["v"] if row else 0) + 1
            timestamp = now()
            self._db.execute("UPDATE recipe_versions SET is_current = ?", (False,))
            self._db.execute(
                "INSERT INTO recipe_versions "
                "(version, recipe, change_summary, proposed_by, approved_by, "
                "created_at, approved_at, is_current) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version,
                    str(proposal["recipe"]),
                    str(proposal["change_summary"]),
                    "improver",
                    handler_id,
                    timestamp,
                    timestamp,
                    True,
                ),
            )
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, progress = NULL, "
            "updated_at = ? WHERE round_id = ?",
            (round_status, now(), round_id),
        )
        self._db.execute(
            "UPDATE improvement_proposals SET review_applied = 1 WHERE proposal_id = ?",
            (proposal_id,),
        )
        return self.get_proposal(proposal_id)

    def record_review(
        self, proposal_id: str, handler_id: str, approved: bool, reason: str
    ) -> ImprovementProposal:
        """Record a review without activating its version until work is taken."""
        proposal = self.get_proposal(proposal_id)
        self._require_open(proposal.round_id)
        if proposal.status != "pending":
            raise ValueError("Improvement proposal has already been decided")
        self._db.execute(
            "UPDATE improvement_proposals SET status = ?, handler_id = ?, "
            "handler_reason = ?, decided_at = ?, review_applied = 0 "
            "WHERE proposal_id = ? AND status = 'pending'",
            (
                "approved" if approved else "rejected",
                handler_id,
                reason,
                now(),
                proposal_id,
            ),
        )
        self._db.execute(
            "UPDATE improvement_rounds SET status = 'running', progress = NULL, "
            "updated_at = ? WHERE round_id = ?",
            (now(), proposal.round_id),
        )
        return self.get_proposal(proposal_id)

    def activate_review(self, proposal_id: str) -> ImprovementProposal:
        """Apply a recorded review once the owning agent takes the round."""
        row = self._db.fetch_one(
            "SELECT * FROM improvement_proposals WHERE proposal_id = ?", (proposal_id,)
        )
        if row is None or row["status"] == "pending":
            raise ValueError("No recorded review exists")
        self._require_open(str(row["round_id"]))
        if int(row["review_applied"]):
            return self.get_proposal(proposal_id)
        self._db.execute(
            "UPDATE improvement_proposals SET status = 'pending' WHERE proposal_id = ?",
            (proposal_id,),
        )
        return self._decide_proposal(
            proposal_id,
            str(row["handler_id"]),
            row["status"] == "approved",
            str(row["handler_reason"] or ""),
        )

    def clear_review(self, proposal_id: str) -> None:
        """Restore an unactivated review after definite non-delivery."""
        proposal = self.get_proposal(proposal_id)
        self._db.execute(
            "UPDATE improvement_proposals SET status = 'pending', handler_id = NULL, "
            "handler_reason = NULL, decided_at = NULL "
            "WHERE proposal_id = ? AND review_applied = 0",
            (proposal_id,),
        )
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, updated_at = ? "
            "WHERE round_id = ?",
            (
                "waiting_for_recipe_approval"
                if proposal.kind == "recipe"
                else "waiting_for_change_approval",
                now(),
                proposal.round_id,
            ),
        )

    def propose_recipe(
        self, round_id: str, recipe: str, change_summary: str, reason: str
    ) -> ImprovementProposal:
        """Persist a recipe proposal and wait for handler approval."""
        self._require_open(round_id)
        current = self._configuration.current_recipe()
        proposal_id = f"PROPOSAL-{uuid.uuid4().hex[:8].upper()}"
        diff = "\n".join(
            unified_diff(
                current.recipe.splitlines(),
                recipe.splitlines(),
                fromfile=f"recipe-{current.version}",
                tofile=f"proposal-{proposal_id}",
                lineterm="",
            )
        )
        proposal = self._save_proposal(
            proposal_id,
            round_id,
            "recipe",
            change_summary,
            None,
            recipe,
            None,
            None,
            diff,
            reason,
        )
        self._db.execute(
            "UPDATE improvement_rounds SET status = ? WHERE round_id = ?",
            ("waiting_for_recipe_approval", round_id),
        )
        return proposal

    def create_evaluation(  # noqa: PLR0913, PLR0917
        self,
        round_id: str,
        set_label: str,
        tiny: bool,
        concurrency: int,
        version: int,
    ) -> Evaluation:
        """Create an evaluation for a round if its budget can pay for it."""
        round_record = self._require_open(round_id)
        configuration = self._configuration.get_configuration(version)
        claims = 5 if tiny else 25
        estimate = claims * self._cost_per_claim(
            configuration.model, configuration.reasoning_effort
        )
        remaining = round_record.settings_snapshot.round_budget - round_record.cost
        if estimate > remaining:
            raise ValueError(
                f"An evaluation would cost about ${estimate:.2f} but only "
                f"${max(remaining, 0):.2f} of the round's budget is left"
            )
        return EvaluationRepository(self._db).create(
            set_label,
            concurrency,
            tiny,
            configuration_version=version,
            round_id=round_id,
        )

    def _cost_per_claim(self, model: str, effort: str) -> float:
        """Estimate a claim's cost from the dearest run seen, else from prices."""
        if os.getenv("MODEL_NAME"):
            return 0.0
        seen = self._db.fetch_one(
            "SELECT MAX(model_cost_per_claim) AS most FROM evaluations "
            "WHERE model = ? AND reasoning_effort = ? AND status = 'completed'",
            (model, effort),
        )
        if seen and seen["most"] is not None:
            return float(seen["most"])
        for option in self._configuration.settings().models:
            if option.model == model:
                return (
                    ESTIMATED_INPUT_TOKENS * option.input_price
                    + ESTIMATED_OUTPUT_TOKENS * option.output_price
                ) / 1_000_000
        return 0.0

    def set_progress(self, round_id: str, progress: str) -> ImprovementRound:
        """Record what the round is doing, such as '1 of 3 evaluations'."""
        self._require_open(round_id)
        self._db.execute(
            "UPDATE improvement_rounds SET progress = ?, updated_at = ? "
            "WHERE round_id = ?",
            (progress, now(), round_id),
        )
        return self.get(round_id)

    def conclude(self, round_id: str) -> ImprovementRound:
        """Score the tried version, then keep it or roll it back."""
        with self._db.transaction():
            return self.conclude_in_transaction(round_id)

    def conclude_in_transaction(self, round_id: str) -> ImprovementRound:
        """Conclude within an existing ownership transaction."""
        round_record = self._require_open(round_id)
        if round_record.tried_version is None:
            raise ValueError("No change has been approved in this round")
        settings = round_record.settings_snapshot
        before = version_scores(self._db, round_record.current_version)
        after = version_scores(self._db, round_record.tried_version)
        verdict, why = keep_or_roll_back(before, after, settings)
        if self._stopped_by_budget(round_id):
            verdict, why = "rolled_back", "An evaluation stopped at the spending limit"
        if verdict == "kept":
            self._configuration.get_configuration(round_record.tried_version)
            self._db.execute("UPDATE agent_configurations SET is_current = ?", (False,))
            self._db.execute(
                "UPDATE agent_configurations SET is_current = ? WHERE version = ?",
                (True, round_record.tried_version),
            )
        self._db.execute(
            "UPDATE improvement_rounds SET before_scores = ?, after_scores = ?, "
            "verdict = ?, verdict_reason = ?, status = ?, progress = NULL, "
            "updated_at = ? WHERE round_id = ?",
            (
                json.dumps(headline(before)),
                json.dumps(headline(after)),
                verdict,
                why,
                "running",
                now(),
                round_id,
            ),
        )
        return self.get(round_id)

    def finish(self, round_id: str) -> ImprovementRound:
        """Close a round once the improver has nothing more to do."""
        self._require_open(round_id)
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, progress = NULL, "
            "updated_at = ? WHERE round_id = ?",
            ("finished", now(), round_id),
        )
        return self.get(round_id)

    def spent(self, round_id: str) -> float:
        """Return what a round has cost: the improver, evaluations and judge."""
        row = self._db.fetch_one(
            "SELECT cost FROM improvement_rounds WHERE round_id = ?", (round_id,)
        )
        own = float(row["cost"]) if row else 0.0
        work = self._db.fetch_one(
            "SELECT COALESCE(SUM(ec.cost + ec.judge_cost), 0) AS total "
            "FROM evaluation_claims ec JOIN evaluations e "
            "ON e.evaluation_id = ec.evaluation_id WHERE e.round_id = ?",
            (round_id,),
        )
        return own + (float(work["total"]) if work else 0.0)

    def set_cost(self, round_id: str, cost: float) -> None:
        """Record the improver's own model cost so far; safe to repeat."""
        self._db.execute(
            "UPDATE improvement_rounds SET cost = ? WHERE round_id = ?",
            (cost, round_id),
        )

    def get_proposal(self, proposal_id: str) -> ImprovementProposal:
        """Return one proposal."""
        row = self._db.fetch_one(
            "SELECT * FROM improvement_proposals WHERE proposal_id = ?",
            (proposal_id,),
        )
        if row is None:
            raise ValueError(f"Improvement proposal {proposal_id} not found")
        return self._proposal(dict(row))

    def proposals(self, round_id: str) -> list[ImprovementProposal]:
        """Return proposals for one round, newest first."""
        self.get(round_id)
        rows = self._db.fetch_all(
            "SELECT * FROM improvement_proposals "
            "WHERE round_id = ? ORDER BY created_at DESC",
            (round_id,),
        )
        return [self._proposal(dict(row)) for row in rows]

    def _save_proposal(  # noqa: PLR0913, PLR0917
        self,
        proposal_id: str,
        round_id: str,
        kind: str,
        change_summary: str,
        instructions: str | None,
        recipe: str | None,
        model: str | None,
        reasoning_effort: str | None,
        diff: str,
        reason: str,
    ) -> ImprovementProposal:  # noqa: PLR0913
        timestamp = now()
        self._db.execute(
            "INSERT INTO improvement_proposals "
            "(proposal_id, round_id, kind, status, change_summary, instructions, "
            "recipe, model, reasoning_effort, diff, proposer_reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                proposal_id,
                round_id,
                kind,
                "pending",
                change_summary,
                instructions,
                recipe,
                model,
                reasoning_effort,
                diff,
                reason,
                timestamp,
            ),
        )
        self._db.execute(
            "UPDATE improvement_rounds SET status = ?, updated_at = ? "
            "WHERE round_id = ?",
            ("waiting_for_change_approval", timestamp, round_id),
        )
        return self.get_proposal(proposal_id)

    def _require_open(self, round_id: str) -> ImprovementRound:
        """Ensure a round exists and can still accept work."""
        round_record = self.get(round_id)
        if round_record.status in {"finished", "stopped", "error"}:
            raise ValueError(f"Improvement round {round_id} is {round_record.status}")
        return round_record

    def _require_allowed_model(self, model: str, effort: str) -> None:
        """Refuse a model or effort that the settings do not allow."""
        for option in self._configuration.settings().models:
            if option.model == model and effort in option.reasoning_efforts:
                return
        raise ValueError(f"{model} at {effort} effort is not an allowed model")

    def _stopped_by_budget(self, round_id: str) -> bool:
        """Say whether any evaluation of the round was stopped early."""
        row = self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM evaluations "
            "WHERE round_id = ? AND status = 'stopped' "
            "AND summary LIKE '%spending limit%'",
            (round_id,),
        )
        return bool(row and int(row["n"]))

    def _round(self, row: Record) -> ImprovementRound:
        """Convert a stored round to its public model."""
        return ImprovementRound(
            round_id=str(row["round_id"]),
            status=cast("Any", str(row["status"])),
            recipe_version=int(row["recipe_version"]),
            recipe_snapshot=(
                str(row["recipe_snapshot"])
                if row.get("recipe_snapshot") is not None
                else None
            ),
            settings_snapshot=PlatformSettings.model_validate(
                json.loads(str(row["settings_snapshot"]))
            ),
            current_version=int(row["current_version"]),
            tried_version=(
                int(row["tried_version"]) if row["tried_version"] is not None else None
            ),
            reason=row["reason"],
            before_scores=json.loads(str(row["before_scores"])),
            after_scores=json.loads(str(row["after_scores"])),
            verdict=row["verdict"],
            verdict_reason=row["verdict_reason"],
            cost=self.spent(str(row["round_id"])),
            progress=row["progress"],
            error_reason=row["error_reason"],
            started_by=row["started_by"],
            thread_id=row["thread_id"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _proposal(row: Record) -> ImprovementProposal:
        """Convert a stored proposal to its public model."""
        return ImprovementProposal(
            proposal_id=str(row["proposal_id"]),
            round_id=str(row["round_id"]),
            kind=cast("Any", str(row["kind"])),
            status=cast("Any", str(row["status"])),
            change_summary=str(row["change_summary"]),
            instructions=row["instructions"],
            recipe=row["recipe"],
            model=row["model"],
            reasoning_effort=row["reasoning_effort"],
            diff=row["diff"],
            proposer_reason=str(row["proposer_reason"]),
            handler_id=row["handler_id"],
            handler_reason=row["handler_reason"],
            created_at=str(row["created_at"]),
            decided_at=row["decided_at"],
        )

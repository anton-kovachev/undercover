"""Persistence for model usage and claim work timing."""

from typing import Any

from backend.database import Database


class UsageRepository:
    """Store immutable usage and timing records."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record_model_usage(  # noqa: PLR0913, PLR0917
        self,
        usage_id: str,
        claim_id: str | None,
        run_id: str | None,
        evaluation_id: str | None,
        model: str,
        reasoning_effort: str,
        input_tokens: int,
        output_tokens: int,
        cost: float,
        started_at: str,
        completed_at: str,
        attempt: int,
    ) -> None:
        """Record one model reply idempotently."""
        self._db.execute(
            """
            INSERT OR IGNORE INTO model_usage
            (usage_id, claim_id, run_id, evaluation_id, model, reasoning_effort,
             input_tokens, output_tokens, cost, started_at, completed_at, attempt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usage_id,
                claim_id,
                run_id,
                evaluation_id,
                model,
                reasoning_effort,
                input_tokens,
                output_tokens,
                cost,
                started_at,
                completed_at,
                attempt,
            ),
        )

    def record_timing(  # noqa: PLR0913, PLR0917
        self,
        timing_id: str,
        claim_id: str,
        run_id: str | None,
        evaluation_id: str | None,
        attempt: int,
        status: str,
        duration_seconds: float,
        started_at: str,
        completed_at: str,
    ) -> None:
        """Record one active claim-processing segment idempotently."""
        self._db.execute(
            """
            INSERT OR IGNORE INTO claim_timing
            (timing_id, claim_id, run_id, evaluation_id, attempt, status,
             duration_seconds, started_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timing_id,
                claim_id,
                run_id,
                evaluation_id,
                attempt,
                status,
                duration_seconds,
                started_at,
                completed_at,
            ),
        )

    def list_usage(self, claim_id: str) -> list[dict[str, Any]]:
        """Return model usage for one claim."""
        return [
            dict(row)
            for row in self._db.fetch_all(
                "SELECT * FROM model_usage WHERE claim_id = ? ORDER BY started_at",
                (claim_id,),
            )
        ]

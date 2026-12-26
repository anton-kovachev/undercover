"""Storage for claims and the steps taken on them."""

import json
import sqlite3
import uuid
from datetime import UTC, datetime

from backend.database import Database, Record
from backend.models import (
    Claim,
    ClaimCustomerIdentity,
    ClaimDocument,
    ClaimItem,
    ClaimSource,
    ClaimSourceRequest,
    ClaimStatus,
    ClaimSummary,
    DecisionRequest,
    Event,
    Payment,
)

SUMMARY_COLUMNS = (
    "claim_id, claim_type, summary, submitted_on, amount_claimed, status, "
    "decision, payout, error_reason, attempt_count, thread_id, recovery_status, "
    "last_checkpoint_at"
)


def now() -> str:
    """Return the current UTC time as text."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class EventRepository:
    """Stores the steps the agent takes on a claim."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, claim_id: str, kind: str, message: str) -> Event:
        """Log one step."""
        created_at = now()
        event_id = self._db.execute(
            "INSERT INTO events (claim_id, kind, message, created_at) "
            "VALUES (?, ?, ?, ?)",
            (claim_id, kind, message, created_at),
        )
        return Event(
            event_id=event_id,
            claim_id=claim_id,
            kind=kind,
            message=message,
            created_at=created_at,
        )

    def for_claim(self, claim_id: str) -> list[Event]:
        """Return the steps of a claim, oldest first."""
        rows = self._db.fetch_all(
            "SELECT * FROM events WHERE claim_id = ? ORDER BY event_id", (claim_id,)
        )
        return [Event.model_validate(dict(row)) for row in rows]


class SourceRepository:
    """Stores the policy wording and manual sections a claim's agent read."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, claim_id: str, request: ClaimSourceRequest) -> ClaimSource:
        """Record one lookup for a claim, with where its answer came from."""
        created_at = now()
        source_id = self._db.execute(
            "INSERT INTO claim_sources (claim_id, source, section_id, title, "
            "created_at, tool, file, system, owner, reviewed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                claim_id,
                request.source,
                request.section_id,
                request.title,
                created_at,
                request.tool,
                request.file,
                request.system,
                request.owner,
                request.reviewed,
            ),
        )
        return ClaimSource(
            source_id=source_id,
            claim_id=claim_id,
            created_at=created_at,
            **request.model_dump(),
        )

    def for_claim(self, claim_id: str) -> list[ClaimSource]:
        """Return the sections read for a claim, in read order."""
        rows = self._db.fetch_all(
            "SELECT * FROM claim_sources WHERE claim_id = ? ORDER BY source_id",
            (claim_id,),
        )
        return [ClaimSource.model_validate(dict(row)) for row in rows]


class ClaimRepository:
    """Stores claims and their progress."""

    def __init__(
        self, db: Database, events: EventRepository, sources: SourceRepository
    ) -> None:
        self._db = db
        self._events = events
        self._sources = sources

    @property
    def sources(self) -> SourceRepository:
        """Expose the claim-source repository shared with the workflow."""
        return self._sources

    def add_if_missing(self, record: Record) -> None:
        """Insert a claim from the seed data unless it is already there."""
        self._db.execute(
            "INSERT OR IGNORE INTO claims (claim_id, policy_id, customer_id, "
            "claim_type, submitted_on, incident_date, incident_location, summary, "
            "story, items, amount_claimed, documents) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["claim_id"],
                record["policy_id"],
                record["customer_id"],
                record["claim_type"],
                record["submitted_on"],
                record["incident_date"],
                record["incident_location"],
                record["summary"],
                record["story"],
                json.dumps(record["items"]),
                record["amount_claimed"],
                json.dumps(record["documents"]),
            ),
        )

    def list_summaries(self) -> list[ClaimSummary]:
        """Return every claim as a row of the queue."""
        rows = self._db.fetch_all(
            f"SELECT {SUMMARY_COLUMNS} FROM claims "  # noqa: S608
            "WHERE NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id) "
            "ORDER BY claim_id"
        )
        return [ClaimSummary.model_validate(dict(row)) for row in rows]

    def list_customer_identities(self) -> list[ClaimCustomerIdentity]:
        """Return customer identities for the live queue."""
        rows = self._db.fetch_all(
            "SELECT claims.claim_id, claims.customer_id, reference.data "
            "FROM claims LEFT JOIN reference ON reference.kind = 'customers' "
            "AND reference.key = claims.customer_id "
            "WHERE NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id) "
            "ORDER BY claims.claim_id"
        )
        return [self._customer_identity(dict(row)) for row in rows]

    def customer_identity(self, claim_id: str) -> ClaimCustomerIdentity | None:
        """Return a claim's customer identity, including evaluation copies."""
        row = self._db.fetch_one(
            "SELECT claims.claim_id, claims.customer_id, reference.data "
            "FROM claims LEFT JOIN reference ON reference.kind = 'customers' "
            "AND reference.key = claims.customer_id WHERE claims.claim_id = ?",
            (claim_id,),
        )
        return self._customer_identity(dict(row)) if row else None

    @staticmethod
    def _customer_identity(row: Record) -> ClaimCustomerIdentity:
        customer = json.loads(row["data"]) if row["data"] else {}
        name = customer.get("name")
        return ClaimCustomerIdentity(
            claim_id=row["claim_id"],
            customer_id=row["customer_id"],
            customer_name=name if isinstance(name, str) and name.strip() else None,
        )

    def get(self, claim_id: str) -> Claim | None:
        """Return a claim in full, with its events."""
        row = self._db.fetch_one("SELECT * FROM claims WHERE claim_id = ?", (claim_id,))
        return self._to_claim(row) if row else None

    def set_status(self, claim_id: str, status: ClaimStatus) -> None:
        """Move a claim to a new status."""
        self._db.execute(
            "UPDATE claims SET status = ? WHERE claim_id = ?", (status, claim_id)
        )

    def start_attempt(self, claim_id: str, thread_id: str) -> None:
        """Record a fresh claim attempt and its durable thread."""
        self._db.execute(
            "UPDATE claims SET status = ?, attempt_count = attempt_count + 1, "
            "thread_id = ?, dispatch_status = NULL, sign_off_status = NULL, "
            "sign_off_note = NULL, recovery_status = 'running', "
            "last_checkpoint_at = NULL WHERE claim_id = ?",
            (ClaimStatus.IN_PROGRESS, thread_id, claim_id),
        )

    def save_thread(self, claim_id: str, thread_id: str) -> None:
        """Store the durable thread used to resume a claim."""
        self._db.execute(
            "UPDATE claims SET thread_id = ? WHERE claim_id = ?",
            (thread_id, claim_id),
        )

    def save_error(self, claim_id: str, reason: str) -> None:
        """Store an inference failure and leave the claim ready to retry."""
        self._db.execute(
            "UPDATE claims SET status = ?, error_reason = ?, recovery_status = ?, "
            "last_checkpoint_at = ? WHERE claim_id = ?",
            (ClaimStatus.ERROR, reason, "failed", now(), claim_id),
        )

    def save_recovery(self, claim_id: str, status: str, checkpoint_at: str) -> None:
        """Record the latest durable graph recovery state."""
        self._db.execute(
            "UPDATE claims SET recovery_status = ?, last_checkpoint_at = ? "
            "WHERE claim_id = ?",
            (status, checkpoint_at, claim_id),
        )

    def clear_error(self, claim_id: str) -> None:
        """Clear an old failure when work starts again."""
        self._db.execute(
            "UPDATE claims SET error_reason = NULL WHERE claim_id = ?", (claim_id,)
        )

    def reset_failed(self) -> list[str]:
        """Return every failed claim to the queue for a fresh attempt."""
        rows = self._db.fetch_all(
            "SELECT claim_id FROM claims "
            "WHERE status = ? ORDER BY submitted_on, claim_id",
            (ClaimStatus.ERROR,),
        )
        claim_ids = [str(row["claim_id"]) for row in rows]
        if not claim_ids:
            return []
        self._db.execute(
            "UPDATE claims SET status = ?, dispatch_status = NULL WHERE status = ?",
            (ClaimStatus.WAITING, ClaimStatus.ERROR),
        )
        for claim_id in claim_ids:
            self._db.execute(
                "UPDATE claim_harness SET retry_disabled = 0, next_attempt_at = NULL "
                "WHERE claim_id = ?",
                (claim_id,),
            )
        return claim_ids

    def restore_failed(self, claim_ids: list[str]) -> None:
        """Restore failed status when a bulk retry cannot be dispatched."""
        if not claim_ids:
            return
        placeholders = ", ".join("?" for _ in claim_ids)
        self._db.execute(
            f"UPDATE claims SET status = ? WHERE claim_id IN ({placeholders})",  # noqa: S608
            (ClaimStatus.ERROR, *claim_ids),
        )

    def resettable_ids(self) -> list[str]:
        """Return live claims that can be returned to their initial state."""
        rows = self._db.fetch_all(
            "SELECT claims.claim_id FROM claims "
            "WHERE claims.status IN (?, ?, ?, ?, ?) "
            "AND NOT EXISTS (SELECT 1 FROM evaluation_claims "
            "WHERE evaluation_claims.copy_claim_id = claims.claim_id) "
            "ORDER BY claims.claim_id",
            (
                ClaimStatus.IN_PROGRESS,
                ClaimStatus.WAITING_FOR_SIGN_OFF,
                ClaimStatus.SENT_BACK,
                ClaimStatus.DECIDED,
                ClaimStatus.ERROR,
            ),
        )
        return [str(row["claim_id"]) for row in rows]

    def reset(self, claim_ids: list[str]) -> None:
        """Clear all mutable claim state and return claims to waiting."""
        if not claim_ids:
            return
        placeholders = ", ".join("?" for _ in claim_ids)
        params = tuple(claim_ids)
        rows = self._db.fetch_all(
            "SELECT c.claim_id, c.customer_id, i.revision "  # noqa: S608
            "FROM claims c "
            "LEFT JOIN item_memory_tasks i ON i.claim_id = c.claim_id "
            f"WHERE c.claim_id IN ({placeholders})",
            params,
        )
        for row in rows:
            tasks = self._db.fetch_all(
                "SELECT task_id FROM memory_tasks WHERE claim_id = ? ORDER BY task_id",
                (row["claim_id"],),
            )
            self._db.execute(
                "INSERT INTO memory_cleanup_tasks "
                "(cleanup_id, claim_id, customer_id, summary_task_ids, "
                "item_revision, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"CLEAN-{uuid.uuid4().hex}",
                    row["claim_id"],
                    row["customer_id"],
                    json.dumps([task["task_id"] for task in tasks]),
                    row["revision"],
                    "pending",
                    now(),
                ),
            )
        self._db.execute(
            "INSERT OR IGNORE INTO memory_reset_markers (claim_id) "  # noqa: S608
            f"SELECT claim_id FROM claims WHERE claim_id IN ({placeholders})",
            params,
        )
        self._db.execute(
            "UPDATE item_memory_tasks SET revision = revision + 1, "  # noqa: S608
            "status = 'invalidated', last_error = NULL "
            f"WHERE claim_id IN ({placeholders})",
            params,
        )
        for table in (
            "claim_decision_reviews",
            "claim_resume_leases",
            "claim_review_locks",
            "events",
            "payments",
            "claim_harness",
            "model_usage",
            "claim_timing",
            "harness_activity",
            "harness_todos",
            "claim_calculations",
            "memory_tasks",
            "item_memory_backfill",
            "claim_sources",
        ):
            self._db.execute(
                f"DELETE FROM {table} WHERE claim_id IN ({placeholders})",  # noqa: S608
                params,
            )
        rows = self._db.fetch_all(
            f"SELECT thread_id FROM claims WHERE claim_id IN ({placeholders}) "  # noqa: S608
            "AND thread_id IS NOT NULL",  # noqa: S608
            params,
        )
        thread_ids = [str(row["thread_id"]) for row in rows]
        self._db.delete_checkpoints(thread_ids)
        self._db.execute(
            f"UPDATE claims SET status = ?, decision = NULL, payout = NULL, "  # noqa: S608
            "reason = NULL, policy_section = NULL, decided_at = NULL, "
            "signed_off_by = NULL, signed_off_at = NULL, paid_amount = NULL, "
            "paid_at = NULL, error_reason = NULL, attempt_count = 0, "
            "thread_id = NULL, sign_off_status = NULL, sign_off_note = NULL, "
            "sign_off_requested_at = NULL, dispatch_status = NULL, "
            "recovery_status = NULL, last_checkpoint_at = NULL, "
            "decided_by = NULL, manual_version = NULL, calculation = NULL, "
            "hold_source = NULL, hold_reason = NULL "
            f"WHERE claim_id IN ({placeholders})",  # noqa: S608
            (ClaimStatus.WAITING, *claim_ids),
        )

    def save_decision(  # noqa: PLR0913, PLR0917
        self,
        claim_id: str,
        request: DecisionRequest,
        status: ClaimStatus,
        calculation: list[dict[str, object]] | None,
        manual_version: str,
    ) -> None:
        """Store the decision record and the status it leads to."""
        self._db.execute(
            "UPDATE claims SET decision = ?, payout = ?, reason = ?, "
            "policy_section = ?, decided_at = ?, status = ?, decided_by = ?, "
            "manual_version = ?, calculation = ?, signed_off_by = NULL, "
            "signed_off_at = NULL, sign_off_status = NULL, sign_off_note = NULL, "
            "sign_off_requested_at = NULL, dispatch_status = NULL WHERE claim_id = ?",
            (
                request.decision,
                request.payout,
                request.reason,
                request.policy_section,
                now(),
                status,
                request.decided_by,
                manual_version,
                json.dumps(calculation) if calculation is not None else None,
                claim_id,
            ),
        )

    def save_calculation(  # noqa: PLR0913, PLR0917
        self,
        claim_id: str,
        attempt: int,
        benefit: str,
        calculation: list[dict[str, object]],
        payout: float,
    ) -> None:
        """Keep the latest payout calculation of this claim's attempt."""
        self._db.execute(
            "INSERT OR REPLACE INTO claim_calculations "
            "(claim_id, attempt, benefit, calculation, payout, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (claim_id, attempt, benefit, json.dumps(calculation), payout, now()),
        )

    def get_calculation(
        self, claim_id: str, attempt: int
    ) -> tuple[list[dict[str, object]], float] | None:
        """Return the calculation on file for an attempt, with its payout."""
        row = self._db.fetch_one(
            "SELECT calculation, payout FROM claim_calculations "
            "WHERE claim_id = ? AND attempt = ?",
            (claim_id, attempt),
        )
        if row is None:
            return None
        return json.loads(row["calculation"]), float(row["payout"])

    def save_hold(self, claim_id: str, source: str, reason: str) -> None:
        """Hold an approved payment for a handler because a gate refused it."""
        self._db.execute(
            "UPDATE claims SET status = ?, hold_source = ?, hold_reason = ?, "
            "sign_off_requested_at = ? WHERE claim_id = ?",
            (ClaimStatus.WAITING_FOR_SIGN_OFF, source, reason, now(), claim_id),
        )

    def save_sign_off(self, claim_id: str, handler_id: str) -> None:
        """Store a handler's sign-off."""
        self._db.execute(
            "UPDATE claims SET signed_off_by = ?, signed_off_at = ?, "
            "sign_off_status = 'approved', sign_off_note = NULL, "
            "dispatch_status = 'pending' WHERE claim_id = ?",
            (handler_id, now(), claim_id),
        )

    def lock_for_sign_off(self, claim_id: str) -> bool:
        """Lock a waiting claim until its sign-off transaction ends."""
        return (
            self._db.fetch_one(
                "UPDATE claims SET status = status WHERE claim_id = ? AND status = ? "
                "RETURNING claim_id",
                (claim_id, ClaimStatus.WAITING_FOR_SIGN_OFF),
            )
            is not None
        )

    def save_review(
        self, claim: Claim, handler_id: str, handler_name: str, note: str
    ) -> None:
        """Preserve the decision a handler sent back."""
        self._db.execute(
            "INSERT INTO claim_decision_reviews "
            "(review_id, claim_id, decision, payout, reason, policy_section, "
            "decided_by, decided_at, handler_id, handler_name, note, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                claim.claim_id,
                claim.decision,
                claim.payout,
                claim.reason,
                claim.policy_section,
                claim.decided_by,
                claim.decided_at,
                handler_id,
                handler_name,
                note,
                datetime.now(UTC).isoformat(),
            ),
        )

    def save_sign_off_rejection(
        self, claim_id: str, handler_id: str, note: str, status: ClaimStatus
    ) -> None:
        """Store a rejection and clear the proposal for agent re-review."""
        self._db.execute(
            "UPDATE claims SET decision = NULL, payout = NULL, reason = NULL, "
            "policy_section = NULL, decided_at = NULL, decided_by = NULL, "
            "manual_version = NULL, calculation = NULL, hold_source = NULL, "
            "hold_reason = NULL, signed_off_by = ?, "
            "signed_off_at = ?, sign_off_status = 'rejected', sign_off_note = ?, "
            "dispatch_status = 'pending', status = ? WHERE claim_id = ?",
            (handler_id, now(), note, status, claim_id),
        )

    def set_dispatch_status(self, claim_id: str, status: str) -> None:
        """Record whether resumption was dispatched to the agent service."""
        self._db.execute(
            "UPDATE claims SET dispatch_status = ? WHERE claim_id = ?",
            (status, claim_id),
        )

    def save_payment(self, claim_id: str, amount: float, paid_at: str) -> Payment:
        """Store one payment and mark the claim decided."""
        existing = self._db.fetch_one(
            "SELECT amount, paid_at FROM payments WHERE claim_id = ?", (claim_id,)
        )
        if existing is None:
            self._db.execute(
                "INSERT OR IGNORE INTO payments (claim_id, amount, paid_at) "
                "VALUES (?, ?, ?)",
                (claim_id, amount, paid_at),
            )
            existing = self._db.fetch_one(
                "SELECT amount, paid_at FROM payments WHERE claim_id = ?",
                (claim_id,),
            )
        if existing is None:
            raise RuntimeError(f"Payment record was not created for {claim_id}")
        payment = Payment(
            claim_id=claim_id,
            amount=float(existing["amount"]),
            paid_at=str(existing["paid_at"]),
        )
        if round(payment.amount, 2) == round(amount, 2):
            self._db.execute(
                "UPDATE claims SET paid_amount = ?, paid_at = ?, status = ? "
                "WHERE claim_id = ?",
                (payment.amount, payment.paid_at, ClaimStatus.DECIDED, claim_id),
            )
        return payment

    def _to_claim(self, row: sqlite3.Row) -> Claim:
        values = dict(row)
        values["calculation"] = (
            json.loads(values["calculation"]) if values.get("calculation") else None
        )
        values["items"] = [ClaimItem(**item) for item in json.loads(values["items"])]
        values["documents"] = [
            ClaimDocument(**document) for document in json.loads(values["documents"])
        ]
        values["events"] = self._events.for_claim(values["claim_id"])
        values["sources"] = self._sources.for_claim(values["claim_id"])
        values["decision_history"] = [
            dict(review)
            for review in self._db.fetch_all(
                "SELECT * FROM claim_decision_reviews WHERE claim_id = ? "
                "ORDER BY created_at, review_id",
                (values["claim_id"],),
            )
        ]
        values["evaluation_copy"] = (
            self._db.fetch_one(
                "SELECT 1 FROM evaluation_claims WHERE copy_claim_id = ?",
                (values["claim_id"],),
            )
            is not None
        )
        return Claim.model_validate(values)

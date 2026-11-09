"""Storage for claims and the steps taken on them."""

import json
import sqlite3
from datetime import UTC, datetime

from backend.database import Database, Record
from backend.models import (
    Claim,
    ClaimDocument,
    ClaimItem,
    ClaimStatus,
    ClaimSummary,
    DecisionRequest,
    Event,
)

SUMMARY_COLUMNS = (
    "claim_id, claim_type, summary, submitted_on, amount_claimed, status, "
    "decision, payout"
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


class ClaimRepository:
    """Stores claims and their progress."""

    def __init__(self, db: Database, events: EventRepository) -> None:
        self._db = db
        self._events = events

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
            f"SELECT {SUMMARY_COLUMNS} FROM claims ORDER BY claim_id"  # noqa: S608
        )
        return [ClaimSummary.model_validate(dict(row)) for row in rows]

    def get(self, claim_id: str) -> Claim | None:
        """Return a claim in full, with its events."""
        row = self._db.fetch_one("SELECT * FROM claims WHERE claim_id = ?", (claim_id,))
        return self._to_claim(row) if row else None

    def set_status(self, claim_id: str, status: ClaimStatus) -> None:
        """Move a claim to a new status."""
        self._db.execute(
            "UPDATE claims SET status = ? WHERE claim_id = ?", (status, claim_id)
        )

    def save_decision(
        self, claim_id: str, request: DecisionRequest, status: ClaimStatus
    ) -> None:
        """Store the agent's decision and the status it leads to."""
        self._db.execute(
            "UPDATE claims SET decision = ?, payout = ?, reason = ?, "
            "policy_section = ?, decided_at = ?, status = ? WHERE claim_id = ?",
            (
                request.decision,
                request.payout,
                request.reason,
                request.policy_section,
                now(),
                status,
                claim_id,
            ),
        )

    def save_sign_off(self, claim_id: str, handler_id: str) -> None:
        """Store a handler's sign-off."""
        self._db.execute(
            "UPDATE claims SET signed_off_by = ?, signed_off_at = ? WHERE claim_id = ?",
            (handler_id, now(), claim_id),
        )

    def save_payment(self, claim_id: str, amount: float, paid_at: str) -> None:
        """Store a payment and mark the claim decided."""
        self._db.execute(
            "UPDATE claims SET paid_amount = ?, paid_at = ?, status = ? "
            "WHERE claim_id = ?",
            (amount, paid_at, ClaimStatus.DECIDED, claim_id),
        )

    def _to_claim(self, row: sqlite3.Row) -> Claim:
        values = dict(row)
        values["items"] = [ClaimItem(**item) for item in json.loads(values["items"])]
        values["documents"] = [
            ClaimDocument(**document) for document in json.loads(values["documents"])
        ]
        values["events"] = self._events.for_claim(values["claim_id"])
        return Claim.model_validate(values)

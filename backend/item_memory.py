"""Durable outbox for screened claim-item snapshots."""

import hashlib
import json
from typing import Any

from pydantic import BaseModel, Field

from backend.claims import now
from backend.database import Database
from backend.models import ClaimDocument, ClaimItem

BATCH = 50
SCREENED_FIELDS = (
    "claim_id",
    "customer_id",
    "policy_id",
    "claim_type",
    "summary",
    "submitted_on",
    "amount_claimed",
    "incident_date",
    "incident_location",
    "story",
    "items",
    "documents",
)


def screening_fingerprint(claim: dict[str, Any]) -> str:
    """Identify the customer-supplied claim content the agent screened."""
    data = {field: claim[field] for field in SCREENED_FIELDS}
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class ScreenedClaim(BaseModel):
    """Fingerprint of the claim content that passed screening."""

    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ItemMemoryTask(BaseModel):
    """A claim-item snapshot awaiting indexing."""

    claim_id: str
    customer_id: str
    revision: int
    status: str
    items: list[ClaimItem]
    attempts: int
    last_error: str | None


class ItemMemoryRepository:
    """Queue and acknowledge item snapshots independently of summaries."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def queue(
        self, claim_id: str, fingerprint: str, lease_token: str | None = None
    ) -> ItemMemoryTask | None:
        """Snapshot a live claim's items without accepting customer data."""
        with self.db.transaction():
            if lease_token is not None:
                from backend.item_backfill import ItemBackfillRepository  # noqa: PLC0415

                ItemBackfillRepository(self.db).require_lease(lease_token)
            statement = (
                "SELECT claims.* FROM claims "
                "WHERE claims.claim_id = ? AND NOT EXISTS "
                "(SELECT 1 FROM evaluation_claims "
                "WHERE evaluation_claims.copy_claim_id = claims.claim_id)"
            )
            if self.db.is_postgres:
                statement += " FOR UPDATE"
            row = self.db.fetch_one(statement, (claim_id,))
            if row is None:
                raise ValueError("Live claim not found.")
            items = [
                ClaimItem.model_validate(item) for item in json.loads(row["items"])
            ]
            content = dict(row)
            content["items"] = [item.model_dump(mode="json") for item in items]
            content["documents"] = [
                ClaimDocument.model_validate(doc).model_dump(mode="json")
                for doc in json.loads(row["documents"])
            ]
            if screening_fingerprint(content) != fingerprint:
                raise RuntimeError("The claim changed after security screening.")
            if not items and self.get(claim_id) is None:
                return None
            payload = json.dumps(
                [item.model_dump(mode="json") for item in items],
                sort_keys=True,
                separators=(",", ":"),
            )
            stamp = now()
            self.db.execute(
                "INSERT INTO item_memory_tasks "
                "(claim_id, customer_id, revision, status, payload, "
                "created_at, updated_at) "
                "VALUES (?, ?, 1, 'pending', ?, ?, ?) "
                "ON CONFLICT (claim_id) DO UPDATE SET "
                "customer_id = excluded.customer_id, "
                "revision = item_memory_tasks.revision + 1, "
                "status = 'pending', payload = excluded.payload, attempts = 0, "
                "last_error = NULL, updated_at = excluded.updated_at "
                "WHERE item_memory_tasks.payload <> excluded.payload "
                "OR item_memory_tasks.customer_id <> excluded.customer_id",
                (claim_id, row["customer_id"], payload, stamp, stamp),
            )
            return self.get(claim_id)

    def get(self, claim_id: str) -> ItemMemoryTask | None:
        """Return the current snapshot for a claim."""
        row = self.db.fetch_one(
            "SELECT * FROM item_memory_tasks WHERE claim_id = ?", (claim_id,)
        )
        return self._task(row) if row is not None else None

    def pending(self) -> list[ItemMemoryTask]:
        """Return a bounded batch of pending snapshots."""
        rows = self.db.fetch_all(
            "SELECT * FROM item_memory_tasks WHERE status = 'pending' "
            "ORDER BY updated_at, claim_id LIMIT ?",
            (BATCH,),
        )
        return [self._task(row) for row in rows]

    def finish(self, claim_id: str, revision: int, error: str | None) -> bool:
        """Acknowledge only the revision that was actually saved."""
        row = self.db.fetch_one(
            "UPDATE item_memory_tasks SET status = ?, last_error = ?, "
            "attempts = attempts + 1, updated_at = ? "
            "WHERE claim_id = ? AND revision = ? RETURNING claim_id",
            ("pending" if error else "done", error, now(), claim_id, revision),
        )
        return row is not None

    @staticmethod
    def _task(row: Any) -> ItemMemoryTask:  # noqa: ANN401
        return ItemMemoryTask(
            claim_id=row["claim_id"],
            customer_id=row["customer_id"],
            revision=row["revision"],
            status=row["status"],
            items=json.loads(row["payload"]),
            attempts=row["attempts"],
            last_error=row["last_error"],
        )

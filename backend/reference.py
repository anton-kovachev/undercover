"""Storage for the records that never change: policies, plans, customers and more."""

import json

from pydantic import BaseModel

from backend.database import Database, Record
from backend.models import (
    AddOn,
    ClaimHistoryEntry,
    Company,
    Handler,
    Plan,
    PolicyDetail,
)

POLICIES = "policies"
PLANS = "plans"
ADD_ONS = "add_ons"
CUSTOMERS = "customers"
HANDLERS = "handlers"
COMPANY = "company"
PAYOUT_RULES = "payout_rules"


class ReferenceStore:
    """Keeps JSON records by kind and key."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def save(self, kind: str, key: str, record: Record) -> None:
        """Insert a record, replacing an earlier one with the same key."""
        self._db.execute(
            "INSERT OR REPLACE INTO reference (kind, key, data) VALUES (?, ?, ?)",
            (kind, key, json.dumps(record)),
        )

    def get_raw(self, kind: str, key: str) -> Record | None:
        """Return one record as a dictionary."""
        row = self._db.fetch_one(
            "SELECT data FROM reference WHERE kind = ? AND key = ?", (kind, key)
        )
        return json.loads(row["data"]) if row else None

    def setting(self, key: str) -> object | None:
        """Return one platform setting, if it has been seeded."""
        row = self._db.fetch_one(
            "SELECT setting_value FROM platform_settings WHERE setting_key = ?",
            (key,),
        )
        return json.loads(row["setting_value"]) if row else None

    def all_raw(self, kind: str) -> list[Record]:
        """Return every record of a kind, in insertion order."""
        rows = self._db.fetch_all(
            "SELECT data FROM reference WHERE kind = ? ORDER BY key", (kind,)
        )
        return [json.loads(row["data"]) for row in rows]


def _parse[T: BaseModel](model: type[T], record: Record) -> T:
    return model.model_validate(record)


class PolicyRepository:
    """Reads policies together with their plans and add-ons."""

    def __init__(self, store: ReferenceStore) -> None:
        self._store = store

    def get_detail(self, policy_id: str) -> PolicyDetail | None:
        """Return a policy with its plan limits and add-ons."""
        record = self._store.get_raw(POLICIES, policy_id)
        if record is None:
            return None
        plan = self._store.get_raw(PLANS, str(record["plan"]))
        add_ons = [
            _parse(AddOn, self._store.get_raw(ADD_ONS, str(name)) or {})
            for name in record["add_ons"]
        ]
        return PolicyDetail.model_validate(
            {**record, "plan": _parse(Plan, plan or {}), "add_ons": add_ons}
        )


class CustomerRepository:
    """Reads customers, exposing only their claim history."""

    def __init__(self, store: ReferenceStore) -> None:
        self._store = store

    def claim_history(self, customer_id: str) -> list[ClaimHistoryEntry] | None:
        """Return the earlier claims of a customer, or None if unknown."""
        record = self._store.get_raw(CUSTOMERS, customer_id)
        if record is None:
            return None
        return [_parse(ClaimHistoryEntry, entry) for entry in record["previous_claims"]]


class HandlerRepository:
    """Reads the claims handlers."""

    def __init__(self, store: ReferenceStore) -> None:
        self._store = store

    def list_all(self) -> list[Handler]:
        """Return every handler."""
        return [_parse(Handler, record) for record in self._store.all_raw(HANDLERS)]

    def get(self, handler_id: str) -> Handler | None:
        """Return one handler, if known."""
        record = self._store.get_raw(HANDLERS, handler_id)
        return _parse(Handler, record) if record else None

    def get_by_email(self, email: str) -> Handler | None:
        """Return the handler with the supplied sign-in email."""
        for record in self._store.all_raw(HANDLERS):
            if str(record.get("email", "")).casefold() == email.casefold():
                return _parse(Handler, record)
        return None


class CompanyRepository:
    """Reads the company settings."""

    def __init__(self, store: ReferenceStore) -> None:
        self._store = store

    def get(self) -> Company:
        """Return the company settings with the approval limit from the settings."""
        company = _parse(Company, self._store.get_raw(COMPANY, COMPANY) or {})
        limit = self._store.setting("approval_limit")
        if isinstance(limit, int | float):
            return company.model_copy(update={"payout_approval_limit": float(limit)})
        return company

"""Loads the business data into the database."""

import json
from pathlib import Path
from typing import Any

from backend.claims import ClaimRepository, EventRepository
from backend.database import Database, Record
from backend.reference import (
    ADD_ONS,
    COMPANY,
    CUSTOMERS,
    HANDLERS,
    PLANS,
    POLICIES,
    ReferenceStore,
)

REFERENCE_FILES: dict[str, tuple[str, str]] = {
    POLICIES: ("policies.json", "policy_id"),
    CUSTOMERS: ("customers.json", "customer_id"),
    HANDLERS: ("handlers.json", "handler_id"),
}


def _read(data_dir: Path, name: str) -> Any:
    return json.loads((data_dir / name).read_text(encoding="utf-8"))


def seed(db: Database, data_dir: Path) -> None:
    """Load the claims queue and reference records; safe to run on every start."""
    store = ReferenceStore(db)
    for kind, (file_name, id_field) in REFERENCE_FILES.items():
        records: list[Record] = _read(data_dir, file_name)
        for record in records:
            store.save(kind, record[id_field], record)
    plans: dict[str, list[Record]] = _read(data_dir, "plans.json")
    for plan in plans["plans"]:
        store.save(PLANS, plan["plan"], plan)
    for add_on in plans["add_ons"]:
        store.save(ADD_ONS, add_on["add_on"], add_on)
    store.save(COMPANY, COMPANY, _read(data_dir, "company.json"))
    claims = ClaimRepository(db, EventRepository(db))
    claim_records: list[Record] = _read(data_dir, "claims.json")
    for claim in claim_records:
        claims.add_if_missing(claim)

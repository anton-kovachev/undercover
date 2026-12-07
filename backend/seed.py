"""Loads the business data into the database."""

import json
from pathlib import Path
from typing import Any

from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.configuration import ConfigurationRepository, load_models, load_settings
from backend.database import Database, Record
from backend.evaluations import EvaluationRepository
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
    ConfigurationRepository(db).seed(
        (data_dir.parent / "backend" / "instructions.md").read_text(encoding="utf-8"),
        (data_dir / "improver_recipe.md").read_text(encoding="utf-8"),
        load_models(data_dir),
        load_settings(data_dir),
    )
    claims = ClaimRepository(db, EventRepository(db), SourceRepository(db))
    claim_records: list[Record] = _read(data_dir, "claims.json")
    security_dir = data_dir / "security"
    if security_dir.exists():
        for kind, file_name, id_field in (
            (POLICIES, "policies.json", "policy_id"),
            (CUSTOMERS, "customers.json", "customer_id"),
        ):
            for record in _read(security_dir, file_name):
                store.save(kind, record[id_field], record)
        claim_records.extend(_read(security_dir, "claims.json"))
    for claim in claim_records:
        claims.add_if_missing(claim)
    evaluation_data = data_dir / "evals"
    if evaluation_data.exists():
        evaluations = EvaluationRepository(db)
        queue_decisions: list[Record] = _read(evaluation_data, "decisions.json")
        held_claims = {
            str(record["claim_id"]): record
            for record in _read(evaluation_data, "held_out_claims.json")
        }
        held_decisions: list[Record] = _read(evaluation_data, "held_out_decisions.json")
        evaluations.seed_set("evaluation", queue_decisions, {})
        evaluations.seed_set("held_out", held_decisions, held_claims)

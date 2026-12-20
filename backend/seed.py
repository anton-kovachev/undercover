"""Loads the business data into the database."""

import json
from pathlib import Path
from typing import Any

import yaml

from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.configuration import ConfigurationRepository, load_models, load_settings
from backend.database import Database, Record
from backend.documents import DocumentRepository
from backend.evaluations import EvaluationRepository
from backend.payout import load_plan_rules
from backend.reference import (
    ADD_ONS,
    COMPANY,
    CUSTOMERS,
    HANDLERS,
    PAYOUT_RULES,
    PLANS,
    POLICIES,
    ReferenceStore,
)
from backend.settings import DATA_DIR
from backend.settings import load_settings as load_app_settings

REFERENCE_FILES: dict[str, tuple[str, str]] = {
    POLICIES: ("policies.json", "policy_id"),
    CUSTOMERS: ("customers.json", "customer_id"),
    HANDLERS: ("handlers.json", "handler_id"),
}


def _read(data_dir: Path, name: str) -> Any:
    return json.loads((data_dir / name).read_text(encoding="utf-8"))


def _load_context(db: Database, store: ReferenceStore, context_dir: Path) -> None:
    """Load the plans and the two documents from the governed files."""
    plans = yaml.safe_load((context_dir / "plans.yaml").read_text(encoding="utf-8"))
    for plan in plans["plans"]:
        store.save(PLANS, plan["plan"], plan)
    for add_on in plans["add_ons"]:
        store.save(ADD_ONS, add_on["add_on"], add_on)
    store.save(
        PAYOUT_RULES,
        PAYOUT_RULES,
        {"deductible_applies_to": plans["deductible_applies_to"]},
    )
    DocumentRepository(db).load(context_dir)


def load_plan_rules_from_store(store: ReferenceStore) -> None:
    """Point the payout rules at the plans the store holds."""
    rules = store.get_raw(PAYOUT_RULES, PAYOUT_RULES) or {}
    load_plan_rules(
        store.all_raw(PLANS),
        store.all_raw(ADD_ONS),
        list(rules.get("deductible_applies_to", [])),
    )


def seed(db: Database, data_dir: Path) -> None:
    """Load the claims queue and reference records; safe to run on every start."""
    store = ReferenceStore(db)
    for kind, (file_name, id_field) in REFERENCE_FILES.items():
        records: list[Record] = _read(data_dir, file_name)
        for record in records:
            store.save(kind, record[id_field], record)
    context_dir = data_dir.parent / "context"
    if context_dir.is_dir():
        _load_context(db, store, context_dir)
    load_plan_rules_from_store(store)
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


def main() -> None:
    """Seed the configured database from data/ and context/, without serving."""
    settings = load_app_settings()
    database = settings.database_url or settings.database_path
    if not database:
        raise RuntimeError("DATABASE_URL must name a database to seed.")
    db = Database(database)
    try:
        seed(db, DATA_DIR)
    finally:
        db.close()


if __name__ == "__main__":
    main()

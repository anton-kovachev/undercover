from backend.database import POSTGRES_SCHEMA


def test_postgres_schema_upgrades_existing_claims_table() -> None:
    assert (
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS recovery_status TEXT"
        in POSTGRES_SCHEMA
    )
    assert (
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS last_checkpoint_at TEXT"
        in POSTGRES_SCHEMA
    )


def test_postgres_schema_creates_all_application_tables() -> None:
    for table in (
        "claims",
        "reference",
        "events",
        "payments",
        "harness_runs",
        "harness_todos",
        "harness_activity",
        "claim_harness",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in POSTGRES_SCHEMA

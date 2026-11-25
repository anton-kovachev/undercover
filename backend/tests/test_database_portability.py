from backend.database import Database


def test_postgres_sql_translates_repository_dialect() -> None:
    translated = Database._postgres_sql(
        "INSERT OR IGNORE INTO claims (claim_id) VALUES (?)"
    )
    assert "%s" in translated
    assert "OR IGNORE" not in translated
    assert "ON CONFLICT (claim_id) DO NOTHING" in translated


def test_postgres_reference_upsert_is_idempotent() -> None:
    translated = Database._postgres_sql(
        "INSERT OR REPLACE INTO reference (kind, key, data) VALUES (?, ?, ?)"
    )
    assert "ON CONFLICT (kind, key)" in translated


def test_postgres_ignore_insert_is_idempotent_for_usage_records() -> None:
    translated = Database._postgres_sql(
        "INSERT OR IGNORE INTO model_usage (usage_id) VALUES (?)"
    )
    assert "ON CONFLICT DO NOTHING" in translated

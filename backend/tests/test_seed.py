from pathlib import Path

from fastapi.testclient import TestClient

from backend import payout
from backend.database import Database
from backend.documents import CLAIMS_MANUAL, POLICY_WORDING, DocumentRepository
from backend.main import create_app
from backend.seed import seed
from backend.settings import DATA_DIR, Environment, Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ANSWER_KEY = "ev" + "als"


def test_seeding_twice_keeps_one_copy() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    seed(db, DATA_DIR)
    assert db.fetch_one("SELECT COUNT(*) AS n FROM claims")["n"] == 26  # type: ignore[index]
    security_claim = db.fetch_one(
        "SELECT claim_id FROM claims WHERE claim_id = ?", ("CLM-1901",)
    )
    assert security_claim is not None
    evaluation_copies = db.fetch_one(
        "SELECT COUNT(*) AS n FROM evaluation_claims WHERE source_claim_id = ?",
        ("CLM-1901",),
    )
    assert evaluation_copies is not None
    assert evaluation_copies["n"] == 0
    db.close()


def test_restart_keeps_progress_and_does_not_duplicate(tmp_path: Path) -> None:
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=str(tmp_path / "restart.db"),
        backend_url="http://testserver",
        log_level="WARNING",
        allow_sqlite=True,
    )
    app = create_app(settings)
    with TestClient(app):
        app.state.db.execute(
            "UPDATE claims SET status = 'in_progress' WHERE claim_id = 'CLM-1001'"
        )
    with TestClient(create_app(settings)) as second:
        claims = second.get("/api/claims").json()
    assert len(claims) == 26
    assert claims[0]["status"] == "in_progress"


def test_the_answer_key_is_never_read() -> None:
    sources = [
        path
        for folder in ("backend", "agent")
        for path in (PROJECT_ROOT / folder).rglob("*")
        if path.suffix in {".py", ".md"}
        and "tests" not in path.parts
        and path.name != "seed.py"
    ]
    assert sources
    assert [path for path in sources if ANSWER_KEY in path.read_text()] == []


def test_seed_stores_evaluation_answer_keys_separately() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    evaluation_row = db.fetch_one(
        "SELECT COUNT(*) AS n FROM evaluation_sets WHERE set_label = 'evaluation'"
    )
    assert evaluation_row is not None
    assert evaluation_row["n"] == 25
    tiny_row = db.fetch_one(
        "SELECT COUNT(*) AS n FROM evaluation_sets "
        "WHERE set_label = 'held_out' AND tiny = 1"
    )
    assert tiny_row is not None
    assert tiny_row["n"] == 5
    db.close()


def test_seeding_loads_the_governed_plans_and_documents() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    documents = DocumentRepository(db)
    assert documents.version(CLAIMS_MANUAL) == "2026.2"
    assert documents.text(POLICY_WORDING) is not None
    assert "---" not in (documents.text(CLAIMS_MANUAL) or "")[:10]
    assert set(payout.PLANS) == {"economy", "premium", "first"}
    assert payout.DEDUCTIBLE_BENEFITS == ["baggage", "emergency_medical"]
    db.close()

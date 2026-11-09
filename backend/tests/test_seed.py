from pathlib import Path

from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import create_app
from backend.seed import seed
from backend.settings import DATA_DIR, Environment, Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ANSWER_KEY = "ev" + "als"


def test_seeding_twice_keeps_one_copy() -> None:
    db = Database(":memory:")
    seed(db, DATA_DIR)
    seed(db, DATA_DIR)
    assert db.fetch_one("SELECT COUNT(*) AS n FROM claims")["n"] == 25  # type: ignore[index]
    db.close()


def test_restart_keeps_progress_and_does_not_duplicate(tmp_path: Path) -> None:
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=str(tmp_path / "restart.db"),
        backend_url="http://testserver",
        log_level="WARNING",
    )
    app = create_app(settings)
    with TestClient(app):
        app.state.db.execute(
            "UPDATE claims SET status = 'in_progress' WHERE claim_id = 'CLM-1001'"
        )
    with TestClient(create_app(settings)) as second:
        claims = second.get("/api/claims").json()
    assert len(claims) == 25
    assert claims[0]["status"] == "in_progress"


def test_the_answer_key_is_never_read() -> None:
    sources = [
        path
        for folder in ("backend", "agent")
        for path in (PROJECT_ROOT / folder).rglob("*")
        if path.suffix in {".py", ".md"} and "tests" not in path.parts
    ]
    assert sources
    assert [path for path in sources if ANSWER_KEY in path.read_text()] == []

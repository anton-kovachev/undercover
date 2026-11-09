from fastapi.testclient import TestClient

from backend.main import create_app
from backend.settings import Settings


def test_run_starts_the_agent_in_the_background(settings: Settings) -> None:
    runs: list[tuple[str, str]] = []
    app = create_app(
        settings, runner=lambda claim, thread: runs.append((claim, thread))
    )
    with TestClient(app) as client:
        response = client.post("/api/claims/CLM-1001/run")
        assert response.status_code == 200
        body = response.json()
        assert body["claim_id"] == "CLM-1001"
        assert body["thread_id"].startswith("CLM-1001-")
        assert runs == [("CLM-1001", body["thread_id"])]
        assert client.get("/api/claims/CLM-1001").json()["status"] == "in_progress"


def test_run_twice_is_a_conflict(client: TestClient) -> None:
    assert client.post("/api/claims/CLM-1001/run").status_code == 200
    assert client.post("/api/claims/CLM-1001/run").status_code == 409


def test_run_on_an_unknown_claim_is_not_found(client: TestClient) -> None:
    assert client.post("/api/claims/CLM-9999/run").status_code == 404

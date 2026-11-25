import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.settings import Environment, Settings

SECRET = "test-secret"  # noqa: S105


def _token(email: str) -> str:
    return jwt.encode(
        {"sub": email, "email": email, "aud": "authenticated"},
        SECRET,
        algorithm="HS256",
    )


def _app() -> FastAPI:
    return create_app(
        Settings(
            environment=Environment.DEVELOPMENT,
            database_path=":memory:",
            backend_url="http://testserver",
            log_level="WARNING",
            allow_sqlite=True,
            auth_enabled=True,
            **{"auth_jwt_secret": SECRET},
        ),
        runner=lambda claim_id, thread_id: None,
    )


def _settings() -> dict[str, object]:
    return {
        "approval_limit": 1000,
        "minimum_accuracy": 0.8,
        "minimum_grade": 1.0,
        "accuracy_noise": 0.02,
        "grade_noise": 0.1,
        "cost_noise": 0.0001,
        "time_noise": 1.0,
        "accuracy_tolerance": 0.05,
        "grade_tolerance": 0.2,
        "cost_tolerance": 0.25,
        "time_tolerance": 0.25,
        "round_budget": 2.0,
        "evaluation_concurrency": 10,
    }


def test_seed_creates_configuration_recipe_models_and_settings() -> None:
    with TestClient(_app()) as client:
        configuration = client.get("/api/configuration").json()
        recipes = client.get("/api/recipes").json()
        settings = client.get("/api/settings").json()
    assert configuration[0]["version"] == 1
    assert configuration[0]["is_current"] is True
    assert recipes[0]["version"] == 1
    assert settings["settings"]["approval_limit"] == 1000
    assert settings["models"]


def test_senior_handler_can_update_settings() -> None:
    with TestClient(_app()) as client:
        response = client.put(
            "/api/settings",
            json={**_settings(), "approval_limit": 1250},
            headers={
                "Authorization": f"Bearer {_token('dana.whitfield@undercover.example')}"
            },
        )
        current = client.get("/api/settings").json()
    assert response.status_code == 200
    assert current["settings"]["approval_limit"] == 1250
    assert current["audit"][0]["handler_id"] == "HND-01"


def test_regular_handler_cannot_update_settings() -> None:
    with TestClient(_app()) as client:
        response = client.put(
            "/api/settings",
            json=_settings(),
            headers={
                "Authorization": (
                    f"Bearer {_token('marcus.oyelaran@undercover.example')}"
                )
            },
        )
    assert response.status_code == 403


def test_run_configuration_has_no_scores_and_instructions_follow_current() -> None:
    with TestClient(_app()) as client:
        run = client.get("/api/configuration/1/run").json()
        assert set(run) == {"version", "instructions", "model", "reasoning_effort"}
        current = client.get("/api/configuration/current/run").json()
        assert client.get("/api/instructions").json()["text"] == current["instructions"]
        assert client.get("/api/configuration/99/run").status_code == 404

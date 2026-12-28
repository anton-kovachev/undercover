import jwt
import pytest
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
            api_key="test-agent-key",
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


def test_seed_creates_configuration_recipe_models_and_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MODEL_NAME", raising=False)
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        configuration = client.get("/api/configuration").json()
        recipes = client.get("/api/recipes").json()
        settings = client.get("/api/settings").json()
    assert configuration[0]["version"] == 1
    assert configuration[0]["is_current"] is True
    assert configuration[0]["model"] == "deepseek/deepseek-v4.1-flash"
    assert configuration[0]["reasoning_effort"] == "low"
    assert recipes[0]["version"] == 1
    assert settings["settings"]["approval_limit"] == 1000
    assert {
        "model": "deepseek/deepseek-v4.1-flash",
        "reasoning_efforts": ["low"],
        "input_price": 0.3,
        "output_price": 1.2,
    } in settings["models"]


def test_model_name_seeds_the_sole_free_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        configuration = client.get("/api/configuration").json()
        settings = client.get("/api/settings").json()
    assert configuration[0]["model"] == "openrouter/free"
    assert configuration[0]["reasoning_effort"] == "default"
    assert settings["models"] == [
        {
            "model": "openrouter/free",
            "reasoning_efforts": ["default"],
            "input_price": 0,
            "output_price": 0,
        }
    ]


def test_senior_handler_can_update_settings() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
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
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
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


def test_senior_handler_can_create_an_approved_configuration_version() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        response = client.post(
            "/api/configuration",
            json={
                "instructions": "Revised claim-agent instructions.",
                "model": "openai/gpt-6-luna",
                "reasoning_effort": "low",
                "change_summary": "Tightened the payout wording",
            },
            headers={
                "Authorization": f"Bearer {_token('dana.whitfield@undercover.example')}"
            },
        )
        current = client.get("/api/configuration/current").json()
    assert response.status_code == 200
    created = response.json()
    assert created["version"] == 2
    assert created["is_current"] is True
    assert created["approved_by"] == "HND-01"
    assert current["version"] == 2


def test_regular_handler_cannot_create_a_configuration_version() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        response = client.post(
            "/api/configuration",
            json={
                "instructions": "Revised claim-agent instructions.",
                "model": "openai/gpt-6-luna",
                "reasoning_effort": "low",
                "change_summary": "Tightened the payout wording",
            },
            headers={
                "Authorization": (
                    f"Bearer {_token('marcus.oyelaran@undercover.example')}"
                )
            },
        )
    assert response.status_code == 403


def test_a_disallowed_model_is_refused_for_a_new_configuration_version() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        response = client.post(
            "/api/configuration",
            json={
                "instructions": "Revised claim-agent instructions.",
                "model": "not-a-real-model",
                "reasoning_effort": "low",
                "change_summary": "Tightened the payout wording",
            },
            headers={
                "Authorization": f"Bearer {_token('dana.whitfield@undercover.example')}"
            },
        )
    assert response.status_code == 409


def test_senior_handler_can_create_an_approved_recipe_version() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        response = client.post(
            "/api/recipes",
            json={
                "recipe": "# Revised recipe\n\nTry harder.",
                "change_summary": "Sharpened the goals",
            },
            headers={
                "Authorization": f"Bearer {_token('dana.whitfield@undercover.example')}"
            },
        )
        recipes = client.get("/api/recipes").json()
    assert response.status_code == 200
    created = response.json()
    assert created["version"] == 2
    assert created["is_current"] is True
    assert any(r["version"] == 2 and r["is_current"] for r in recipes)


def test_run_configuration_has_no_scores_and_instructions_follow_current() -> None:
    with TestClient(_app(), headers={"X-API-Key": "test-agent-key"}) as client:
        run = client.get("/api/configuration/1/run").json()
        assert set(run) == {"version", "instructions", "model", "reasoning_effort"}
        current = client.get("/api/configuration/current/run").json()
        assert client.get("/api/instructions").json()["text"] == current["instructions"]
        assert client.get("/api/configuration/99/run").status_code == 404

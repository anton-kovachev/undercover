from collections.abc import Iterator

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.settings import Environment, Settings


@pytest.fixture
def auth_settings() -> Settings:  # noqa: S105
    return Settings(
        environment=Environment.DEVELOPMENT,
        database_path=":memory:",
        backend_url="http://testserver",
        log_level="WARNING",
        allow_sqlite=True,
        auth_enabled=True,
        **{"auth_jwt_secret": "test-secret"},
    )


@pytest.fixture
def auth_app(auth_settings: Settings) -> FastAPI:
    return create_app(
        auth_settings,
        runner=lambda claim_id, thread_id: None,
        dispatch_runner=lambda concurrency: {
            "status": "started",
            "run_id": f"RUN-{concurrency}",
        },
    )


@pytest.fixture
def auth_client(auth_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(auth_app) as client:
        yield client


def token(email: str, subject: str = "user-1") -> str:
    return jwt.encode(
        {"sub": subject, "email": email, "aud": "authenticated"},
        "test-secret",
        algorithm="HS256",
    )


def test_handler_action_requires_a_token(auth_client: TestClient) -> None:
    response = auth_client.post("/api/dispatches", json={"concurrency": 1})
    assert response.status_code == 401


def test_registered_handler_can_start_dispatch(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/dispatches",
        json={"concurrency": 3},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json() == {"status": "started", "run_id": "RUN-3"}


def test_unknown_handler_email_is_forbidden(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/dispatches",
        json={"concurrency": 1},
        headers={"Authorization": f"Bearer {token('unknown@example.com')}"},
    )
    assert response.status_code == 403


def test_only_senior_handler_can_start_improvement_round(
    auth_client: TestClient,
) -> None:
    response = auth_client.post(
        "/api/improvement/rounds",
        json={"reason": "Improve claim explanations"},
        headers={
            "Authorization": f"Bearer {token('marcus.oyelaran@undercover.example')}"
        },
    )
    assert response.status_code == 403

    response = auth_client.post(
        "/api/improvement/rounds",
        json={"reason": "Improve claim explanations"},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "running"


def _start_round_and_proposal(auth_client: TestClient) -> str:
    """Start a round as a senior handler and add a pending configuration proposal."""
    started = auth_client.post(
        "/api/improvement/rounds",
        json={"reason": "Improve claim explanations"},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert started.status_code == 200
    round_id = started.json()["round_id"]
    proposed = auth_client.post(
        f"/api/improvement/rounds/{round_id}/proposals/configuration",
        json={
            "instructions": "Decide claims fairly.\nAsk for receipts over $500.",
            "model": "openai/gpt-6-luna",
            "reasoning_effort": "medium",
            "change_summary": "Ask for receipts over $500",
            "reason": "Receipts were missed on several claims",
        },
    )
    assert proposed.status_code == 200
    return proposed.json()["proposal_id"]


def test_only_senior_handler_can_decide_an_improvement_proposal(
    auth_client: TestClient,
) -> None:
    proposal_id = _start_round_and_proposal(auth_client)

    response = auth_client.post(
        f"/api/improvement/proposals/{proposal_id}/decision",
        json={"approved": True, "reason": "Looks right"},
        headers={
            "Authorization": f"Bearer {token('marcus.oyelaran@undercover.example')}"
        },
    )
    assert response.status_code == 403

    response = auth_client.post(
        f"/api/improvement/proposals/{proposal_id}/decision",
        json={"approved": True, "reason": "Looks right"},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "approved"


def test_a_junior_handlers_rejection_is_not_recorded(
    auth_client: TestClient,
) -> None:
    """A 403 from a junior handler must not leave the proposal decided."""
    proposal_id = _start_round_and_proposal(auth_client)

    auth_client.post(
        f"/api/improvement/proposals/{proposal_id}/decision",
        json={"approved": False, "reason": "I don't like it"},
        headers={
            "Authorization": f"Bearer {token('marcus.oyelaran@undercover.example')}"
        },
    )

    response = auth_client.get(f"/api/improvement/proposals/{proposal_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "pending"


def test_only_senior_handler_can_stop_an_improvement_round(
    auth_client: TestClient,
) -> None:
    started = auth_client.post(
        "/api/improvement/rounds",
        json={"reason": "Improve claim explanations"},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    round_id = started.json()["round_id"]

    response = auth_client.post(
        f"/api/improvement/rounds/{round_id}/stop",
        headers={
            "Authorization": f"Bearer {token('marcus.oyelaran@undercover.example')}"
        },
    )
    assert response.status_code == 403

    response = auth_client.post(
        f"/api/improvement/rounds/{round_id}/stop",
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "stopped"

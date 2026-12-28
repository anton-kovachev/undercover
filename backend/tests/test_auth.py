from collections.abc import Iterator
from typing import Any, cast

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import invocation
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
        api_key="test-agent-key",
        **{"auth_jwt_secret": "test-secret"},
    )


@pytest.fixture
def auth_app(auth_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        invocation,
        "invoke_agent",
        lambda payload: calls.append(payload) or {"accepted": True},
    )
    app = create_app(
        auth_settings,
        runner=lambda claim_id, thread_id: None,
        dispatch_runner=lambda concurrency: {
            "status": "started",
            "run_id": f"RUN-{concurrency}",
        },
    )
    app.state.test_invocations = calls
    return app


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


def test_handler_action_rejects_agent_key_alone(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/dispatches",
        json={"concurrency": 1},
        headers={"X-API-Key": "test-agent-key"},
    )
    assert response.status_code == 401


def test_invalid_copilot_token_logs_safe_auth_category(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING")
    invalid_token = jwt.encode(
        {
            "sub": "user-1",
            "email": "dana.whitfield@undercover.example",
            "aud": "authenticated",
        },
        "wrong-secret",
        algorithm="HS256",
    )
    request_id = "123e4567-e89b-12d3-a456-426614174000"

    response = auth_client.get(
        "/api/copilot/identity",
        headers={
            "Authorization": f"Bearer {invalid_token}",
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 401
    assert "copilot_auth_rejected" in caplog.text
    assert "invalid_signature" in caplog.text
    assert request_id in caplog.text
    assert invalid_token not in caplog.text


def test_expired_copilot_token_is_distinguished_in_auth_logs(
    auth_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING")
    expired_token = jwt.encode(
        {
            "sub": "user-1",
            "email": "dana.whitfield@undercover.example",
            "aud": "authenticated",
            "exp": 1,
        },
        "test-secret",
        algorithm="HS256",
    )

    response = auth_client.get(
        "/api/copilot/identity",
        headers={"Authorization": f"Bearer {expired_token}"},
    )

    assert response.status_code == 401
    assert "copilot_auth_rejected" in caplog.text
    assert '"reason":"expired"' in caplog.text
    assert expired_token not in caplog.text


def test_capped_dispatch_requires_a_signed_in_handler(auth_client: TestClient) -> None:
    path = "/api/dispatches/capped"
    assert auth_client.post(path, json={"claim_cap": 1}).status_code == 401
    assert (
        auth_client.post(
            path, json={"claim_cap": 1}, headers={"X-API-Key": "test-agent-key"}
        ).status_code
        == 401
    )
    response = auth_client.post(
        path,
        json={"claim_cap": 1},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "started"


def test_snapshot_dispatch_requires_a_signed_in_handler(
    auth_client: TestClient,
) -> None:
    path = "/api/dispatches/snapshot-batch"
    assert auth_client.post(path, json={"claim_ids": ["CLM-1001"]}).status_code == 401
    assert (
        auth_client.post(
            path,
            json={"claim_ids": ["CLM-1001"]},
            headers={"X-API-Key": "test-agent-key"},
        ).status_code
        == 401
    )
    response = auth_client.post(
        path,
        json={"claim_ids": ["CLM-1001"]},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "started"


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong-key"}])
def test_agent_route_rejects_missing_or_wrong_key(
    auth_client: TestClient, headers: dict[str, str]
) -> None:
    response = auth_client.post(
        "/api/claims/CLM-1001/events",
        json={"kind": "test", "message": "test"},
        headers=headers,
    )
    assert response.status_code == 401


def test_agent_route_accepts_the_right_key(auth_client: TestClient) -> None:
    headers = {"X-API-Key": "test-agent-key"}
    started = auth_client.post("/api/claims/CLM-1001/start-direct", headers=headers)
    assert started.status_code == 200
    response = auth_client.post(
        "/api/claims/CLM-1001/events",
        json={
            "kind": "test",
            "message": "test",
            "claim_lease_token": started.json()["claim_lease_token"],
        },
        headers=headers,
    )
    assert response.status_code == 200


def test_shared_read_accepts_key_or_handler_but_not_neither(
    auth_client: TestClient,
) -> None:
    assert auth_client.get("/api/claims/CLM-1001").status_code == 401
    assert (
        auth_client.get(
            "/api/claims/CLM-1001",
            headers={"X-API-Key": "test-agent-key"},
        ).status_code
        == 200
    )
    assert (
        auth_client.get(
            "/api/claims/CLM-1001",
            headers={
                "Authorization": (
                    f"Bearer {token('dana.whitfield@undercover.example')}"
                )
            },
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "path",
    ["/api/claims/customer-identities", "/api/claims/CLM-1001/customer-identity"],
)
def test_customer_identity_requires_handler(auth_client: TestClient, path: str) -> None:
    assert auth_client.get(path).status_code == 401
    assert (
        auth_client.get(path, headers={"X-API-Key": "test-agent-key"}).status_code
        == 401
    )
    assert (
        auth_client.get(
            path,
            headers={"Authorization": f"Bearer {token('unknown@example.com')}"},
        ).status_code
        == 403
    )
    response = auth_client.get(
        path,
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200


def test_memory_cleanup_requires_handler(auth_client: TestClient) -> None:
    path = "/api/claims/CLM-1001/memory-cleanup"
    assert auth_client.get(path).status_code == 401
    assert (
        auth_client.get(path, headers={"X-API-Key": "test-agent-key"}).status_code
        == 401
    )
    assert (
        auth_client.get(
            path,
            headers={
                "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
            },
        ).status_code
        == 200
    )


def test_registered_handler_can_start_dispatch(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/dispatches",
        json={"concurrency": 3},
        headers={
            "Authorization": f"Bearer {token('dana.whitfield@undercover.example')}"
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "started"
    assert response.json()["run_id"].startswith("RUN-")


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
    lease_token = cast(Any, auth_client.app).state.test_invocations[-1]["lease_token"]
    proposed = auth_client.post(
        f"/api/improvement/rounds/{round_id}/proposals/configuration",
        json={
            "instructions": "Decide claims fairly.\nAsk for receipts over $500.",
            "model": "openai/gpt-6-luna",
            "reasoning_effort": "medium",
            "change_summary": "Ask for receipts over $500",
            "reason": "Receipts were missed on several claims",
            "lease_token": lease_token,
        },
        headers={"X-API-Key": "test-agent-key"},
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

    response = auth_client.get(
        f"/api/improvement/proposals/{proposal_id}",
        headers={"X-API-Key": "test-agent-key"},
    )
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


@pytest.mark.parametrize("path", ["run", "retry"])
def test_claim_run_and_retry_are_handler_actions(
    auth_client: TestClient, path: str
) -> None:
    key = {"X-API-Key": "test-agent-key"}
    url = f"/api/claims/CLM-1001/{path}"
    assert auth_client.post(url, headers=key).status_code == 401

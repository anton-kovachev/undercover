"""Runtime initialization and authentication without AWS or a database."""

import subprocess
import sys
import threading
from collections.abc import Callable

import pytest
from starlette.testclient import TestClient

from agent import entrypoint


def test_import_does_not_open_aws_clients_or_database_pools() -> None:
    code = """
from unittest.mock import patch
with patch("boto3.client", side_effect=AssertionError("AWS client opened")), \\
     patch("psycopg_pool.ConnectionPool", side_effect=AssertionError("pool opened")):
    import agent.entrypoint
"""
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_runtime_fetches_credentials_once_and_accepts_without_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entrypoint._initialized.clear()
    providers = {f"provider-{name}": f"value-{name}" for name in entrypoint.CREDENTIALS}
    for name in entrypoint.CREDENTIALS:
        monkeypatch.setenv(f"AGENTCORE_CREDENTIAL_{name}_NAME", f"provider-{name}")
        monkeypatch.delenv(name, raising=False)
    calls: list[str] = []
    pool_calls: list[bool] = []
    finished = threading.Event()

    def identity(
        *, provider_name: str
    ) -> Callable[[Callable[..., str]], Callable[[], str]]:
        def decorate(func: Callable[..., str]) -> Callable[[], str]:
            def fetch() -> str:
                calls.append(provider_name)
                return func(api_key=providers[provider_name])

            return fetch

        return decorate

    monkeypatch.setattr(entrypoint, "requires_api_key", identity)
    monkeypatch.setattr(
        entrypoint, "_open_checkpoint_pool", lambda: pool_calls.append(True)
    )
    monkeypatch.setattr(
        entrypoint, "_prepare", lambda _payload: entrypoint.Work(finished.set)
    )
    try:
        with TestClient(entrypoint.app, raise_server_exceptions=False) as client:
            assert client.post("/invocations", json={"operation": "health"}).json() == {
                "healthy": True
            }
            response = client.post(
                "/invocations",
                json={"operation": "work_run", "run_id": "RUN-1", "lease_token": "T"},
            )
            assert response.json() == {"accepted": True}
            assert finished.wait(5)
            for _ in range(500):
                if client.get("/ping").json()["status"] == "Healthy":
                    break
                threading.Event().wait(0.01)
            else:
                pytest.fail("work did not finish")
        assert calls == list(providers)
        assert pool_calls == [True]
        for name in entrypoint.CREDENTIALS:
            assert entrypoint.os.environ[name] == f"value-{name}"
    finally:
        entrypoint._initialized.clear()


def test_runtime_identity_failure_does_not_publish_partial_values_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entrypoint._initialized.clear()
    for name in entrypoint.CREDENTIALS:
        monkeypatch.setenv(f"AGENTCORE_CREDENTIAL_{name}_NAME", name)
        monkeypatch.delenv(name, raising=False)
    calls: list[str] = []
    fail = True

    def identity(
        *, provider_name: str
    ) -> Callable[[Callable[..., str]], Callable[[], str]]:
        def decorate(func: Callable[..., str]) -> Callable[[], str]:
            def fetch() -> str:
                nonlocal fail
                calls.append(provider_name)
                if provider_name == "UNDERCOVER_API_KEY" and fail:
                    fail = False
                    raise RuntimeError("Identity unavailable")
                return func(api_key=f"value-{provider_name}")

            return fetch

        return decorate

    monkeypatch.setattr(entrypoint, "requires_api_key", identity)
    monkeypatch.setattr(entrypoint, "_open_checkpoint_pool", lambda: None)
    try:
        with TestClient(entrypoint.app, raise_server_exceptions=False) as client:
            response = client.post("/invocations", json={"operation": "health"})
            assert response.status_code == 500
            assert not entrypoint._initialized.is_set()
            assert all(
                name not in entrypoint.os.environ for name in entrypoint.CREDENTIALS
            )
            assert client.post("/invocations", json={"operation": "health"}).json() == {
                "healthy": True
            }
        assert calls == [
            "OPENROUTER_API_KEY",
            "UNDERCOVER_API_KEY",
            *entrypoint.CREDENTIALS,
        ]
    finally:
        entrypoint._initialized.clear()

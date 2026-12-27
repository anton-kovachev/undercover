"""Focused tests for the secure deployment boundary."""

from http import HTTPStatus
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import DashboardFiles, handler
from backend.settings import load_settings


def test_agent_openapi_contains_only_the_claim_agent_operations(
    client: TestClient,
) -> None:
    """The Gateway document must not expose dashboard or improver routes."""
    response = client.get("/api/agent/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    operation_ids = {
        operation["operationId"]
        for path in schema["paths"].values()
        for operation in path.values()
    }
    assert operation_ids == {
        "get_claim",
        "get_policy",
        "get_claim_history",
        "calculate_payout",
        "record_decision",
        "pay_claim",
    }
    assert "servers" not in schema
    assert "/api/claims/customer-identities" not in schema["paths"]
    assert "/api/claims/{claim_id}/customer-identity" not in schema["paths"]
    claim = client.get("/api/claims/CLM-1001").json()
    assert "customer_name" not in claim
    assert "email" not in claim
    assert "phone" not in claim


def test_lambda_health_handler_does_not_run_application_lifespan() -> None:
    """The Function URL handler can answer health without a database startup."""
    event = {
        "version": "2.0",
        "routeKey": "GET /api/health",
        "rawPath": "/api/health",
        "rawQueryString": "",
        "headers": {"host": "example.com"},
        "requestContext": {
            "http": {
                "method": "GET",
                "path": "/api/health",
                "sourceIp": "127.0.0.1",
                "userAgent": "test",
            }
        },
        "isBase64Encoded": False,
    }
    result = cast(Any, handler)(event, None)
    assert result["statusCode"] == 200


def test_lambda_database_connection_is_fresh_and_unprepared(
    monkeypatch: Any,
) -> None:
    """Lambda requests use raw transaction-pooler connections."""
    calls: list[dict[str, object]] = []

    class FakeCursor:
        description = None

        def fetchone(self) -> None:
            return None

        def fetchall(self) -> list[object]:
            return []

    class FakeTransaction:
        def __enter__(self) -> "FakeTransaction":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    class FakeConnection:
        def __enter__(self) -> "FakeConnection":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, *_: object, **__: object) -> FakeCursor:
            return FakeCursor()

        def transaction(self) -> FakeTransaction:
            return FakeTransaction()

    def connect(*_: object, **kwargs: object) -> FakeConnection:
        calls.append(kwargs)
        return FakeConnection()

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "undercover-test")
    monkeypatch.setattr("backend.database.psycopg.connect", connect)
    database = Database("postgresql://example.test/db")
    database.fetch_one("SELECT 1")
    database.fetch_all("SELECT 1")

    assert len(calls) == 3
    assert all(call["autocommit"] is True for call in calls)
    assert all(call["prepare_threshold"] is None for call in calls)
    assert all(call["options"] == "-c search_path=undercover" for call in calls)


def test_dashboard_files_serve_exported_pages_and_dynamic_detail_shell(
    tmp_path: Path,
) -> None:
    """Static hosting serves built routes and the shell only for detail IDs."""
    (tmp_path / "index.html").write_text("<html>UnderCover</html>", encoding="utf-8")
    (tmp_path / "instructions.html").write_text(
        "<html>Instructions</html>", encoding="utf-8"
    )
    (tmp_path / "claims").mkdir()
    (tmp_path / "claims" / "CLM-1001.html").write_text(
        "<html>Claim page</html>", encoding="utf-8"
    )
    app = FastAPI()
    app.mount("/", DashboardFiles(directory=tmp_path, html=True))

    with TestClient(app) as client:
        assert client.get("/").text == "<html>UnderCover</html>"
        assert client.get("/instructions").text == "<html>Instructions</html>"
        assert client.get("/claims/CLM-1001").text == "<html>Claim page</html>"
        assert client.get("/claims/EVAL-COPY-1").text == "<html>UnderCover</html>"
        assert client.get("/scoreboard/EVAL-1/").text == "<html>UnderCover</html>"


def test_dashboard_files_do_not_mask_missing_files_or_unknown_routes(
    tmp_path: Path,
) -> None:
    """Missing assets and unrelated paths remain HTTP 404 responses."""
    (tmp_path / "index.html").write_text("<html>UnderCover</html>", encoding="utf-8")
    app = FastAPI()
    app.mount("/", DashboardFiles(directory=tmp_path, html=True))

    with TestClient(app) as client:
        for path in ("/_next/static/missing.js", "/unknown/path"):
            response = client.get(path)
            assert response.status_code == HTTPStatus.NOT_FOUND
            assert response.text != "<html>UnderCover</html>"


def test_server_auth_settings_use_the_documented_supabase_variables() -> None:
    """Server authentication accepts the private and public URL names."""
    private = load_settings(
        {
            "APP_ENV": "production",
            "SUPABASE_URL": "https://private.example",
            "NEXT_PUBLIC_SUPABASE_URL": "https://public.example",
        }
    )
    fallback = load_settings(
        {
            "APP_ENV": "production",
            "NEXT_PUBLIC_SUPABASE_URL": "https://public.example",
        }
    )

    assert private.supabase_url == "https://private.example"
    assert fallback.supabase_url == "https://public.example"

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import create_app
from backend.payout import load_plan_rules
from backend.settings import Environment, Settings


def pytest_configure() -> None:
    """Keep test collection from loading a developer's .env file."""
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"


@pytest.fixture(autouse=True)
def isolate_external_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests opt in explicitly to any external-service configuration."""
    for name in (
        "UNDERCOVER_AGENT_RUNTIME",
        "UNDERCOVER_GATEWAY_URL",
        "UNDERCOVER_CONTEXT",
        "UNDERCOVER_MEMORY_BUCKET",
        "UNDERCOVER_MEMORY_VECTOR_BUCKET",
        "UNDERCOVER_MEMORY_INDEX",
        "UNDERCOVER_MEMORY_ENDPOINT",
        "UNDERCOVER_MEMORY_DIMENSION",
        "UNDERCOVER_ITEM_MEMORY_INDEX",
        "DATABASE_URL",
        "MODEL_NAME",
        "OPENROUTER_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BACKEND_URL", "http://testserver")
    monkeypatch.setenv("UNDERCOVER_AGENT", "http://agent.invalid")


@pytest.fixture(scope="session", autouse=True)
def payout_rules() -> None:
    """Load the payout rules from the governed plans, as seeding does."""
    plans = yaml.safe_load(
        (Path(__file__).parent / "context" / "plans.yaml").read_text()
    )
    load_plan_rules(plans["plans"], plans["add_ons"], plans["deductible_applies_to"])


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings for an in-memory database."""
    monkeypatch.setenv("UNDERCOVER_API_KEY", "test-agent-key")
    return Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://testserver",
        log_level="WARNING",
        allow_sqlite=True,
        api_key="test-agent-key",
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    """A fresh app that never runs a real agent."""
    return create_app(settings, runner=lambda claim_id, thread_id: None)


@pytest.fixture
def durable_app(settings: Settings) -> FastAPI:
    """A fresh app configured to resume durable agent threads."""
    durable_settings = Settings(
        environment=settings.environment,
        database_path=settings.database_path,
        backend_url=settings.backend_url,
        log_level=settings.log_level,
        agent_url="http://agent.test",
        database_url=settings.database_url,
        allow_sqlite=settings.allow_sqlite,
        api_key=settings.api_key,
    )
    return create_app(
        durable_settings,
        runner=lambda claim_id, thread_id: None,
        resume_runner=lambda claim_id, thread_id, status, handler_id, note: None,
    )


@pytest.fixture
def client(app: FastAPI, settings: Settings) -> Iterator[TestClient]:
    """A client whose app has started and seeded its database."""
    with TestClient(app) as test_client:
        test_client.headers.update({"X-API-Key": settings.api_key})
        yield test_client


@pytest.fixture
def durable_client(durable_app: FastAPI) -> Iterator[TestClient]:
    """A client whose app uses durable sign-off transitions."""
    with TestClient(durable_app) as test_client:
        test_client.headers.update({"X-API-Key": durable_app.state.settings.api_key})
        yield test_client


@pytest.fixture
def db(app: FastAPI, client: TestClient) -> Database:  # noqa: ARG001
    """The database behind the client."""
    return app.state.db

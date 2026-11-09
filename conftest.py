from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import create_app
from backend.settings import Environment, Settings


@pytest.fixture
def settings() -> Settings:
    """Settings for an in-memory database."""
    return Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://testserver",
        log_level="WARNING",
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    """A fresh app that never runs a real agent."""
    return create_app(settings, runner=lambda claim_id, thread_id: None)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """A client whose app has started and seeded its database."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(app: FastAPI, client: TestClient) -> Database:  # noqa: ARG001
    """The database behind the client."""
    return app.state.db

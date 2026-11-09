from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.database import Database
from backend.main import create_app
from backend.settings import Environment, Settings


@pytest.fixture
def app() -> FastAPI:
    """A fresh app with an in-memory database."""
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://testserver",
        log_level="WARNING",
    )
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """A client whose app has started and seeded its database."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(app: FastAPI, client: TestClient) -> Database:  # noqa: ARG001
    """The database behind the client."""
    return app.state.db

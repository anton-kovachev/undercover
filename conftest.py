from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.settings import Environment, Settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    """A client for a fresh app with an in-memory database."""
    settings = Settings(
        environment=Environment.LOCAL,
        database_path=":memory:",
        backend_url="http://testserver",
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client

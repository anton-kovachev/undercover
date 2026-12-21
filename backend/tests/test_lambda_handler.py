import json
from pathlib import Path
from typing import Any

import pytest
from mangum import Mangum

from backend import main
from backend.settings import Environment, Settings


def event(path: str) -> dict[str, Any]:
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"host": "example.test"},
        "requestContext": {
            "http": {
                "method": "GET",
                "path": path,
                "sourceIp": "127.0.0.1",
                "protocol": "HTTP/1.1",
            },
            "stage": "$default",
        },
        "isBase64Encoded": False,
    }


def test_lambda_handler_opens_the_database_without_a_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = main.create_app(
        Settings(
            environment=Environment.LOCAL,
            database_path=str(tmp_path / "lambda.db"),
            backend_url="http://testserver",
            log_level="WARNING",
            allow_sqlite=True,
        )
    )
    monkeypatch.setattr(main, "app", app)
    monkeypatch.setattr(main, "_mangum_handler", Mangum(app, lifespan="off"))

    response = main.handler(event("/api/claims"), None)

    assert response["statusCode"] == 200
    assert isinstance(json.loads(response["body"]), list)
    first = app.state.db
    main.handler(event("/api/claims"), None)
    assert app.state.db is first

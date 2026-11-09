from typing import Any

from fastapi.testclient import TestClient

METHODS = {"get", "post", "put", "patch", "delete"}


def _operations(client: TestClient) -> list[tuple[str, dict[str, Any]]]:
    schema = client.get("/openapi.json").json()
    return [
        (f"{method.upper()} {path}", operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if method in METHODS
    ]


def _resolve(schema: dict[str, Any], client: TestClient) -> dict[str, Any]:
    reference = schema.get("$ref")
    if reference is None:
        return schema
    document = client.get("/openapi.json").json()
    resolved = document
    for part in reference.removeprefix("#/").split("/"):
        resolved = resolved[part]
    return resolved


def test_every_operation_has_an_id_and_a_one_line_docstring(
    client: TestClient,
) -> None:
    operations = _operations(client)
    assert len(operations) >= 8
    for name, operation in operations:
        assert operation.get("operationId"), name
        assert operation.get("description"), name
        assert "\n" not in operation["description"].strip(), name


def test_no_operation_has_optional_inputs(client: TestClient) -> None:
    for name, operation in _operations(client):
        for parameter in operation.get("parameters", []):
            assert parameter["required"], name
        body = operation.get("requestBody")
        if body is None:
            continue
        assert body["required"], name
        schema = _resolve(body["content"]["application/json"]["schema"], client)
        assert set(schema["required"]) == set(schema["properties"]), name

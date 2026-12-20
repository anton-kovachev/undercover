"""The context layer's seven tools, run against the real governed files."""

import asyncio
import base64
import json

import pytest

from context.server import LIBRARY, build_server, handler

HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}


def test_exposes_exactly_seven_read_only_tools() -> None:
    tools = asyncio.run(build_server().list_tools())
    assert [tool.name for tool in tools] == [
        "lookup_term",
        "describe_fields",
        "get_plan",
        "get_claim_rules",
        "search_reference_data",
        "search_documents",
        "read_section",
    ]
    for tool in tools:
        assert tool.description
        assert "\n" not in tool.description.strip()
        assert set(tool.inputSchema.get("required", [])) == set(
            tool.inputSchema["properties"]
        )


@pytest.mark.parametrize(
    ("answer", "file"),
    [
        (LIBRARY.lookup_term("Physician"), "glossary.yaml"),
        (LIBRARY.describe_fields("claim"), "data_dictionary.yaml"),
        (LIBRARY.get_plan("premium"), "plans.yaml"),
        (LIBRARY.get_claim_rules("repeat_claims"), "claim_rules.yaml"),
        (LIBRARY.search_reference_data("Lisbon strike"), "reference_data.yaml"),
        (LIBRARY.search_documents("meals without receipts"), "claims_manual.md"),
        (LIBRARY.read_section("claims_manual", "14"), "claims_manual.md"),
    ],
)
def test_every_answer_names_its_file_system_owner_and_date(
    answer: str, file: str
) -> None:
    first = answer.splitlines()[0]
    assert file in first
    assert "system:" in first
    assert "owner:" in first
    assert "reviewed:" in first


def test_sections_split_at_numbered_headings() -> None:
    manual = LIBRARY.documents["claims_manual"]
    assert manual.version == "2026.2"
    assert manual.sections[0].number == "1"
    assert "Records" in LIBRARY.read_section("claims_manual", "14")
    assert "No section" in LIBRARY.read_section("claims_manual", "99")


def test_plan_has_deductible_and_unknown_names_are_listed() -> None:
    assert "deductible: 100.0" in LIBRARY.get_plan("economy")
    assert "Plans: economy, premium, first" in LIBRARY.get_plan("platinum")


def _event(body: dict[str, object]) -> dict[str, object]:
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": "/mcp",
        "rawQueryString": "",
        "headers": {**HEADERS, "host": "example.lambda-url.us-east-1.on.aws"},
        "requestContext": {
            "http": {
                "method": "POST",
                "path": "/mcp",
                "sourceIp": "127.0.0.1",
                "protocol": "HTTP/1.1",
            }
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _text(response: dict[str, object]) -> str:
    body = str(response["body"])
    if response.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    return body


def test_lambda_handler_answers_two_requests_in_one_process() -> None:
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "lookup_term", "arguments": {"term": "Deductible"}},
    }
    for _ in range(2):
        response = handler(_event(call), None)
        assert response["statusCode"] == 200
        assert "glossary.yaml" in _text(response)

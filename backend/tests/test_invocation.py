"""Offline tests for local and AgentCore invocation delivery semantics."""

import io
import json
from typing import Any

import httpx
import pytest
from botocore.exceptions import (
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)

from backend import invocation
from backend import runner as backend_runner


def local_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    client = httpx.Client
    monkeypatch.delenv("UNDERCOVER_AGENT_RUNTIME", raising=False)
    monkeypatch.setenv("UNDERCOVER_API_KEY", "fixture-key")
    monkeypatch.setattr(
        invocation.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
    )


def test_local_invocation_sends_bearer_and_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/invocations"
        assert request.headers["authorization"] == "Bearer fixture-key"
        assert json.loads(request.content) == {"operation": "resume_claim"}
        return httpx.Response(200, json={"accepted": True})

    local_transport(monkeypatch, handle)
    assert invocation.invoke_agent({"operation": "resume_claim"}) == {"accepted": True}


def test_claim_runner_sends_only_saved_claim_id_for_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(backend_runner, "invoke_agent", calls.append)
    backend_runner.run_real_agent("CLM-1", "thread-1", "claim-capability")
    backend_runner.resume_durable_agent(
        "CLM-1", "thread-1", "rejected", "HND-1", "note"
    )
    assert calls == [
        {
            "operation": "run",
            "claim_id": "CLM-1",
            "thread_id": "thread-1",
            "claim_lease_token": "claim-capability",
        },
        {"operation": "resume_claim", "claim_id": "CLM-1"},
    ]


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx.ConnectError("unreachable"), invocation.AgentDeliveryError),
        (httpx.ReadTimeout("timeout"), invocation.AgentDeliveryUncertain),
    ],
)
def test_local_delivery_failure_classification(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, expected: type[Exception]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise failure

    local_transport(monkeypatch, handle)
    with pytest.raises(expected):
        invocation.invoke_agent({"operation": "resume_claim"})


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (409, b"refused", invocation.AgentDeliveryError),
        (200, b'{"refused":"already running"}', invocation.AgentDeliveryError),
        (200, b'{"accepted":', invocation.AgentDeliveryUncertain),
    ],
)
def test_local_refusal_and_truncated_answer(
    monkeypatch: pytest.MonkeyPatch, status: int, body: bytes, expected: type[Exception]
) -> None:
    local_transport(monkeypatch, lambda _: httpx.Response(status, content=body))
    with pytest.raises(expected):
        invocation.invoke_agent({"operation": "work_run"})


@pytest.mark.parametrize(
    ("region", "expected_region"),
    [(None, "eu-north-1"), ("", "eu-north-1"), ("us-west-2", "us-west-2")],
)
def test_runtime_invocations_use_distinct_sessions_and_one_attempt(
    monkeypatch: pytest.MonkeyPatch, region: str | None, expected_region: str
) -> None:
    calls: list[dict[str, Any]] = []

    class Client:
        def invoke_agent_runtime(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {"response": io.BytesIO(b'{"accepted":true}')}

    def client(service: str, **kwargs: Any) -> Client:
        assert service == "bedrock-agentcore"
        assert kwargs["region_name"] == expected_region
        assert kwargs["config"].retries == {"total_max_attempts": 1}
        assert kwargs["config"].connect_timeout == 5
        assert kwargs["config"].read_timeout == 20
        return Client()

    monkeypatch.setenv("UNDERCOVER_AGENT_RUNTIME", "arn:fixture")
    if region is None:
        monkeypatch.delenv("AWS_REGION", raising=False)
    else:
        monkeypatch.setenv("AWS_REGION", region)
    monkeypatch.setattr(invocation.boto3, "client", client)
    for _ in range(2):
        assert invocation.invoke_agent({"operation": "work_run"})["accepted"] is True
    assert calls[0]["runtimeSessionId"] != calls[1]["runtimeSessionId"]
    assert len(calls[0]["runtimeSessionId"]) >= 33
    assert json.loads(calls[0]["payload"]) == {"operation": "work_run"}


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (
            EndpointConnectionError(endpoint_url="https://fixture"),
            invocation.AgentDeliveryError,
        ),
        (
            ReadTimeoutError(endpoint_url="https://fixture", error="timeout"),
            invocation.AgentDeliveryUncertain,
        ),
        (NoCredentialsError(), invocation.AgentDeliveryError),
    ],
)
def test_runtime_delivery_failure_classification(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, expected: type[Exception]
) -> None:
    class Client:
        def invoke_agent_runtime(self, **kwargs: Any) -> None:
            raise failure

    monkeypatch.setenv("UNDERCOVER_AGENT_RUNTIME", "arn:fixture")
    monkeypatch.setattr(invocation.boto3, "client", lambda *args, **kwargs: Client())
    with pytest.raises(expected):
        invocation.invoke_agent({"operation": "work_run"})

"""Offline tests for local and AgentCore invocation delivery semantics."""

import io
import json
from typing import Any

import httpx
import pytest
from botocore.exceptions import (
    ClientError,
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


def _copilot_payload() -> dict[str, object]:
    return {
        "operation": "run_copilot_turn",
        "bearer_token": "handler-token",
        "conversation_id": "00000000-0000-4000-8000-000000000001",
        "turn_id": "00000000-0000-4000-8000-000000000002",
        "message": "Read the queue",
    }


def test_local_copilot_invocation_uses_loopback_transport_without_agent_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 8081
        assert "authorization" not in request.headers
        assert "x-api-key" not in request.headers
        assert json.loads(request.content) == _copilot_payload()
        return httpx.Response(200, json={"accepted": True})

    client = httpx.Client
    monkeypatch.delenv("UNDERCOVER_COPILOT_RUNTIME", raising=False)
    monkeypatch.setenv("UNDERCOVER_COPILOT", "http://127.0.0.1:8081")
    monkeypatch.setattr(
        invocation.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs),
    )
    assert invocation.invoke_copilot(_copilot_payload()) == {"accepted": True}


def test_copilot_runtime_uses_conversation_session_and_retries_only_safe_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    responses = [
        ClientError(
            {
                "Error": {
                    "Code": "RetryableConflictException",
                    "Message": "session lifecycle conflict",
                },
                "ResponseMetadata": {"HTTPStatusCode": 409},
            },
            "InvokeAgentRuntime",
        ),
        {"response": io.BytesIO(b'{"accepted":true}')},
    ]

    class Client:
        def invoke_agent_runtime(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            result = responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

    def client(service: str, **kwargs: Any) -> Client:
        assert service == "bedrock-agentcore"
        assert kwargs["region_name"] == "eu-north-1"
        assert kwargs["config"].retries == {"total_max_attempts": 1}
        return Client()

    monkeypatch.setenv("UNDERCOVER_COPILOT_RUNTIME", "arn:copilot")
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setattr(invocation.boto3, "client", client)
    assert invocation.invoke_copilot(_copilot_payload()) == {"accepted": True}
    assert len(calls) == 2
    assert all(
        call["runtimeSessionId"] == _copilot_payload()["conversation_id"]
        for call in calls
    )
    assert all(json.loads(call["payload"]) == _copilot_payload() for call in calls)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (
            ClientError(
                {
                    "Error": {
                        "Code": "InternalServerException",
                        "Message": "unknown delivery state",
                    },
                    "ResponseMetadata": {"HTTPStatusCode": 500},
                },
                "InvokeAgentRuntime",
            ),
            invocation.AgentDeliveryUncertain,
        ),
        (
            ReadTimeoutError(endpoint_url="https://fixture", error="timeout"),
            invocation.AgentDeliveryUncertain,
        ),
    ],
)
def test_copilot_runtime_does_not_replay_uncertain_delivery(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, expected: type[Exception]
) -> None:
    calls = 0

    class Client:
        def invoke_agent_runtime(self, **_kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            raise failure

    monkeypatch.setenv("UNDERCOVER_COPILOT_RUNTIME", "arn:copilot")
    monkeypatch.setattr(invocation.boto3, "client", lambda *args, **kwargs: Client())
    with pytest.raises(expected):
        invocation.invoke_copilot(_copilot_payload())
    assert calls == 1


def test_copilot_invocation_rejects_runtime_incompatible_session_ids() -> None:
    payload = _copilot_payload()
    payload["conversation_id"] = "short"
    with pytest.raises(invocation.AgentDeliveryError, match="conversation ID"):
        invocation.invoke_copilot(payload)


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

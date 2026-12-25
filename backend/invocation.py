"""Invoke an AgentCore agent without retrying an uncertain request."""

import json
import os
import uuid
from typing import Any

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    NoCredentialsError,
    NoRegionError,
    ParamValidationError,
    PartialCredentialsError,
)
from botocore.exceptions import ConnectionError as BotoConnectionError


class AgentDeliveryError(Exception):
    """The agent did not accept the requested work."""


class AgentDeliveryUncertain(Exception):
    """The agent may have accepted the requested work."""


class AgentRefusal(AgentDeliveryError):
    """The agent explicitly refused work."""


def _answer(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AgentDeliveryUncertain("The agent response was not a JSON object")
    if value.get("refused") or value.get("status") == "refused":
        raise AgentRefusal(str(value.get("refused") or value.get("reason")))
    if value.get("accepted") is not True and value.get("status") != "accepted":
        raise AgentDeliveryUncertain("The agent response did not confirm acceptance")
    return value


def invoke_agent(payload: dict[str, object]) -> dict[str, Any]:
    """Send one invocation locally or to Runtime; never retry the request."""
    runtime = os.getenv("UNDERCOVER_AGENT_RUNTIME")
    if runtime:
        return _invoke_runtime(runtime, payload)
    return _invoke_local(payload)


def _invoke_local(payload: dict[str, object]) -> dict[str, Any]:
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8080")
    key = os.getenv("UNDERCOVER_API_KEY", "")
    try:
        with httpx.Client(base_url=url, timeout=10) as client:
            response = client.post(
                "/invocations",
                json=payload,
                headers={"Authorization": f"Bearer {key}"},
            )
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise AgentDeliveryError("Could not connect to the agent") from error
    except httpx.RequestError as error:
        raise AgentDeliveryUncertain(
            "The agent may have received the request; reload to check"
        ) from error
    if response.status_code == 409:  # noqa: PLR2004
        raise AgentRefusal("The agent refused the request")
    if response.is_error:
        raise AgentDeliveryError(f"Agent returned HTTP {response.status_code}")
    try:
        return _answer(response.json())
    except ValueError as error:
        raise AgentDeliveryUncertain("The agent response was incomplete") from error


def _invoke_runtime(runtime: str, payload: dict[str, object]) -> dict[str, Any]:
    try:
        client = boto3.client(
            "bedrock-agentcore",
            region_name=os.getenv("AWS_REGION") or "eu-north-1",
            config=Config(
                retries={"total_max_attempts": 1},
                connect_timeout=5,
                read_timeout=20,
            ),
        )
        response = client.invoke_agent_runtime(
            agentRuntimeArn=runtime,
            runtimeSessionId=f"undercover-{uuid.uuid4().hex}",
            payload=json.dumps(payload).encode(),
        )
    except (
        BotoConnectionError,
        ClientError,
        NoCredentialsError,
        NoRegionError,
        ParamValidationError,
        PartialCredentialsError,
    ) as error:
        raise AgentDeliveryError("The Runtime invocation was not accepted") from error
    except Exception as error:
        raise AgentDeliveryUncertain(
            "Runtime may have received the request; reload to check"
        ) from error
    try:
        result = json.loads(response["response"].read())
    except Exception as error:
        raise AgentDeliveryUncertain("The Runtime response was incomplete") from error
    return _answer(result)

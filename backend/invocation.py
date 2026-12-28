"""Invoke an AgentCore agent without retrying an uncertain request."""

import json
import os
import re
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


COPILOT_SESSION_ID = re.compile(r"^[A-Za-z0-9-]{33,100}$")
COPILOT_PRE_EXECUTION_ERRORS = {
    "AccessDeniedException",
    "ResourceNotFoundException",
    "ServiceQuotaExceededException",
    "ThrottlingException",
    "ValidationException",
}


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


def invoke_copilot(payload: dict[str, object]) -> dict[str, Any]:
    """Deliver one turn to its stable local or AgentCore Copilot session."""
    conversation_id = payload.get("conversation_id")
    if (
        payload.get("operation") not in {"run_copilot_turn", "resume_copilot"}
        or not isinstance(conversation_id, str)
        or not COPILOT_SESSION_ID.fullmatch(conversation_id)
    ):
        raise AgentDeliveryError("The Copilot conversation ID is invalid")
    runtime = os.getenv("UNDERCOVER_COPILOT_RUNTIME")
    if runtime:
        return _invoke_copilot_runtime(runtime, conversation_id, payload)
    return _invoke_copilot_local(payload)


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


def _invoke_copilot_local(payload: dict[str, object]) -> dict[str, Any]:
    url = os.getenv("UNDERCOVER_COPILOT", "http://127.0.0.1:8081")
    try:
        with httpx.Client(base_url=url, timeout=30) as client:
            response = client.post("/invocations", json=payload)
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise AgentDeliveryError("Could not connect to the Copilot") from error
    except httpx.RequestError as error:
        raise AgentDeliveryUncertain(
            "The Copilot may have received the request; reload to check"
        ) from error
    if response.status_code == 409:  # noqa: PLR2004
        raise AgentRefusal("The Copilot refused the request")
    if response.is_error:
        if response.status_code >= 500:  # noqa: PLR2004
            raise AgentDeliveryUncertain(
                "The Copilot may have received the request; reload to check"
            )
        raise AgentDeliveryError(f"Copilot returned HTTP {response.status_code}")
    try:
        return _copilot_answer(response.json())
    except ValueError as error:
        raise AgentDeliveryUncertain("The Copilot response was incomplete") from error


def _copilot_answer(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AgentDeliveryUncertain("The Copilot response was not a JSON object")
    if value.get("refused") or value.get("status") == "refused":
        raise AgentRefusal("The Copilot refused the request")
    if value.get("accepted") is not True and value.get("status") != "accepted":
        raise AgentDeliveryUncertain("The Copilot response did not confirm acceptance")
    return value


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


def _invoke_copilot_runtime(
    runtime: str, conversation_id: str, payload: dict[str, object]
) -> dict[str, Any]:
    try:
        client = boto3.client(
            "bedrock-agentcore",
            region_name=os.getenv("AWS_REGION") or "eu-north-1",
            config=Config(
                retries={"total_max_attempts": 1},
                connect_timeout=5,
                read_timeout=30,
            ),
        )
    except (NoCredentialsError, NoRegionError, ParamValidationError) as error:
        raise AgentDeliveryError("Runtime invocation is not configured") from error

    for attempt in range(2):
        try:
            response = client.invoke_agent_runtime(
                agentRuntimeArn=runtime,
                runtimeSessionId=conversation_id,
                payload=json.dumps(payload).encode(),
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code == "RetryableConflictException":
                if attempt == 0:
                    continue
                raise AgentDeliveryError(
                    "The Copilot Runtime session is temporarily unavailable"
                ) from error
            if code in COPILOT_PRE_EXECUTION_ERRORS:
                raise AgentDeliveryError(
                    "The Copilot Runtime rejected the request"
                ) from error
            raise AgentDeliveryUncertain(
                "Runtime may have received the request; reload to check"
            ) from error
        except (
            BotoConnectionError,
            NoCredentialsError,
            NoRegionError,
            ParamValidationError,
            PartialCredentialsError,
        ) as error:
            raise AgentDeliveryError("Runtime invocation was not accepted") from error
        except Exception as error:
            raise AgentDeliveryUncertain(
                "Runtime may have received the request; reload to check"
            ) from error
        try:
            result = json.loads(response["response"].read())
        except Exception as error:
            raise AgentDeliveryUncertain(
                "The Copilot Runtime response was incomplete"
            ) from error
        return _copilot_answer(result)

    raise AgentDeliveryError("The Copilot Runtime session is temporarily unavailable")

"""How the agent reaches the context layer and, optionally, the AgentCore Gateway.

Without UNDERCOVER_GATEWAY_URL the agent talks to the context server directly and
pays through the backend. With it, context lookups and payment go through the
Gateway, which signs requests with SigV4 and may refuse a call by policy.
"""

import asyncio
import os
import re
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from agent.aws import aws_region

DEFAULT_CONTEXT_URL = "http://127.0.0.1:8006/mcp"
CONTEXT_PREFIX = "undercover-context___"
APP_PREFIX = "undercover-app___"
REFUSAL_MARKER = "Tool Execution Denied"
SOURCE_HEADER = re.compile(
    r"^Source: (?P<file>.+?) \(system: (?P<system>.*?); owner: (?P<owner>.*?); "
    r"reviewed: (?P<reviewed>.*?)\)",
)
SERVICE = "bedrock-agentcore"


class ToolRefusal(Exception):  # noqa: N818
    """A tool call the Gateway refused by policy."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(message)
        self.source = source
        self.message = message


@dataclass(frozen=True)
class Lookup:
    """One context answer and the file it came from."""

    tool: str
    text: str
    file: str
    system: str
    owner: str
    reviewed: str


def parse_lookup(tool: str, text: str) -> Lookup:
    """Read the provenance header off the first line of an answer."""
    match = SOURCE_HEADER.match(text.splitlines()[0]) if text else None
    fields = match.groupdict() if match else {}
    return Lookup(
        tool=tool,
        text=text,
        file=fields.get("file", ""),
        system=fields.get("system", ""),
        owner=fields.get("owner", ""),
        reviewed=fields.get("reviewed", ""),
    )


class SigV4Auth(httpx.Auth):
    """Sign each request with the AWS credentials in the environment."""

    requires_request_body = True

    def __init__(self, region: str) -> None:
        self.region = region

    def auth_flow(self, request: httpx.Request) -> Any:  # noqa: ANN401
        """Add the SigV4 headers to the request."""
        from botocore.auth import SigV4Auth as Signer  # noqa: PLC0415
        from botocore.awsrequest import AWSRequest  # noqa: PLC0415
        from botocore.session import get_session  # noqa: PLC0415

        credentials = get_session().get_credentials()
        aws = AWSRequest(
            method=request.method,
            url=str(request.url),
            data=request.content,
            headers={"content-type": request.headers.get("content-type", "")},
        )
        Signer(credentials.get_frozen_credentials(), SERVICE, self.region).add_auth(aws)
        request.headers.update(dict(aws.headers.items()))
        yield request


def _run[T](work: Coroutine[Any, Any, T]) -> T:
    """Run one coroutine on a private loop so the caller's loop survives."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(work)
    finally:
        loop.close()


class McpBridge:
    """Call one tool on an MCP server over streamable HTTP, synchronously."""

    def __init__(self, url: str, auth: httpx.Auth | None = None) -> None:
        self.url = url
        self.auth = auth

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        """Call a tool and return its text, or raise ToolRefusal if it was denied."""
        return _run(self._call(name, arguments))

    async def _call(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            async with (
                streamablehttp_client(self.url, auth=self.auth) as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                result = await session.call_tool(name, arguments)
        except Exception as error:
            if REFUSAL_MARKER in str(error):
                raise ToolRefusal(name, str(error)) from error
            raise
        text = "\n".join(
            getattr(part, "text", "")
            for part in result.content
            if hasattr(part, "text")
        )
        if result.isError:
            if REFUSAL_MARKER in text:
                raise ToolRefusal(name, text)
            raise RuntimeError(text or f"{name} failed")
        return text


class Route:
    """Where the agent's context lookups and payments go."""

    def __init__(self) -> None:
        gateway = os.getenv("UNDERCOVER_GATEWAY_URL")
        self.gateway = bool(gateway)
        if gateway:
            region = aws_region()
            self._bridge = McpBridge(gateway, SigV4Auth(region))
            self._prefix = CONTEXT_PREFIX
        else:
            url = os.getenv("UNDERCOVER_CONTEXT", DEFAULT_CONTEXT_URL)
            self._bridge = McpBridge(url)
            self._prefix = ""

    def lookup(self, tool: str, arguments: dict[str, Any]) -> Lookup:
        """Ask the context layer one question."""
        return parse_lookup(tool, self._bridge.call(self._prefix + tool, arguments))

    def pay(self, claim_id: str, amount: float, claim_lease_token: str) -> None:
        """Pay through the Gateway, raising ToolRefusal when policy refuses."""
        self._bridge.call(
            f"{APP_PREFIX}pay_claim",
            {
                "claim_id": claim_id,
                "amount": amount,
                "claim_lease_token": claim_lease_token,
            },
        )

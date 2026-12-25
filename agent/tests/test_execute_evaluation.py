"""Tests for the agent service's isolated evaluation runner."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from agent import service
from agent.api import WorkOwner


class FakeClient:
    """Minimal client used by the execute_evaluation tests."""

    def close(self) -> None:
        """Close the fake backend client."""


class EvalApi:
    """Backend API stand-in for one evaluation run, with a mid-run stop."""

    def __init__(self, claims: list[dict[str, Any]]) -> None:
        self.claims = claims
        self.status = "running"
        self.started: list[str] = []
        self.results: list[tuple[str, dict[str, Any]]] = []
        self.stopped_reason: str | None = None
        self.completed = False
        self.claim_id: str | None = None
        self.claim_lease_token: str | None = None

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        return {
            "evaluation_id": evaluation_id,
            "configuration_version": 1,
            "concurrency": 1,
            "claims": self.claims,
            "status": self.status,
        }

    def get_run_configuration(self, version: int) -> dict[str, Any]:
        del version
        return {}

    def start_claim(self, copy_id: str) -> dict[str, Any]:
        self.started.append(copy_id)
        return {"thread_id": copy_id, "claim_lease_token": f"cap-{copy_id}"}

    def for_claim(self, claim_id: str, token: str) -> "EvalApi":
        self.claim_id = claim_id
        self.claim_lease_token = token
        return self

    def claim_token(self, claim_id: str) -> str:
        assert self.claim_id == claim_id
        assert self.claim_lease_token is not None
        return self.claim_lease_token

    def heartbeat_claim_capability(self, claim_id: str, token: str) -> None:
        assert self.claim_id == claim_id
        assert self.claim_lease_token == token

    def release_claim_capability(self, claim_id: str, token: str) -> None:
        assert self.claim_id == claim_id
        assert self.claim_lease_token == token

    def get_claim(self, copy_id: str) -> dict[str, Any]:
        del copy_id
        return {"decision": "approve", "payout": 10, "reason": "ok"}

    def record_evaluation_result(
        self, evaluation_id: str, copy_id: str, result: dict[str, Any]
    ) -> None:
        del evaluation_id
        self.results.append((copy_id, result))

    def stop_evaluation(self, evaluation_id: str, reason: str) -> None:
        del evaluation_id
        self.stopped_reason = reason
        self.status = "stopped"

    def complete_evaluation(self, evaluation_id: str) -> None:
        del evaluation_id
        self.completed = True


def _claims(count: int) -> list[dict[str, Any]]:
    return [{"copy_claim_id": f"EVL-1-{index}"} for index in range(count)]


def test_a_mid_run_stop_halts_further_claim_launches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A should_stop that flips mid-run must stop new launches within one poll."""
    api = EvalApi(_claims(3))
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda *args, **kwargs: api)
    monkeypatch.setattr(service, "model_for", lambda _: object())
    monkeypatch.setattr(service, "run_durable", lambda *args, **kwargs: "decided")

    finished = service.execute_evaluation(
        "EVL-1",
        lambda: bool(api.started),
        WorkOwner("evaluation", "EVL-1", "token"),
    )

    assert finished is False
    assert api.started == ["EVL-1-0"]
    assert api.stopped_reason is not None
    assert api.completed is False


def test_an_uninterrupted_run_completes_every_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = EvalApi(_claims(3))
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda *args, **kwargs: api)
    monkeypatch.setattr(service, "model_for", lambda _: object())
    monkeypatch.setattr(service, "run_durable", lambda *args, **kwargs: "decided")

    finished = service.execute_evaluation(
        "EVL-1", lambda: False, WorkOwner("evaluation", "EVL-1", "token")
    )

    assert finished is True
    assert api.started == ["EVL-1-0", "EVL-1-1", "EVL-1-2"]
    assert len(api.results) == 3
    assert api.completed is True
    assert api.stopped_reason is None


def test_owned_evaluation_stops_via_agent_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        if request.url.path == "/api/evaluations/E":
            return httpx.Response(
                200,
                json={
                    "status": "running",
                    "configuration_version": 1,
                    "concurrency": 1,
                    "claims": [{"copy_claim_id": "COPY"}],
                },
            )
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )
    monkeypatch.setattr(service, "model_for", lambda _: object())
    owner = WorkOwner("round", "R", "token")
    assert service.execute_evaluation("E", lambda: True, owner) is False
    assert seen[-1] == (
        "/api/evaluations/E/agent-stop",
        {
            "reason": "Stopped at the spending limit or when the round closed",
            **owner.body(),
        },
    )


def test_owned_evaluation_failure_stops_only_its_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    @contextmanager
    def lease(_owner: WorkOwner) -> Iterator[tuple[Any, Any]]:
        yield lambda: None, lambda: None

    def fail(*_args: Any) -> bool:
        raise RuntimeError("model failed")

    monkeypatch.setattr(service, "maintain_work", lease)
    monkeypatch.setattr(service, "execute_evaluation", fail)
    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )
    owner = WorkOwner("evaluation", "E", "token")
    with pytest.raises(RuntimeError, match="model failed"):
        service.work_owned_run(owner)
    assert seen == [
        (
            "/api/evaluations/E/agent-stop",
            {"reason": "The agent could not finish the evaluation", **owner.body()},
        )
    ]

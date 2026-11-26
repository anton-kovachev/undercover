"""Tests for the agent service's isolated evaluation runner."""

from typing import Any

import pytest

from agent import service


class FakeClient:
    """Minimal client used by the execute_evaluation tests."""

    def close(self) -> None:
        """Close the fake backend client."""


class EvalApi:
    """Backend API stand-in for one evaluation run, with a mid-run stop."""

    def __init__(self, claims: list[dict[str, Any]], stop_after: int | None) -> None:
        self.claims = claims
        self.status = "running"
        self.stop_after = stop_after
        self.started: list[str] = []
        self.results: list[tuple[str, dict[str, Any]]] = []
        self.stopped_reason: str | None = None
        self.completed = False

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
        if self.stop_after is not None and len(self.started) >= self.stop_after:
            self.status = "stopped"
        return {"thread_id": copy_id}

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

    def complete_evaluation(self, evaluation_id: str) -> None:
        del evaluation_id
        self.completed = True


def _claims(count: int) -> list[dict[str, Any]]:
    return [{"copy_claim_id": f"EVL-1-{index}"} for index in range(count)]


def test_a_mid_run_stop_halts_further_claim_launches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A should_stop that flips mid-run must stop new launches within one poll."""
    api = EvalApi(_claims(3), stop_after=1)
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda *args, **kwargs: api)
    monkeypatch.setattr(service, "model_for", lambda _: object())
    monkeypatch.setattr(service, "run_durable", lambda *args, **kwargs: "decided")

    finished = service.execute_evaluation(
        "EVL-1", lambda: service._evaluation_should_stop("EVL-1")
    )

    assert finished is False
    assert api.started == ["EVL-1-0"]
    assert api.stopped_reason is not None
    assert api.completed is False


def test_an_uninterrupted_run_completes_every_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = EvalApi(_claims(3), stop_after=None)
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda *args, **kwargs: api)
    monkeypatch.setattr(service, "model_for", lambda _: object())
    monkeypatch.setattr(service, "run_durable", lambda *args, **kwargs: "decided")

    finished = service.execute_evaluation("EVL-1", lambda: False)

    assert finished is True
    assert api.started == ["EVL-1-0", "EVL-1-1", "EVL-1-2"]
    assert len(api.results) == 3
    assert api.completed is True
    assert api.stopped_reason is None

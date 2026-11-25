"""Tests for dispatch recovery after an agent-service restart."""

from threading import Event
from typing import Any

import pytest
from fastapi import HTTPException

from agent import service


class FakeClient:
    """Minimal client used by the service dispatch test."""

    def close(self) -> None:
        """Close the fake backend client."""


class FakeApi:
    """Backend API stand-in for dispatch lifecycle tests."""

    def __init__(self, current: dict[str, Any] | None) -> None:
        self.current = current
        self.created = False

    def get_current_queue_run(self) -> dict[str, Any] | None:
        """Return the persisted current run."""
        return self.current

    def list_available_claims(self) -> list[dict[str, Any]]:
        """Return one eligible claim."""
        return [{"claim_id": "CLM-1001"}]

    def start_queue_run(self, claim_cap: int) -> dict[str, Any]:
        """Create a new run when no persisted run exists."""
        self.created = True
        return {"run_id": "RUN-NEW", "claim_cap": claim_cap}


def test_dispatch_reuses_a_persisted_running_run_after_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = {"run_id": "RUN-OLD", "status": "running"}
    api = FakeApi(current)
    completed = Event()
    calls: list[tuple[str, int]] = []

    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda _: api)
    monkeypatch.setattr(
        service,
        "run_dispatch",
        lambda _api, run_id, concurrency: (
            calls.append((run_id, concurrency)),
            completed.set(),
        ),
    )

    result = service.dispatch(service.DispatchRequest(concurrency=2))

    assert result == {"status": "started", "run_id": "RUN-OLD"}
    assert completed.wait(1)
    assert calls == [("RUN-OLD", 2)]
    assert api.created is False


def test_dispatch_rejects_a_paused_persisted_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeApi({"run_id": "RUN-OLD", "status": "paused"})
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda _: api)

    with pytest.raises(HTTPException, match="paused"):
        service.dispatch(service.DispatchRequest(concurrency=2))

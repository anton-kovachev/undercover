"""Tests for dispatch recovery after an agent-service restart."""

from threading import Event
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from agent import service

wait_for_backend = service._wait_for_backend


@pytest.fixture(autouse=True)
def no_backend_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_wait_for_backend", lambda: None)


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


class RecoveryApi:
    """Backend API stand-in for startup recovery tests."""

    def __init__(
        self,
        current: dict[str, Any] | None,
        evaluations: list[dict[str, Any]],
    ) -> None:
        self.current = current
        self.evaluations = evaluations
        self.paused_runs: list[str] = []
        self.stopped_evaluations: list[tuple[str, str]] = []

    def get_current_queue_run(self) -> dict[str, Any] | None:
        return self.current

    def pause_queue_run(self, run_id: str) -> dict[str, Any]:
        self.paused_runs.append(run_id)
        return {}

    def list_evaluations(self) -> list[dict[str, Any]]:
        return self.evaluations

    def stop_evaluation(self, evaluation_id: str, reason: str) -> dict[str, Any]:
        self.stopped_evaluations.append((evaluation_id, reason))
        return {}


def test_recover_dispatches_pauses_a_running_run_and_stops_open_evaluations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = RecoveryApi(
        current={"run_id": "RUN-OLD", "status": "running"},
        evaluations=[
            {"evaluation_id": "EVAL-1", "status": "running"},
            {"evaluation_id": "EVAL-2", "status": "planned"},
            {"evaluation_id": "EVAL-3", "status": "completed"},
        ],
    )
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda _: api)

    service._recover_dispatches()

    assert api.paused_runs == ["RUN-OLD"]
    assert {evaluation_id for evaluation_id, _ in api.stopped_evaluations} == {
        "EVAL-1",
        "EVAL-2",
    }


def test_recover_dispatches_leaves_a_paused_run_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = RecoveryApi(current={"run_id": "RUN-OLD", "status": "paused"}, evaluations=[])
    monkeypatch.setattr(service, "backend_client", FakeClient)
    monkeypatch.setattr(service, "BackendApi", lambda _: api)

    service._recover_dispatches()

    assert api.paused_runs == []


class StatusApi:
    """Backend API stand-in reporting a fixed evaluation status."""

    def __init__(self, status: str) -> None:
        self.status = status

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any]:
        del evaluation_id
        return {"status": self.status}


def test_evaluation_should_stop_once_no_longer_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "backend_client", FakeClient)

    monkeypatch.setattr(service, "BackendApi", lambda _: StatusApi("running"))
    assert service._evaluation_should_stop("EVAL-1") is False

    monkeypatch.setattr(service, "BackendApi", lambda _: StatusApi("stopped"))
    assert service._evaluation_should_stop("EVAL-1") is True


def test_wait_for_backend_retries_until_the_backend_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    class Client:
        def get(self, path: str) -> None:
            attempts.append(1)
            if len(attempts) < 3:
                raise httpx.ConnectError("refused")

        def close(self) -> None:
            pass

    monkeypatch.setattr(service, "backend_client", Client)
    monkeypatch.setattr(service.time, "sleep", lambda _: None)

    wait_for_backend()

    assert len(attempts) == 3

"""Offline tests of backend-owned worker contracts."""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from langgraph.types import Command
from starlette.testclient import TestClient

from agent import dispatcher, service
from agent.api import BackendApi, WorkOwner
from agent.improver_api import ImproverApi
from backend import invocation


def test_owned_api_payloads() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    owner = WorkOwner("round", "ROUND-1", "TOKEN")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        return httpx.Response(200, json={})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        api = ImproverApi(client, owner=owner)
        api.propose_configuration("ROUND-1", {"instructions": "test"})
        api.propose_recipe("ROUND-1", {"recipe": "test"})
        api.create_evaluation("ROUND-1", "evaluation", True, 3, 1)
        api.start_evaluation("EVAL-1")
        api.activate_review("PROP-1")
        api.finish("ROUND-1")
        api.fail("ROUND-1", "failed")
        api.set_progress("ROUND-1", "evaluating")
        api.set_cost("ROUND-1", 1.5)
        api.conclude("ROUND-1")
        api.stop_evaluation("EVAL-1", "budget")
        backend = BackendApi(client, owner=owner)
        backend.complete_evaluation("EVAL-1")
        backend.record_evaluation_result("EVAL-1", "COPY", {"status": "completed"})
        backend.stop_evaluation("EVAL-1", "budget")
    assert seen[0][1] == {"instructions": "test", "lease_token": "TOKEN"}
    assert seen[1][1] == {"recipe": "test", "lease_token": "TOKEN"}
    assert seen[2][1]["lease_token"] == owner.lease_token
    assert seen[3][1] == owner.body()
    assert seen[4] == (
        "/api/improvement/proposals/PROP-1/activate-review",
        owner.body(),
    )
    assert seen[5][1] == owner.body()
    assert seen[6][1] == {"reason": "failed", "lease_token": "TOKEN"}
    assert seen[7][1] == {"progress": "evaluating", "lease_token": owner.lease_token}
    assert seen[8][1] == {"cost": 1.5, "lease_token": owner.lease_token}
    assert seen[9][1] == owner.body()
    assert seen[10] == (
        "/api/evaluations/EVAL-1/agent-stop",
        {"reason": "budget", **owner.body()},
    )
    assert seen[11][1] == owner.body()
    assert seen[12][1] == {"status": "completed", **owner.body()}
    assert seen[13] == seen[10]


def test_dispatch_claim_and_activity_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    owner = WorkOwner("dispatch", "RUN", "TOKEN")
    monkeypatch.setenv("UNDERCOVER_API_KEY", "test-key")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        api = BackendApi(client, owner=owner)
        api.start_run_claim("RUN", "CLAIM")
        api.complete_run_claim("RUN", "CLAIM", "done")
        api.retry_run_claim("RUN", "CLAIM", "retry")
        api.leave_claim_for_handler("RUN", "CLAIM", "refer")
        api.record_run_activity("RUN", "CLAIM", "step", "working")
        api.complete_queue_run("RUN", "done")
        api.fail_work(owner, "failed")
        api.pause_queue_run("RUN")

    assert seen[0][1] == owner.body()
    assert seen[1][1] == {"summary": "done", "lease_token": owner.lease_token}
    assert seen[2][1] == {"reason": "retry", "lease_token": owner.lease_token}
    assert seen[3][1] == {"reason": "refer", "lease_token": owner.lease_token}
    assert seen[4][1] == {
        "claim_id": "CLAIM",
        "source": "coordinator",
        "kind": "step",
        "message": "working",
        "lease_token": owner.lease_token,
    }
    assert seen[5][1] == {"summary": "done", "lease_token": owner.lease_token}
    assert seen[6] == ("/api/work/fail", {**owner.body(), "reason": "failed"})
    assert seen[7] == ("/api/runs/RUN/agent-pause", owner.body())


def test_handler_pause_route_is_unchanged() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/runs/RUN/pause"
        return httpx.Response(200, json={"status": "paused"})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert BackendApi(client).pause_queue_run("RUN") == {"status": "paused"}


def test_released_pause_lease_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/work/release"
        return httpx.Response(409, json={"detail": "work lease expired"})

    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )
    service.release_work(WorkOwner("dispatch", "RUN", "TOKEN"))
    assert not caplog.records


def test_wrong_run_owner_never_mutates() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        pytest.fail("A mismatched owner reached the backend")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = BackendApi(client, owner=WorkOwner("dispatch", "OTHER", "token"))
        with pytest.raises(service.WorkLeaseLost):
            api.start_run_claim("RUN", "CLAIM")
        with pytest.raises(service.WorkLeaseLost):
            api.pause_queue_run("RUN")
        api = BackendApi(client, owner=WorkOwner("round", "RUN", "token"))
        with pytest.raises(service.WorkLeaseLost):
            api.pause_queue_run("RUN")


def test_fenced_conflict_verifies_lease_and_stops_worker() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(409, json={"detail": "work lease expired"})

    def verify() -> None:
        raise service.WorkLeaseLost("lease expired")

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        api = BackendApi(
            client,
            owner=WorkOwner("dispatch", "RUN", "token"),
            verify_work=verify,
        )
        with pytest.raises(service.WorkLeaseLost, match="expired"):
            api.complete_run_claim("RUN", "CLAIM", "done")
    assert calls == ["/api/runs/RUN/claims/CLAIM/complete"]


def test_agent_client_against_fenced_backend(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads: list[dict[str, Any]] = []

    def invoke(payload: dict[str, Any]) -> dict[str, bool]:
        payloads.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(invocation, "invoke_agent", invoke)
    started = client.post("/api/dispatches", json={"concurrency": 1})
    assert started.status_code == 200
    run_id = started.json()["run_id"]
    owner = WorkOwner("dispatch", run_id, payloads[0]["lease_token"])
    api = BackendApi(cast("httpx.Client", client), owner=owner)
    run = api.get_queue_run(run_id)
    claim_id = run["todos"][0]["claim_id"]
    api.start_claim(claim_id)
    api.start_run_claim(run_id, claim_id)
    api.record_run_activity(run_id, claim_id, "step", "working")
    api.complete_run_claim(run_id, claim_id, "done")
    api.fail_work(owner, "worker failed")
    assert api.get_queue_run(run_id)["status"] == "stopped"
    with pytest.raises(service.BackendError) as error:
        api.record_run_activity(run_id, claim_id, "step", "stale")
    assert error.value.status_code == 409


def test_agent_pause_against_backend(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads: list[dict[str, Any]] = []

    def invoke(payload: dict[str, Any]) -> dict[str, bool]:
        payloads.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(invocation, "invoke_agent", invoke)
    run_id = client.post("/api/dispatches", json={"concurrency": 1}).json()["run_id"]
    owner = WorkOwner("dispatch", run_id, payloads[0]["lease_token"])
    stale = BackendApi(
        cast("httpx.Client", client), owner=WorkOwner("dispatch", run_id, "stale")
    )
    with pytest.raises(service.BackendError) as error:
        stale.pause_queue_run(run_id)
    assert error.value.status_code == 409

    api = BackendApi(cast("httpx.Client", client), owner=owner)
    assert api.pause_queue_run(run_id)["status"] == "paused"
    with pytest.raises(service.BackendError) as error:
        api.release_work(owner)
    assert error.value.status_code == 409


def test_review_activated_before_graph_resumes() -> None:
    calls: list[str] = []

    class Api:
        def proposals(self, _round_id: str) -> list[dict[str, str]]:
            return [{"proposal_id": "P", "kind": "configuration", "status": "approved"}]

        def activate_review(self, proposal_id: str) -> dict[str, str]:
            calls.append(proposal_id)
            return {"status": "approved", "handler_reason": "yes"}

    state = SimpleNamespace(
        interrupts=[
            SimpleNamespace(value={"action_requests": [{"name": "propose_change"}]})
        ],
        values={},
    )
    graph = SimpleNamespace(get_state=lambda _config: state)
    answer = service._round_payload(Api(), graph, "R", {}, None, None, "P")  # type: ignore[arg-type]
    assert calls == ["P"]
    assert isinstance(answer, Command)
    assert answer.resume == {"decisions": [{"type": "approve"}]}


def test_wrong_review_is_never_activated() -> None:
    class Api:
        def proposals(self, _round_id: str) -> list[dict[str, str]]:
            return [{"proposal_id": "P", "kind": "recipe", "status": "approved"}]

        def activate_review(self, _proposal_id: str) -> None:
            pytest.fail("wrong review was activated")

    state = SimpleNamespace(
        interrupts=[
            SimpleNamespace(value={"action_requests": [{"name": "propose_change"}]})
        ],
        values={},
    )
    graph = SimpleNamespace(get_state=lambda _config: state)
    with pytest.raises(RuntimeError, match="does not match"):
        service._round_payload(Api(), graph, "R", {}, None, None, "P")  # type: ignore[arg-type]


def test_evaluation_owner_identification(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/runs/E":
            return httpx.Response(404, json={"detail": "not found"})
        if request.url.path == "/api/evaluations/E":
            return httpx.Response(200, json={"status": "running"})
        assert request.url.path == "/api/work/heartbeat"
        assert json.loads(request.content) == {
            "kind": "evaluation",
            "work_id": "E",
            "lease_token": "T",
        }
        return httpx.Response(200, json={})

    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )
    assert service.prepare_owned_run("E", "T") == WorkOwner("evaluation", "E", "T")


@pytest.mark.parametrize("lost", [True, False])
def test_dispatch_failure_stops_only_current_owner(
    monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        if request.method == "GET":
            return httpx.Response(200, json={"concurrency": 3})
        return httpx.Response(200, json={})

    @contextmanager
    def lease(_owner: WorkOwner) -> Iterator[tuple[Any, Any]]:
        yield lambda: None, lambda: None

    def dispatch(*_args: Any) -> None:
        if lost:
            raise service.WorkLeaseLost("lease lost")
        raise RuntimeError("dispatch failed")

    monkeypatch.setattr(service, "maintain_work", lease)
    monkeypatch.setattr(service, "run_dispatch", dispatch)
    monkeypatch.setattr(
        service,
        "backend_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ),
    )
    owner = WorkOwner("dispatch", "RUN", "TOKEN")
    with pytest.raises(service.WorkLeaseLost if lost else RuntimeError):
        service.work_owned_run(owner)
    writes = [item for item in seen if item[0] == "/api/work/fail"]
    expected = (
        "/api/work/fail",
        {**owner.body(), "reason": "The agent could not finish the dispatch"},
    )
    assert writes == ([] if lost else [expected])


class ParallelDispatchApi:
    """Minimal coordinator used to test a failure with a live child worker."""

    def __init__(self, terminal: threading.Event) -> None:
        self.terminal = terminal
        self.claims = [
            {"claim_id": "BAD", "status": "waiting", "thread_id": None},
            {"claim_id": "SLOW", "status": "waiting", "thread_id": None},
        ]

    def get_queue_run(self, _run_id: str) -> dict[str, Any]:
        return {"status": "running", "concurrency": 2, "todos": self.claims}

    def list_available_claims(self) -> list[dict[str, Any]]:
        return self.claims

    def start_claim(self, claim_id: str) -> dict[str, str]:
        return {"thread_id": claim_id}

    def start_run_claim(self, _run_id: str, _claim_id: str) -> None:
        pass

    def admit_breaker(self, _category: str) -> dict[str, bool]:
        return {"allowed": True}

    def complete_run_claim(self, *_args: str) -> None:
        pass

    def record_breaker_success(self, _category: str) -> dict[str, str]:
        return {"state": "closed"}

    def retry_run_claim(self, *_args: str) -> None:
        self.terminal.set()
        raise RuntimeError("retry failed")


def test_dispatch_failure_waits_for_child_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active, terminal, release, failed = (threading.Event() for _ in range(4))
    owner = WorkOwner("dispatch", "RUN", "TOKEN")

    class Client:
        def close(self) -> None:
            pass

    @contextmanager
    def lease(_owner: WorkOwner) -> Iterator[tuple[Any, Any]]:
        yield lambda: None, lambda: None

    def worker(_api: Any, claim_id: str, _thread_id: str, _model: Any) -> str:
        if claim_id == "SLOW":
            active.set()
            assert release.wait(5)
            return "done"
        assert active.wait(5)
        raise RuntimeError("claim failed")

    def dispatch(api: Any, run_id: str, concurrency: int) -> dict[str, object]:
        return dispatcher.run_dispatch(
            api,
            run_id,
            concurrency,
            llm_factory=lambda: cast(Any, object()),
            worker=worker,
        )

    monkeypatch.setattr(service, "backend_client", Client)
    monkeypatch.setattr(
        service, "BackendApi", lambda *args, **kwargs: ParallelDispatchApi(terminal)
    )
    monkeypatch.setattr(service, "maintain_work", lease)
    monkeypatch.setattr(service, "run_dispatch", dispatch)
    monkeypatch.setattr(service, "fail_work", lambda *_args: failed.set())
    errors: list[Exception] = []

    def run() -> None:
        try:
            service.work_owned_run(owner)
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    try:
        thread.start()
        assert terminal.wait(5)
        assert not failed.is_set()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert errors
    assert failed.is_set()

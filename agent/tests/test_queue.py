"""Offline tests for the legacy queue's backend-owned dispatch."""

import json
from typing import cast

import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from starlette.testclient import TestClient

from agent import queue, worker
from agent.api import BackendApi
from backend import invocation
from backend.database import Database


@pytest.mark.parametrize("cap", [1, 5, 25])
def test_dispatch_sends_exact_cap_and_stops_at_limit(cap: int) -> None:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content)["claim_cap"])
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "summary": "done",
                "todos": [{"status": "done"}] * cap,
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(cap, client=client) == "done"
    assert posts == [cap]


def test_large_cap_is_split_without_exceeding_total() -> None:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content)["claim_cap"])
            return httpx.Response(
                200, json={"status": "started", "run_id": f"RUN-{len(posts)}"}
            )
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "summary": "done",
                "todos": [{"status": "done"}] * posts[-1],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(53, client=client) == "done done done"
    assert posts == [25, 25, 3]


def test_empty_queue_does_not_dispatch_again() -> None:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(json.loads(request.content)["claim_cap"])
        return httpx.Response(200, json={"status": "empty", "run_id": None})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(30, client=client) == "No eligible claims."
    assert posts == [25]


def test_fewer_available_claims_reduce_remaining_cap() -> None:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content)["claim_cap"])
            if len(posts) == 1:
                return httpx.Response(
                    200, json={"status": "started", "run_id": "RUN-1"}
                )
            return httpx.Response(200, json={"status": "empty", "run_id": None})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "summary": "done",
                "todos": [{"status": "done"}] * 3,
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(30, client=client) == "done"
    assert posts == [25, 25]


def test_backend_owned_dispatch_waits_for_the_persisted_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str, str | None]] = []
    statuses = iter(["running", "completed"])
    monkeypatch.setenv("UNDERCOVER_HANDLER_ACCESS_TOKEN", "handler-token")
    monkeypatch.setattr(queue.time, "sleep", lambda _seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (request.method, request.url.path, request.headers.get("authorization"))
        )
        if request.method == "POST":
            assert json.loads(request.content) == {"claim_cap": 3}
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(
            200,
            json={
                "status": next(statuses),
                "summary": "Dispatched 3 claims.",
                "todos": [{"status": "done"}] * 3,
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(3, client=client) == "Dispatched 3 claims."
        assert not client.is_closed
    assert seen == [
        ("POST", "/api/dispatches/capped", "Bearer handler-token"),
        ("GET", "/api/runs/RUN-1", "Bearer handler-token"),
        ("GET", "/api/runs/RUN-1", "Bearer handler-token"),
    ]


@pytest.mark.parametrize("status", ["paused", "stopped", "failed", "cancelled"])
def test_noncompleted_dispatch_does_not_report_success(status: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(200, json={"status": status, "summary": None})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        assert queue.work_queue(30, client=client) == f"Dispatch RUN-1 {status}."


def test_custom_local_workers_are_refused_before_dispatch() -> None:
    def worker(
        _api: BackendApi, _claim: str, _thread: str, _model: BaseChatModel
    ) -> str:
        pytest.fail("Local workers must never be invoked")

    with pytest.raises(ValueError, match="overrides are not supported"):
        queue.work_queue(25, worker=worker)
    with pytest.raises(ValueError, match="overrides are not supported"):
        queue.work_queue(25, llm_factory=lambda: cast(BaseChatModel, object()))


def test_explicit_client_authentication_takes_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNDERCOVER_HANDLER_ACCESS_TOKEN", "other-token")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer client-token"
        if request.method == "POST":
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "summary": "done",
                "todos": [{"status": "done"}] * 25,
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="http://backend",
        headers={"Authorization": "Bearer client-token"},
    ) as client:
        assert queue.work_queue(25, client=client) == "done"


@pytest.mark.parametrize("failure", ["network", "server"])
def test_uncertain_delivery_is_not_retried(failure: str) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if failure == "network":
            raise httpx.ReadTimeout("no response", request=request)
        return httpx.Response(503, json={"detail": "delivery uncertain"})

    with (
        httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ) as client,
        pytest.raises(RuntimeError, match="check the current dispatch"),
    ):
        queue.work_queue(25, client=client)
    assert calls == 1


def test_uncertain_later_batch_is_not_retried() -> None:
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content)["claim_cap"])
            if len(posts) == 2:
                raise httpx.ReadTimeout("no response", request=request)
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(
            200, json={"status": "completed", "todos": [{"status": "done"}] * 25}
        )

    with (
        httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ) as client,
        pytest.raises(RuntimeError, match="check the current dispatch"),
    ):
        queue.work_queue(30, client=client)
    assert posts == [25, 5]


def test_poll_failure_identifies_the_existing_dispatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(503, json={"detail": "unavailable"})

    with (
        httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://backend"
        ) as client,
        pytest.raises(RuntimeError, match="dispatch RUN-1"),
    ):
        queue.work_queue(25, client=client)


def test_queue_uses_backend_created_dispatch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads: list[dict[str, object]] = []

    def invoke(payload: dict[str, object]) -> dict[str, bool]:
        payloads.append(payload)
        return {"accepted": True}

    def pause(_seconds: float) -> None:
        payload = payloads[0]
        run_id = payload["run_id"]
        response = client.post(
            f"/api/runs/{run_id}/agent-pause",
            json={
                "kind": "dispatch",
                "work_id": run_id,
                "lease_token": payload["lease_token"],
            },
        )
        assert response.status_code == 200

    monkeypatch.delenv("UNDERCOVER_HANDLER_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(invocation, "invoke_agent", invoke)
    monkeypatch.setattr(queue.time, "sleep", pause)
    result = queue.work_queue(25, client=cast(httpx.Client, client))
    assert result == f"Dispatch {payloads[0]['run_id']} paused."
    assert payloads[0]["operation"] == "work_run"


def test_all_queue_uses_one_snapshot_and_never_reschedules_claims() -> None:
    initial = [f"CLM-{index}" for index in range(28)]
    batches: list[list[str]] = []
    snapshot_reads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal snapshot_reads
        if request.url.path == "/api/claims/available":
            snapshot_reads += 1
            return httpx.Response(200, json=[{"claim_id": item} for item in initial])
        if request.method == "POST":
            assert request.url.path == "/api/dispatches/snapshot-batch"
            batches.append(json.loads(request.content)["claim_ids"])
            return httpx.Response(
                200, json={"status": "started", "run_id": f"RUN-{len(batches)}"}
            )
        todos = [{"claim_id": item, "status": "done"} for item in batches[-1]]
        if len(batches) == 1:
            todos[0]["status"] = "left_for_handler"
        return httpx.Response(200, json={"status": "completed", "todos": todos})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        outcome = queue.run_all_queue(client)
    assert snapshot_reads == 1
    assert batches == [initial[:25], initial[25:]]
    assert outcome.failed


def test_all_queue_empty_snapshot_makes_no_dispatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/claims/available"
        return httpx.Response(200, json=[])

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        outcome = queue.run_all_queue(client)
    assert outcome == queue.QueueOutcome("No eligible claims.", False)


def test_all_queue_integrates_with_snapshot_backend(
    client: TestClient, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute("UPDATE claims SET status = 'paid'")
    for index in range(28):
        db.execute(
            "INSERT INTO claims (claim_id, policy_id, customer_id, claim_type, "
            "submitted_on, incident_date, incident_location, summary, story, items, "
            "amount_claimed, documents) SELECT ?, policy_id, customer_id, claim_type, "
            "submitted_on, incident_date, incident_location, summary, story, items, "
            "amount_claimed, documents FROM claims WHERE claim_id = ?",
            (f"TEST-{index:02}", "CLM-1001"),
        )
    invocations: list[str] = []

    def invoke(payload: dict[str, object]) -> dict[str, bool]:
        run_id = str(payload["run_id"])
        invocations.append(run_id)
        db.execute(
            "UPDATE harness_todos SET status = 'done' WHERE run_id = ?", (run_id,)
        )
        db.execute("UPDATE claims SET status = 'waiting' WHERE claim_id = 'CLM-1001'")
        response = client.post(
            f"/api/runs/{run_id}/complete",
            json={"summary": "done", "lease_token": payload["lease_token"]},
        )
        assert response.status_code == 200
        return {"accepted": True}

    monkeypatch.delenv("UNDERCOVER_HANDLER_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(invocation, "invoke_agent", invoke)
    outcome = queue.run_all_queue(cast(httpx.Client, client))
    runs = [client.get(f"/api/runs/{run_id}").json() for run_id in invocations]
    ids = [todo["claim_id"] for run in runs for todo in run["todos"]]
    assert not outcome.failed
    assert [len(run["todos"]) for run in runs] == [25, 3]
    assert set(ids) == {f"TEST-{index:02}" for index in range(28)}
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("status", ["paused", "stopped", "failed", "cancelled"])
def test_all_queue_stops_after_unsuccessful_batch(status: str) -> None:
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/claims/available":
            return httpx.Response(
                200, json=[{"claim_id": str(index)} for index in range(30)]
            )
        if request.method == "POST":
            posts.append(request.url.path)
            return httpx.Response(200, json={"status": "started", "run_id": "RUN-1"})
        return httpx.Response(200, json={"status": status})

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://backend"
    ) as client:
        outcome = queue.run_all_queue(client)
    assert outcome.failed
    assert outcome.summary == f"Dispatch RUN-1 {status}."
    assert len(posts) == 1


@pytest.mark.parametrize("arguments", [[], ["--cap", "5"]])
def test_cli_returns_nonzero_for_failed_work(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    outcome = queue.QueueOutcome("Dispatch stopped.", True)
    monkeypatch.setattr(worker.sys, "argv", ["agent.worker", *arguments])
    monkeypatch.setattr(worker, "run_all_queue", lambda: outcome)
    monkeypatch.setattr(worker, "run_capped_queue", lambda _cap: outcome)
    with pytest.raises(SystemExit) as error:
        worker.main()
    assert error.value.code == 1
    assert capsys.readouterr().out == "Dispatch stopped.\n"


@pytest.mark.parametrize(("arguments", "cap"), [([], None), (["--cap", "30"], 30)])
def test_cli_dispatches_queue_through_backend(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    cap: int | None,
) -> None:
    calls: list[int | None] = []
    monkeypatch.setattr(worker.sys, "argv", ["agent.worker", *arguments])
    monkeypatch.setattr(
        worker,
        "run_capped_queue",
        lambda requested: (
            calls.append(requested) or queue.QueueOutcome("summary", False)
        ),
    )
    monkeypatch.setattr(
        worker,
        "run_all_queue",
        lambda: calls.append(None) or queue.QueueOutcome("summary", False),
    )
    worker.main()
    assert calls == [cap]
    assert capsys.readouterr().out == "summary\n"

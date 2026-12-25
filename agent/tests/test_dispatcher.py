"""Tests for bounded, model-free claim dispatch."""

import threading
import time
from typing import Any, cast

from langchain_core.language_models import BaseChatModel

from agent.api import BackendApi
from agent.dispatcher import build_dispatcher, run_dispatch


class FakeApi:
    """Small backend stand-in for dispatcher tests."""

    def __init__(self) -> None:
        self.claim_id: str | None = None
        self.claim_lease_token: str | None = None
        self.claims = [
            {"claim_id": f"CLM-{index}", "status": "waiting", "thread_id": None}
            for index in range(5)
        ]

    def list_available_claims(self) -> list[dict[str, Any]]:
        return self.claims

    def get_queue_run(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "todos": self.claims}

    def start_claim(self, claim_id: str) -> dict[str, Any]:
        for claim in self.claims:
            if claim["claim_id"] == claim_id:
                claim["thread_id"] = f"{claim_id}-persisted"
                return {
                    "thread_id": claim["thread_id"],
                    "claim_lease_token": f"token-{claim_id}",
                }
        raise AssertionError(f"unknown claim {claim_id}")

    def for_claim(self, claim_id: str, token: str) -> Any:
        class Bound:
            claim_lease_token = token

            def __init__(self) -> None:
                self.claim_id = claim_id

            def __getattr__(self, name: str) -> Any:
                return getattr(parent, name)

        parent = self
        return Bound()

    def heartbeat_claim_capability(self, claim_id: str, token: str) -> None:
        del claim_id, token

    def release_claim_capability(self, claim_id: str, token: str) -> None:
        del claim_id, token

    def start_run_claim(self, run_id: str, claim_id: str) -> None:
        del run_id, claim_id

    def complete_run_claim(self, run_id: str, claim_id: str, summary: str) -> None:
        del run_id, claim_id, summary

    def admit_breaker(self, category: str) -> dict[str, Any]:
        del category
        return {"allowed": True}

    def record_breaker_success(self, category: str) -> dict[str, Any]:
        del category
        return {"state": "closed"}

    def retry_run_claim(self, run_id: str, claim_id: str, reason: str) -> None:
        raise AssertionError(f"unexpected retry for {run_id}/{claim_id}: {reason}")


def test_dispatcher_respects_max_concurrency() -> None:
    """Fan-out never has more active workers than the requested bound."""
    fake = FakeApi()
    lock = threading.Lock()
    active = 0
    maximum = 0

    def worker(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        del claim_id, thread_id, model
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return "done"

    def fake_model() -> BaseChatModel:
        return cast(BaseChatModel, object())

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=fake_model,
        worker=worker,
    )
    result = graph.invoke(
        {"run_id": "RUN-1", "concurrency": 2, "claims": [], "results": []},
        config={"max_concurrency": 2},
    )

    assert maximum <= 2
    assert len(result["results"]) == 5


def test_dispatcher_handles_twenty_five_claims_with_a_stub_worker() -> None:
    fake = FakeApi()
    fake.claims = [
        {"claim_id": f"CLM-{index}", "status": "waiting", "thread_id": None}
        for index in range(25)
    ]
    processed: list[str] = []
    lock = threading.Lock()

    def worker(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        with lock:
            processed.append(claim_id)
        return "done"

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=worker,
    )
    result = graph.invoke(
        {"run_id": "RUN-25", "concurrency": 25, "claims": [], "results": []},
        config={"max_concurrency": 25},
    )
    assert len(result["results"]) == 25
    assert len(set(processed)) == 25


def test_dispatcher_uses_the_thread_id_persisted_by_start_claim() -> None:
    """A fresh claim worker must use the backend-owned checkpoint key."""
    fake = FakeApi()
    observed: list[str] = []

    def worker(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        del claim_id, model
        observed.append(thread_id)
        return "done"

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=worker,
    )
    graph.invoke(
        {"run_id": "RUN-1", "concurrency": 1, "claims": [], "results": []},
        config={"max_concurrency": 1},
    )

    assert observed == [f"CLM-{index}-persisted" for index in range(5)]


class BreakerApi(FakeApi):
    """Fake backend with an in-memory circuit breaker."""

    def __init__(self) -> None:
        super().__init__()
        self.state = "closed"
        self.failures = 0
        self.paused = False
        self.retries: list[str] = []
        self.activity: list[str] = []

    def get_queue_run(self, run_id: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "status": "paused" if self.paused else "running",
            "todos": self.claims,
        }

    def admit_breaker(self, category: str) -> dict[str, Any]:
        del category
        return {"allowed": self.state == "closed"}

    def record_breaker_failure(self, category: str, reason: str) -> dict[str, Any]:
        del category, reason
        self.failures += 1
        if self.failures >= 2:
            self.state = "open"
        return {"state": self.state}

    def record_breaker_success(self, category: str) -> dict[str, Any]:
        del category
        self.failures = 0
        return {"state": self.state}

    def record_run_activity(
        self, run_id: str, claim_id: str, kind: str, message: str
    ) -> None:
        del run_id, claim_id, message
        self.activity.append(kind)

    def pause_queue_run(self, run_id: str) -> dict[str, Any]:
        del run_id
        self.paused = True
        return {}

    def retry_run_claim(self, run_id: str, claim_id: str, reason: str) -> None:
        del run_id
        self.retries.append(claim_id)


def test_repeated_model_failures_open_the_breaker_and_pause_the_run() -> None:
    fake = BreakerApi()

    def failing(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        del thread_id, model
        raise ValueError(f"{claim_id} could not be decided")

    result = run_dispatch(
        cast(BackendApi, fake),
        "RUN-1",
        1,
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=failing,
    )

    assert fake.state == "open"
    assert fake.paused
    assert fake.activity == ["circuit_open"]
    assert len(fake.retries) == 2
    assert any(
        item["status"] == "deferred"
        for item in cast(list[dict[str, str]], result["results"])
    )


def test_breaker_pause_waits_for_all_fanout_workers() -> None:
    active, opened, finish, paused = (threading.Event() for _ in range(4))

    class ConcurrentBreakerApi(BreakerApi):
        def record_breaker_failure(self, category: str, reason: str) -> dict[str, Any]:
            self.state = "open"
            opened.set()
            return {"state": self.state}

        def pause_queue_run(self, run_id: str) -> dict[str, Any]:
            paused.set()
            return super().pause_queue_run(run_id)

    fake = ConcurrentBreakerApi()
    fake.claims = fake.claims[:2]
    errors: list[Exception] = []
    results: list[dict[str, object]] = []

    def worker(_: BackendApi, claim_id: str, _thread_id: str, _model: object) -> str:
        if claim_id == "CLM-0":
            active.set()
            assert finish.wait(5)
            return "done"
        assert active.wait(5)
        raise ValueError("outage")

    def run() -> None:
        try:
            results.append(
                run_dispatch(
                    cast(BackendApi, fake),
                    "RUN-1",
                    2,
                    llm_factory=lambda: cast(BaseChatModel, object()),
                    worker=worker,
                )
            )
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    try:
        thread.start()
        assert opened.wait(5)
        assert not paused.wait(0.1)
    finally:
        finish.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors
    assert paused.is_set()
    assert {
        item["status"] for item in cast(list[dict[str, str]], results[0]["results"])
    } == {"completed", "failed"}


def test_a_non_transient_failure_is_retried_once_in_the_same_dispatch() -> None:
    """A claim that fails goes back and is tried once more in the same dispatch."""
    fake = BreakerApi()
    attempts: dict[str, int] = {}

    def flaky(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        del thread_id, model
        attempts[claim_id] = attempts.get(claim_id, 0) + 1
        if attempts[claim_id] == 1:
            raise ValueError(f"{claim_id} failed on the first attempt")
        return "decided on retry"

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=flaky,
    )
    result = graph.invoke(
        {"run_id": "RUN-1", "concurrency": 1, "claims": [], "results": []},
        config={"max_concurrency": 1},
    )

    assert {item["status"] for item in result["results"]} == {"completed"}
    assert fake.retries == []
    assert all(count == 2 for count in attempts.values())


def test_a_transient_failure_retries_in_place_and_leaves_the_claim_in_progress() -> (
    None
):
    """A rate-limited claim keeps the same attempt and never reaches 'failed'."""
    fake = BreakerApi()
    attempts: dict[str, int] = {}

    def rate_limited(
        _: BackendApi, claim_id: str, thread_id: str, model: object
    ) -> str:
        del thread_id, model
        attempts[claim_id] = attempts.get(claim_id, 0) + 1
        raise TimeoutError(f"{claim_id} timed out")

    graph = build_dispatcher(
        cast(BackendApi, fake),
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=rate_limited,
        sleep=lambda _: None,
    )
    result = graph.invoke(
        {"run_id": "RUN-1", "concurrency": 2, "claims": [], "results": []},
        config={"max_concurrency": 2},
    )

    assert {item["status"] for item in result["results"]} == {"in_progress"}
    assert fake.retries == []
    assert fake.state == "closed"
    assert all(count == 3 for count in attempts.values())


def test_an_open_breaker_defers_claims_without_starting_them() -> None:
    fake = BreakerApi()
    fake.state = "open"
    started: list[str] = []

    def worker(_: BackendApi, claim_id: str, thread_id: str, model: object) -> str:
        started.append(claim_id)
        return "done"

    result = run_dispatch(
        cast(BackendApi, fake),
        "RUN-1",
        2,
        llm_factory=lambda: cast(BaseChatModel, object()),
        worker=worker,
    )

    assert started == []
    assert {
        item["status"] for item in cast(list[dict[str, str]], result["results"])
    } == {"deferred"}
    assert fake.paused

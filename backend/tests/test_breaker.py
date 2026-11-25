"""Tests for the persisted circuit breaker."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from backend.breaker import BreakerRepository
from backend.database import Database


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


def make() -> tuple[BreakerRepository, Clock, Database]:
    db = Database(":memory:")
    clock = Clock()
    return BreakerRepository(db, clock, threshold=3, cooldown_seconds=60), clock, db


def test_opens_after_consecutive_failures_and_blocks_work() -> None:
    breaker, _, db = make()
    for _ in range(2):
        assert breaker.record_failure("model", "timeout").state == "closed"
    assert breaker.record_failure("model", "timeout").state == "open"
    admission = breaker.admit("model")
    assert not admission.allowed
    assert breaker.admit("backend").allowed
    db.close()


def test_success_resets_the_count() -> None:
    breaker, _, db = make()
    breaker.record_failure("model", "timeout")
    breaker.record_failure("model", "timeout")
    breaker.record_success("model")
    assert breaker.record_failure("model", "timeout").state == "closed"
    db.close()


def test_one_probe_after_cooldown_then_close_or_reopen() -> None:
    breaker, clock, db = make()
    for _ in range(3):
        breaker.record_failure("model", "timeout")
    clock.advance(59)
    assert not breaker.admit("model").allowed
    clock.advance(1)
    probe = breaker.admit("model")
    assert probe.allowed
    assert probe.probe
    assert probe.breaker.state == "half_open"
    assert not breaker.admit("model").allowed
    assert breaker.record_failure("model", "still down").state == "open"
    clock.advance(60)
    assert breaker.admit("model").probe
    assert breaker.record_success("model").state == "closed"
    assert breaker.admit("model").allowed
    db.close()


def test_a_lost_probe_is_retried_after_another_cooldown() -> None:
    breaker, clock, db = make()
    for _ in range(3):
        breaker.record_failure("backend", "down")
    clock.advance(60)
    assert breaker.admit("backend").probe
    clock.advance(60)
    assert breaker.admit("backend").probe
    db.close()


def test_breakers_are_served_by_the_api(client: TestClient) -> None:
    assert [item["state"] for item in client.get("/api/breakers").json()] == [
        "closed",
        "closed",
    ]
    for _ in range(3):
        client.post("/api/breakers/model/failure", json={"reason": "timeout"})
    assert client.post("/api/breakers/model/admit").json()["allowed"] is False
    assert client.post("/api/breakers/model/success").json()["state"] == "closed"

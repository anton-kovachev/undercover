from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from backend.database import Database
from backend.work_coordination import STALE_REASON, WorkCoordinator, WorkKind, WorkLease


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value


def no_stale(work: WorkLease, reason: str) -> None:
    raise AssertionError(f"Unexpected stale work: {work}, {reason}")


def test_concurrent_claims_have_exactly_one_winner(tmp_path: Path) -> None:
    path = str(tmp_path / "coordination.sqlite")
    first, second = Database(path), Database(path)
    WorkCoordinator(first).initialize()
    barrier = Barrier(2)

    def claim(db: Database, work_id: str) -> bool:
        barrier.wait()
        with db.transaction():
            return WorkCoordinator(db).claim("dispatch", work_id, no_stale).acquired

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda p: claim(*p), [(first, "1"), (second, "2")]))
        assert sorted(results) == [False, True]
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("kind", ["dispatch", "evaluation", "round"])
def test_heartbeat_release_and_fencing(kind: WorkKind) -> None:
    db = Database(":memory:")
    clock = Clock()
    coordinator = WorkCoordinator(db, clock)
    coordinator.initialize()
    coordinator.initialize()
    try:
        with db.transaction():
            lease = coordinator.claim(kind, "id", no_stale).work
        wrong = replace(lease, token=uuid4().hex)
        with db.transaction():
            assert not coordinator.heartbeat(wrong)
            assert not coordinator.release(wrong)
            assert coordinator.heartbeat(lease)
        with db.transaction():
            assert coordinator.release(lease)
            assert not coordinator.release(lease)
            new = coordinator.claim(kind, "id", no_stale).work
            assert new.token != lease.token
            assert not coordinator.heartbeat(lease)
            assert not coordinator.release(lease)
        assert coordinator.current() == new
    finally:
        db.close()


def test_fresh_heartbeat_and_stale_reclamation_are_transactional() -> None:
    db = Database(":memory:")
    clock = Clock()
    coordinator = WorkCoordinator(db, clock)
    coordinator.initialize()
    db.execute("CREATE TABLE stopped_work (work_id TEXT, reason TEXT)")

    def stop(work: WorkLease, reason: str) -> None:
        db.execute("INSERT INTO stopped_work VALUES (?, ?)", (work.work_id, reason))

    try:
        with db.transaction():
            lease = coordinator.claim("round", "old", no_stale).work
        clock.value += timedelta(minutes=4)
        with db.transaction():
            assert coordinator.heartbeat(lease)
        clock.value += timedelta(minutes=4, seconds=59)
        with db.transaction():
            refused = coordinator.claim("evaluation", "new", no_stale)
            assert not refused.acquired
            assert refused.work.token == lease.token
        clock.value += timedelta(seconds=1)

        def claim_then_abort() -> None:
            with db.transaction():
                assert coordinator.claim("evaluation", "new", stop).acquired
                raise RuntimeError("abort")

        with pytest.raises(RuntimeError, match="abort"):
            claim_then_abort()
        assert db.fetch_all("SELECT * FROM stopped_work") == []
        assert coordinator.current() is not None
        with db.transaction():
            assert not coordinator.heartbeat(lease)
            result = coordinator.claim("evaluation", "new", stop)
            assert result.acquired
        rows = db.fetch_all("SELECT * FROM stopped_work")
        assert [(row["work_id"], row["reason"]) for row in rows] == [
            ("old", STALE_REASON)
        ]
        assert coordinator.current() == result.work
        row = db.fetch_one("SELECT last_stop_reason FROM work_coordination")
        assert row is not None
        assert row["last_stop_reason"] == STALE_REASON
        with db.transaction():
            assert not coordinator.release(lease)
    finally:
        db.close()


def test_restart_recovers_stale_work(tmp_path: Path) -> None:
    path = str(tmp_path / "restart.sqlite")
    clock = Clock()
    first = Database(path)
    coordinator = WorkCoordinator(first, clock)
    coordinator.initialize()
    with first.transaction():
        old = coordinator.claim("dispatch", "old", no_stale).work
    first.close()
    clock.value += timedelta(minutes=5)
    second = Database(path)
    coordinator = WorkCoordinator(second, clock)
    coordinator.initialize()
    stopped: list[tuple[WorkLease, str]] = []
    try:
        with second.transaction():
            result = coordinator.claim(
                "round", "new", lambda work, reason: stopped.append((work, reason))
            )
        assert result.acquired
        assert stopped == [(old, STALE_REASON)]
    finally:
        second.close()

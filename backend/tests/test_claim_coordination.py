from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from backend.claim_coordination import ClaimCoordinator
from backend.database import Database
from backend.work_coordination import WorkCoordinator
from backend.workflow import WorkflowError


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value


def test_direct_claim_takeover_rejects_old_capability(db: Database) -> None:
    clock = Clock()
    coordinator = ClaimCoordinator(db, clock)
    coordinator.initialize()
    with db.transaction():
        old = coordinator.issue("CLM-1001", "direct")
    with pytest.raises(WorkflowError), db.transaction():
        coordinator.issue("CLM-1001", "resume")
    clock.value += timedelta(minutes=5)
    with db.transaction():
        new = coordinator.issue("CLM-1001", "resume")
    assert new.token != old.token
    with pytest.raises(WorkflowError), db.transaction():
        coordinator.require_current("CLM-1001", old.token)
    with db.transaction():
        coordinator.require_current("CLM-1001", new.token)
        assert not coordinator.release("CLM-1001", old.token)
        assert coordinator.release("CLM-1001", new.token)


def test_global_takeover_revokes_old_claim_before_claim_lease_expires(
    db: Database,
) -> None:
    clock = Clock()
    work = WorkCoordinator(db, clock)
    claims = ClaimCoordinator(db, clock)
    claims.initialize()
    db.execute(
        "INSERT INTO harness_runs "
        "(run_id, status, claim_cap, created_at, updated_at) "
        "VALUES ('old', 'running', 1, 'now', 'now'), "
        "('new', 'running', 1, 'now', 'now')"
    )
    db.execute(
        "INSERT INTO harness_todos "
        "(run_id, claim_id, status, created_at, updated_at) VALUES "
        "('old', 'CLM-1001', 'in_progress', 'now', 'now'), "
        "('new', 'CLM-1001', 'to_do', 'now', 'now')"
    )
    with db.transaction():
        old_work = work.claim("dispatch", "old", lambda *_: None).work
        old = claims.issue("CLM-1001", "dispatch", old_work)
    clock.value += timedelta(minutes=4)
    with db.transaction():
        claims.heartbeat("CLM-1001", old.token)
    clock.value += timedelta(minutes=1)
    with db.transaction():
        new_work = work.claim("dispatch", "new", lambda *_: None).work
        new = claims.issue("CLM-1001", "dispatch", new_work)

    def decide(token: str) -> None:
        with db.transaction():
            claims.require_current("CLM-1001", token)
            db.execute(
                "UPDATE claims SET decision = 'decline' WHERE claim_id = ?",
                ("CLM-1001",),
            )

    with pytest.raises(WorkflowError):
        decide(old.token)
    untouched = db.fetch_one(
        "SELECT decision FROM claims WHERE claim_id = ?", ("CLM-1001",)
    )
    assert untouched is not None
    assert untouched["decision"] is None
    decide(new.token)
    decided = db.fetch_one(
        "SELECT decision FROM claims WHERE claim_id = ?", ("CLM-1001",)
    )
    assert decided is not None
    assert decided["decision"] == "decline"


def test_global_work_cannot_acquire_unrelated_claim(db: Database) -> None:
    work = WorkCoordinator(db)
    claims = ClaimCoordinator(db)
    claims.initialize()
    db.execute(
        "INSERT INTO harness_runs "
        "(run_id, status, claim_cap, created_at, updated_at) "
        "VALUES ('run', 'running', 1, 'now', 'now')"
    )
    with db.transaction():
        parent = work.claim("dispatch", "run", lambda *_: None).work
    with pytest.raises(WorkflowError), db.transaction():
        claims.issue("CLM-1001", "dispatch", parent)


def test_independent_claim_ownership_and_wrong_token(db: Database) -> None:
    coordinator = ClaimCoordinator(db)
    coordinator.initialize()
    with db.transaction():
        first = coordinator.issue("CLM-1001", "direct")
        second = coordinator.issue("CLM-1002", "resume")
    with pytest.raises(WorkflowError), db.transaction():
        coordinator.require_current("CLM-1002", first.token)
    with db.transaction():
        coordinator.heartbeat("CLM-1001", first.token)
        coordinator.heartbeat("CLM-1002", second.token)


def test_existing_resume_lease_cannot_be_stolen(db: Database) -> None:
    clock = Clock()
    coordinator = ClaimCoordinator(db, clock)
    coordinator.initialize()
    db.execute(
        "INSERT INTO claim_resume_leases (claim_id, token, heartbeat_at) "
        "VALUES (?, ?, ?)",
        ("CLM-1001", "existing", clock.value.isoformat()),
    )
    with pytest.raises(WorkflowError), db.transaction():
        coordinator.issue("CLM-1001", "direct")
    with db.transaction():
        coordinator.issue("CLM-1002", "direct")
    clock.value += timedelta(minutes=5, microseconds=1)
    with db.transaction():
        coordinator.issue("CLM-1001", "direct")


def test_concurrent_issue_has_one_winner(tmp_path: Path, db: Database) -> None:
    # Copy only the claim row into a shared SQLite database for two connections.
    path = str(tmp_path / "claims.sqlite")
    first, second = Database(path), Database(path)
    row = db.fetch_one("SELECT * FROM claims WHERE claim_id = 'CLM-1001'")
    assert row is not None
    columns = list(row.keys())
    first.execute(
        f"INSERT INTO claims ({','.join(columns)}) "  # noqa: S608
        f"VALUES ({','.join('?' for _ in columns)})",
        tuple(row),
    )
    WorkCoordinator(first).initialize()
    ClaimCoordinator(first).initialize()
    barrier = Barrier(2)

    def issue(connection: Database) -> bool:
        barrier.wait()
        try:
            with connection.transaction():
                ClaimCoordinator(connection).issue("CLM-1001", "direct")
            return True
        except WorkflowError:
            return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(issue, [first, second])) == [False, True]
    finally:
        first.close()
        second.close()

"""Offline tests of the transaction boundary used by the PostgreSQL saver."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver

from agent import dispatcher
from agent.checkpoint import FencedPostgresSaver
from backend.claim_coordination import ClaimCoordinator
from backend.database import Database
from backend.pg_pool import get_pool
from backend.seed import seed
from backend.settings import DATA_DIR
from backend.workflow import WorkflowError


class Cursor:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.row: Any = None

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> "Cursor":
        self.row = self.db.fetch_one(sql.replace("%s", "?"), params)
        return self

    def fetchone(self) -> Any:
        return self.row

    def __enter__(self) -> "Cursor":
        return self

    def __exit__(self, *_args: object) -> None:
        pass


class Connection:
    def __init__(self, db: Database) -> None:
        self.db = db

    def transaction(self) -> Any:
        return self.db.transaction()

    def cursor(self, **_kwargs: object) -> Cursor:
        return Cursor(self.db)


class Pool:
    def __init__(self, db: Database) -> None:
        self.db = db

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        yield Connection(self.db)


def test_checkpoint_write_serializes_with_takeover_and_rejects_old_owner(
    client: TestClient, db: Database
) -> None:
    claim_id = "CLM-1001"
    endpoint = f"/api/claims/{claim_id}"
    first = client.post(f"{endpoint}/start-direct").json()
    old = FencedPostgresSaver(
        Pool(db), claim_id, first["thread_id"], first["claim_lease_token"]
    )
    entered, finish, taking_over = Event(), Event(), Event()

    def old_write() -> None:
        with old._cursor(pipeline=True) as cursor:
            entered.set()
            assert finish.wait(5)
            cursor.execute(
                "UPDATE claims SET reason = %s WHERE claim_id = %s",
                ("old checkpoint committed", claim_id),
            )

    def takeover() -> dict[str, Any]:
        taking_over.set()
        db.execute(
            "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 WHERE claim_id = ?",
            (claim_id,),
        )
        response = client.post(f"{endpoint}/start-direct")
        assert response.status_code == 200
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(old_write)
        assert entered.wait(5)
        new_owner = pool.submit(takeover)
        assert taking_over.wait(5)
        assert not new_owner.done()
        finish.set()
        writer.result(timeout=5)
        current = new_owner.result(timeout=5)

    with (
        pytest.raises(WorkflowError, match="capability is not current"),
        old._cursor(pipeline=True),
    ):
        pytest.fail("A stale worker acquired the checkpoint write transaction")

    new = FencedPostgresSaver(
        Pool(db), claim_id, current["thread_id"], current["claim_lease_token"]
    )
    with new._cursor(pipeline=True) as cursor:
        cursor.execute(
            "UPDATE claims SET reason = %s WHERE claim_id = %s",
            ("current checkpoint committed", claim_id),
        )
    assert client.get(endpoint).json()["reason"] == "current checkpoint committed"


def test_wrong_thread_is_rejected_before_a_checkpoint_write(
    client: TestClient, db: Database
) -> None:
    first = client.post("/api/claims/CLM-1001/start-direct").json()
    saver = FencedPostgresSaver(
        Pool(db), "CLM-1001", first["thread_id"], first["claim_lease_token"]
    )
    with pytest.raises(WorkflowError, match="thread is not owned"):
        saver.put({"configurable": {"thread_id": "other"}}, {}, {}, {})


def test_sent_back_claim_without_interrupt_never_replays_unreviewed_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = Mock()
    graph.get_state.return_value.interrupts = []
    monkeypatch.setattr(dispatcher, "build_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(dispatcher, "screening_model", lambda: None)
    with pytest.raises(RuntimeError, match="no saved handler review interrupt"):
        dispatcher.sent_back_answer(Mock(), "CLM-1", "thread", Mock())


@pytest.mark.skipif(
    not os.getenv("POSTGRES_INTEGRATION_TEST_URL"),
    reason="Requires a disposable PostgreSQL test database",
)
def test_real_postgres_checkpoint_and_intermediate_writes_are_fenced() -> None:
    url = os.environ["POSTGRES_INTEGRATION_TEST_URL"]
    db = Database(url, durable=True)
    seed(db, DATA_DIR)
    coordinator = ClaimCoordinator(db)
    coordinator.initialize()
    claim_id = "CLM-1001"
    thread_id = "checkpoint-fence-test"
    with db.transaction():
        db.execute(
            "DELETE FROM claim_work_capabilities WHERE claim_id = ?", (claim_id,)
        )
        db.execute(
            "UPDATE claims SET thread_id = ? WHERE claim_id = ?", (thread_id, claim_id)
        )
        old_token = coordinator.issue(claim_id, "direct").token
    pool = get_pool(url, options="-c search_path=undercover", prepare_threshold=None)
    PostgresSaver(pool).setup()
    old = FencedPostgresSaver(pool, claim_id, thread_id, old_token)
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    checkpoint = empty_checkpoint()
    saved = old.put(
        config, checkpoint, {"source": "input", "step": 0, "parents": {}}, {}
    )
    old.put_writes(saved, [("pending", "old")], "task-before-takeover")

    entered, finish, taking_over = Event(), Event(), Event()

    def hold_checkpoint_transaction() -> None:
        with old._cursor(pipeline=True):
            entered.set()
            assert finish.wait(5)

    def take_over() -> str:
        taking_over.set()
        with db.transaction():
            db.execute(
                "UPDATE claim_work_capabilities SET heartbeat_at_us = 0 "
                "WHERE claim_id = ?",
                (claim_id,),
            )
            return coordinator.issue(claim_id, "direct").token

    with ThreadPoolExecutor(max_workers=2) as executor:
        writer = executor.submit(hold_checkpoint_transaction)
        assert entered.wait(5)
        takeover = executor.submit(take_over)
        assert taking_over.wait(5)
        assert not takeover.done()
        finish.set()
        writer.result(timeout=5)
        current_token = takeover.result(timeout=5)
    with pytest.raises(WorkflowError, match="capability is not current"):
        old.put(config, empty_checkpoint(), {"source": "input", "step": 1}, {})
    with pytest.raises(WorkflowError, match="capability is not current"):
        old.put_writes(saved, [("pending", "stale")], "task-after-takeover")

    current = FencedPostgresSaver(pool, claim_id, thread_id, current_token)
    current.put_writes(saved, [("pending", "current")], "task-current")
    assert current.get_tuple(saved) is not None

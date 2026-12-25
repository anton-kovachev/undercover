"""PostgreSQL checkpoint writes fenced by the claim ownership transaction."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from backend.claim_coordination import ClaimCoordinator
from backend.database import Database
from backend.workflow import WorkflowError


class _TransactionDatabase:
    """Expose the current checkpoint transaction to the ownership coordinator."""

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    def fetch_one(self, sql: str, params: tuple[object, ...] = ()) -> Any:
        return self._cursor.execute(sql.replace("?", "%s"), params).fetchone()


class FencedPostgresSaver(PostgresSaver):
    """Fence each checkpoint and intermediate-write transaction."""

    def __init__(
        self,
        pool: Any,
        claim_id: str | None,
        thread_id: str | None,
        claim_token: str | None,
    ) -> None:
        super().__init__(pool)
        self._claim_id = claim_id
        self._thread_id = thread_id
        self._claim_token = claim_token

    def _check_thread(self, config: dict[str, Any]) -> None:
        if (
            not self._thread_id
            or config["configurable"]["thread_id"] != self._thread_id
        ):
            raise WorkflowError(409, "The checkpoint thread is not owned")

    def put(
        self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any
    ) -> Any:
        self._check_thread(config)
        return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self, config: Any, writes: Any, task_id: str, task_path: str = ""
    ) -> None:
        self._check_thread(config)
        super().put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id: str) -> None:
        raise NotImplementedError("Checkpoint deletion is backend-owned")

    @contextmanager
    def _cursor(self, *, pipeline: bool = False) -> Iterator[Any]:
        if not pipeline:
            with super()._cursor(pipeline=False) as cursor:
                yield cursor
            return
        if not self._claim_id or not self._claim_token or not self._thread_id:
            raise WorkflowError(409, "The checkpoint has no claim owner")
        pool = cast(Any, self.conn)
        with (
            self.lock,
            pool.connection() as connection,
            connection.transaction(),
            connection.cursor(binary=True, row_factory=dict_row) as cursor,
        ):
            db = cast(Database, _TransactionDatabase(cursor))
            ClaimCoordinator(db).require_current(self._claim_id, self._claim_token)
            claim = db.fetch_one(
                "SELECT thread_id FROM claims WHERE claim_id = ?", (self._claim_id,)
            )
            if claim is None or claim["thread_id"] != self._thread_id:
                raise WorkflowError(409, "The checkpoint thread is not current")
            yield cursor

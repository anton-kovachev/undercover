"""A bounded PostgreSQL connection pool shared by `backend/database.py` and
`agent/graph.py`'s durable checkpointer.

Each process that talks to Postgres (the backend API and the agent service)
gets its own pool, capped at `MAX_POOL_SIZE` connections, instead of opening
one raw `psycopg.connect()` per caller. Pools are cached per connection
string (and per `options`, since the backend and the checkpointer target
different schemas on the same database) so repeated calls within a process
reuse the same bounded pool.
"""

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MAX_POOL_SIZE = 4

_pools: dict[tuple[str, str | None], ConnectionPool[Any]] = {}


def get_pool(
    database_url: str, *, options: str | None = None, max_size: int = MAX_POOL_SIZE
) -> ConnectionPool[Any]:
    """Return this process's bounded pool for `database_url`, opened on first use."""
    key = (database_url, options)
    pool = _pools.get(key)
    if pool is None:
        kwargs: dict[str, Any] = {
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
        }
        if options:
            kwargs["options"] = options
        pool = ConnectionPool(database_url, max_size=max_size, kwargs=kwargs, open=True)
        pool.wait()
        _pools[key] = pool
    return pool

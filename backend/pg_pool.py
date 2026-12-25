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
STATEMENT_TIMEOUT_MS = 60_000

# Detect a silently dropped network path in about a minute instead of waiting
# forever on a half-open socket.
CONNECTION_SETTINGS: dict[str, Any] = {
    "connect_timeout": 15,
    "keepalives": 1,
    "keepalives_idle": 20,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}


def connection_options(options: str | None = None) -> str:
    """Add a server-side statement timeout to any extra startup options."""
    timeout = f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
    return f"{options} {timeout}" if options else timeout


_pools: dict[tuple[str, str | None, int | None], ConnectionPool[Any]] = {}


def get_pool(
    database_url: str,
    *,
    options: str | None = None,
    max_size: int = MAX_POOL_SIZE,
    prepare_threshold: int | None = 0,
) -> ConnectionPool[Any]:
    """Return this process's bounded pool for `database_url`, opened on first use."""
    key = (database_url, options, prepare_threshold)
    pool = _pools.get(key)
    if pool is None:
        kwargs: dict[str, Any] = {
            "autocommit": True,
            "prepare_threshold": prepare_threshold,
            "row_factory": dict_row,
            "options": connection_options(options),
            **CONNECTION_SETTINGS,
        }
        pool = ConnectionPool(
            database_url,
            max_size=max_size,
            kwargs=kwargs,
            open=True,
            check=ConnectionPool.check_connection,
            max_lifetime=1800,
            max_idle=300,
            timeout=20,
            reconnect_timeout=60,
        )
        pool.wait(timeout=30)
        _pools[key] = pool
    return pool

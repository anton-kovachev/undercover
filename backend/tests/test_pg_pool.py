from unittest.mock import patch

from backend import pg_pool


def test_pool_detects_dead_connections_instead_of_waiting_forever() -> None:
    pg_pool._pools.clear()
    with patch.object(pg_pool, "ConnectionPool") as pool_class:
        pg_pool.get_pool("postgresql://example/db", options="-c search_path=undercover")
    pg_pool._pools.clear()
    kwargs = pool_class.call_args.kwargs
    assert kwargs["check"] is pool_class.check_connection
    assert kwargs["timeout"] <= 30
    assert kwargs["kwargs"]["keepalives"] == 1
    assert kwargs["kwargs"]["tcp_user_timeout"] > 0
    assert "statement_timeout" in kwargs["kwargs"]["options"]
    assert "search_path=undercover" in kwargs["kwargs"]["options"]

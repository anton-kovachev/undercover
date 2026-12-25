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


def test_agent_pool_disables_prepared_statements_without_changing_backend() -> None:
    pg_pool._pools.clear()
    with patch.object(pg_pool, "ConnectionPool") as pool_class:
        pg_pool.get_pool("postgresql://example/db", prepare_threshold=None)
        pg_pool.get_pool("postgresql://example/db", prepare_threshold=0)
    assert pool_class.call_count == 2
    assert pool_class.call_args_list[0].kwargs["kwargs"]["prepare_threshold"] is None
    assert pool_class.call_args_list[1].kwargs["kwargs"]["prepare_threshold"] == 0
    pg_pool._pools.clear()

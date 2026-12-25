"""Tests for sent-back claim heartbeat ownership."""

import threading
from typing import cast

from agent import claim_lease
from agent.api import BackendApi


def test_lease_heartbeat_failure_signals_worker_to_stop(monkeypatch) -> None:
    called = threading.Event()

    class Api:
        def heartbeat_claim(self, claim_id: str, token: str) -> None:
            assert (claim_id, token) == ("CLM-1", "owner")
            called.set()
            raise RuntimeError("lease lost")

    monkeypatch.setattr(claim_lease, "HEARTBEAT_SECONDS", 0.01)
    with claim_lease.maintain_claim_lease(
        cast(BackendApi, Api()), "CLM-1", "owner"
    ) as lost:
        assert called.wait(1)
        assert lost.wait(1)

"""Lease heartbeats for a sent-back claim worker."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Event, Thread

from agent.api import BackendApi

logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 60


@contextmanager
def maintain_claim_lease(api: BackendApi, claim_id: str, token: str) -> Iterator[Event]:
    """Keep the lease alive while work runs; signal an uncertain renewal."""
    stopped = Event()
    lost = Event()

    def heartbeat() -> None:
        while not stopped.wait(HEARTBEAT_SECONDS):
            try:
                api.heartbeat_claim(claim_id, token)
            except Exception:
                logger.exception("Could not renew claim lease for %s", claim_id)
                lost.set()
                return

    thread = Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield lost
    finally:
        stopped.set()
        thread.join()


@contextmanager
def maintain_claim_capability(
    api: BackendApi, claim_id: str, token: str
) -> Iterator[Event]:
    """Keep a backend-issued claim capability fresh during model work."""
    stopped = Event()
    lost = Event()

    def heartbeat() -> None:
        while not stopped.wait(HEARTBEAT_SECONDS):
            try:
                api.heartbeat_claim_capability(claim_id, token)
            except Exception:
                logger.exception("Could not renew claim capability for %s", claim_id)
                lost.set()
                return

    thread = Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield lost
    finally:
        stopped.set()
        thread.join()

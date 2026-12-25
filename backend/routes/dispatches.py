"""Model-free dispatch operations."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend import invocation
from backend.database import Database
from backend.dependencies import (
    CurrentHandlerDep,
    DatabaseDep,
    HarnessDep,
    SharedAccessDep,
)
from backend.harness import HarnessRepository
from backend.invocation import AgentDeliveryError, AgentDeliveryUncertain, AgentRefusal
from backend.models import DispatchRequest, DispatchResponse, HarnessRun
from backend.work_coordination import CoordinatedWork, WorkBusy, WorkLease
from backend.workflow import WorkflowError

router = APIRouter(prefix="/api/dispatches")
MAX_DISPATCH_CLAIMS = 25


class CappedDispatchRequest(BaseModel):
    """Maximum number of claims for this sequential CLI dispatch batch."""

    claim_cap: int = Field(ge=1, strict=True)


class SnapshotDispatchRequest(BaseModel):
    """Claim IDs from one bounded initial queue snapshot."""

    claim_ids: list[str] = Field(min_length=1, max_length=MAX_DISPATCH_CLAIMS)


class NoAvailableClaims(WorkflowError):
    """No eligible claims were found while holding the coordination transaction."""

    def __init__(self) -> None:
        super().__init__(409, "There are no waiting claims to run")


@dataclass(frozen=True)
class DispatchSelection:
    """Bounds and optionally restricts the claims selected for one run."""

    claim_cap: int
    claim_ids: set[str] | None = None


@router.post("", operation_id="start_dispatch")
def create_dispatch(
    request: DispatchRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    current: CurrentHandlerDep,
) -> DispatchResponse:
    """Start a bounded background claim dispatch."""
    _require_action_handler(current)
    prepared = prepare_dispatch(db, harness, request.concurrency)
    if prepared is None:
        raise HTTPException(409, "There are no waiting claims to run")
    lease, run, _ = prepared
    send_dispatch(db, lease)
    return DispatchResponse(status="started", run_id=run.run_id)


@router.post("/capped", operation_id="start_capped_dispatch")
def create_capped_dispatch(
    request: CappedDispatchRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    current: CurrentHandlerDep,
) -> DispatchResponse:
    """Start a handler-authorized sequential dispatch with an explicit cap."""
    _require_action_handler(current)
    try:
        prepared = prepare_dispatch(
            db, harness, 1, selection=DispatchSelection(request.claim_cap)
        )
    except NoAvailableClaims:
        return DispatchResponse(status="empty", run_id=None)
    if prepared is None:
        raise HTTPException(409, "Could not create a dispatch")
    lease, run, _ = prepared
    send_dispatch(db, lease)
    return DispatchResponse(status="started", run_id=run.run_id)


@router.post("/snapshot-batch", operation_id="start_snapshot_dispatch")
def create_snapshot_dispatch(
    request: SnapshotDispatchRequest,
    db: DatabaseDep,
    harness: HarnessDep,
    current: CurrentHandlerDep,
) -> DispatchResponse:
    """Dispatch only eligible claims from the supplied initial snapshot."""
    _require_action_handler(current)
    claim_ids = set(request.claim_ids)
    if len(claim_ids) != len(request.claim_ids) or "" in claim_ids:
        raise HTTPException(422, "Claim IDs must be unique and nonempty")
    try:
        prepared = prepare_dispatch(
            db, harness, 1, selection=DispatchSelection(len(claim_ids), claim_ids)
        )
    except NoAvailableClaims:
        return DispatchResponse(status="empty", run_id=None)
    if prepared is None:
        raise HTTPException(409, "Could not create a dispatch")
    lease, run, _ = prepared
    send_dispatch(db, lease)
    return DispatchResponse(status="started", run_id=run.run_id)


def prepare_dispatch(
    db: Database,
    harness: HarnessRepository,
    concurrency: int,
    before_create: Callable[[], list[str]] | None = None,
    *,
    selection: DispatchSelection | None = None,
) -> tuple[WorkLease, HarnessRun, list[str]] | None:
    """Reserve and create a dispatch, optionally resetting failed claims atomically."""
    coordination = CoordinatedWork(db)
    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    try:
        with db.transaction():
            lease = coordination.claim("dispatch", run_id)
            changed = before_create() if before_create is not None else []
            if before_create is not None and not changed:
                coordination.leases.release(lease)
                return None
            available = harness.available_claims()
            claim_ids = selection.claim_ids if selection is not None else None
            if claim_ids is not None:
                available = [
                    claim for claim in available if claim.claim_id in claim_ids
                ]
            claim_cap = (
                selection.claim_cap if selection is not None else MAX_DISPATCH_CLAIMS
            )
            cap = min(len(available), claim_cap, MAX_DISPATCH_CLAIMS)
            if not cap:
                raise NoAvailableClaims()
            run = harness.start_in_transaction(
                run_id, cap, concurrency, claim_ids=claim_ids
            )
            return lease, run, changed
    except WorkBusy as error:
        raise HTTPException(409, str(error)) from error


def send_dispatch(
    db: Database, lease: WorkLease, on_failure: Callable[[], None] | None = None
) -> None:
    """Invoke an already committed dispatch without retrying uncertain delivery."""
    try:
        invocation.invoke_agent(
            {
                "operation": "work_run",
                "run_id": lease.work_id,
                "lease_token": lease.token,
            }
        )
    except AgentDeliveryError as error:
        with db.transaction():
            coordination = CoordinatedWork(db)
            if coordination.leases.release(lease):
                coordination.stop(lease, str(error))
                if on_failure is not None:
                    on_failure()
        code = 409 if isinstance(error, AgentRefusal) else 503
        raise HTTPException(code, f"Agent did not take the work: {error}") from error
    except AgentDeliveryUncertain as error:
        raise HTTPException(
            503, f"Delivery uncertain; reload to check: {error}"
        ) from error


def _require_action_handler(current: object) -> None:
    """Require authentication for handler actions when enabled."""
    if current is None:
        return


@router.get("/current", operation_id="get_current_dispatch")
def current_dispatch(harness: HarnessDep, _: SharedAccessDep) -> HarnessRun:
    """Return the newest persisted dispatch run."""
    run = harness.get_current()
    if run is None:
        raise HTTPException(404, "No dispatch has started")
    return run

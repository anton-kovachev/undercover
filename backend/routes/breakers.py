"""Circuit breaker reads and updates used by the dispatcher."""

from typing import Literal

from fastapi import APIRouter

from backend.dependencies import AgentKeyDep, BreakerDep, SharedAccessDep
from backend.models import BreakerAdmission, BreakerFailureRequest, BreakerState

router = APIRouter(prefix="/api")


@router.get("/breakers", operation_id="list_breakers")
def list_breakers(breakers: BreakerDep, _: SharedAccessDep) -> list[BreakerState]:
    """List the circuit breaker of each dependency."""
    return breakers.list()


@router.post("/breakers/{category}/admit", operation_id="admit_breaker")
def admit_breaker(
    category: Literal["backend", "model"], breakers: BreakerDep, _: AgentKeyDep
) -> BreakerAdmission:
    """Ask whether new work may start; an open breaker allows one probe later."""
    return breakers.admit(category)


@router.post("/breakers/{category}/failure", operation_id="record_breaker_failure")
def record_breaker_failure(
    category: Literal["backend", "model"],
    request: BreakerFailureRequest,
    breakers: BreakerDep,
    _: AgentKeyDep,
) -> BreakerState:
    """Record a retryable failure of a dependency."""
    return breakers.record_failure(category, request.reason)


@router.post("/breakers/{category}/success", operation_id="record_breaker_success")
def record_breaker_success(
    category: Literal["backend", "model"], breakers: BreakerDep, _: AgentKeyDep
) -> BreakerState:
    """Record a success, closing the breaker."""
    return breakers.record_success(category)

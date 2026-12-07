"""Model usage and claim timing operations."""

from fastapi import APIRouter

from backend.dependencies import AgentKeyDep, UsageDep
from backend.models import TimingRequest, UsageRequest

router = APIRouter(prefix="/api/usage")


@router.post("/model", operation_id="record_model_usage")
def record_model_usage(
    request: UsageRequest, usage: UsageDep, _: AgentKeyDep
) -> dict[str, str]:
    """Record one model reply's usage."""
    usage.record_model_usage(**request.model_dump())
    return {"status": "recorded"}


@router.post("/timing", operation_id="record_claim_timing")
def record_claim_timing(
    request: TimingRequest, usage: UsageDep, _: AgentKeyDep
) -> dict[str, str]:
    """Record one active claim-processing segment."""
    usage.record_timing(**request.model_dump())
    return {"status": "recorded"}

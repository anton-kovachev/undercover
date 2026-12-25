"""Claim capability for an in-process demo runner."""

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ClaimContext:
    claim_id: str
    token: str = field(repr=False)


current_claim: ContextVar[ClaimContext | None] = ContextVar(
    "undercover_claim_context", default=None
)

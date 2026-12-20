"""The rules of how a claim moves from waiting to decided and gets paid."""

from backend.claims import ClaimRepository, EventRepository, now
from backend.database import Database
from backend.documents import CLAIMS_MANUAL, DocumentRepository
from backend.memory import MemoryTaskRepository, memory_enabled
from backend.models import (
    Claim,
    ClaimErrorRequest,
    ClaimSource,
    ClaimSourceRequest,
    ClaimStatus,
    DecisionRequest,
    DecisionType,
    Event,
    EventRequest,
    HoldRequest,
    Payment,
    PaymentRequest,
    RecoveryRequest,
    SignOffRejectionRequest,
    SignOffRequest,
)
from backend.reference import CompanyRepository, HandlerRepository

NOT_FOUND = 404
FORBIDDEN = 403
CONFLICT = 409
UNPROCESSABLE = 422


class WorkflowError(Exception):
    """A request the rules do not allow."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _cents(amount: float) -> float:
    return round(amount, 2)


SECURITY_CHECK = "the security check"


class ClaimWorkflow:
    """Applies the rules for starting, deciding, signing off and paying claims."""

    def __init__(
        self,
        db: Database,
        claims: ClaimRepository,
        events: EventRepository,
        handlers: HandlerRepository,
        company: CompanyRepository,
    ) -> None:
        self._db = db
        self._claims = claims
        self._events = events
        self._sources = claims.sources
        self._handlers = handlers
        self._company = company
        self._durable = db.durable

    def start(self, claim_id: str) -> Claim:
        """Move a waiting claim to in progress; a claim already in progress stays."""
        claim = self._load(claim_id)
        if claim.status is ClaimStatus.IN_PROGRESS:
            return claim
        return self.start_run(claim_id)

    def start_run(self, claim_id: str, thread_id: str | None = None) -> Claim:
        """Start a fresh attempt and persist its durable thread."""
        with self._db.transaction():
            claim = self._load(claim_id)
            self._require_status(claim, ClaimStatus.WAITING, "start")
            self._claims.clear_error(claim_id)
            self._claims.start_attempt(
                claim_id, thread_id or claim.thread_id or claim_id
            )
        return self._load(claim_id)

    def record_decision(self, claim_id: str, request: DecisionRequest) -> Claim:
        """Store the decision record and set the status it leads to."""
        self._check_record(request)
        with self._db.transaction():
            claim = self._load(claim_id)
            if claim.decision is not None:
                if (
                    claim.decision is request.decision
                    and claim.payout == request.payout
                    and claim.reason == request.reason
                    and claim.policy_section == request.policy_section
                ):
                    return claim
                raise WorkflowError(
                    CONFLICT, "The claim already has a different decision"
                )
            self._require_status(claim, ClaimStatus.IN_PROGRESS, "decide")
            self._validate_payout(claim, request)
            calculation = self._matching_calculation(claim, request)
            self._claims.save_decision(
                claim_id,
                request,
                self._status_for(request),
                calculation,
                DocumentRepository(self._db).version(CLAIMS_MANUAL) or "unknown",
            )
            self._queue_memory(claim, request)
        return self._load(claim_id)

    def _queue_memory(self, claim: Claim, request: DecisionRequest) -> None:
        """Queue a customer memory for a real, agent-made decision."""
        if (
            memory_enabled()
            and request.decision is not DecisionType.REFER
            and request.decided_by != SECURITY_CHECK
            and not self._is_evaluation_copy(claim.claim_id)
        ):
            MemoryTaskRepository(self._db).queue(
                {
                    "claim_id": claim.claim_id,
                    "customer_id": claim.customer_id,
                    "claim_type": claim.claim_type,
                    "decision": request.decision.value,
                    "payout": request.payout,
                    "reason": request.reason,
                    "policy_section": request.policy_section,
                }
            )

    def hold_payment(self, claim_id: str, request: HoldRequest) -> Claim:
        """Hold an approved, unpaid claim for a handler after the Gateway refused."""
        if self._is_evaluation_copy(claim_id):
            raise WorkflowError(CONFLICT, "Evaluation claims cannot be paid")
        with self._db.transaction():
            claim = self._load(claim_id)
            if claim.status is ClaimStatus.WAITING_FOR_SIGN_OFF:
                return claim
            if (
                claim.decision is not DecisionType.APPROVE
                or claim.paid_amount is not None
                or claim.status not in (ClaimStatus.IN_PROGRESS, ClaimStatus.DECIDED)
            ):
                raise WorkflowError(
                    CONFLICT, "Only an approved, unpaid claim can be held"
                )
            self._claims.save_hold(claim_id, "gateway", request.reason)
        self._events.add(
            claim_id, "gateway_hold", f"Held for sign-off: {request.reason}"
        )
        return self._load(claim_id)

    def record_event(self, claim_id: str, request: EventRequest) -> Event:
        """Log a step on a claim."""
        self._load(claim_id)
        return self._events.add(claim_id, request.kind, request.message)

    def record_source(self, claim_id: str, request: ClaimSourceRequest) -> ClaimSource:
        """Log a wording or manual section a claim's agent read."""
        self._load(claim_id)
        return self._sources.add(claim_id, request)

    def mark_error(self, claim_id: str, request: ClaimErrorRequest) -> Claim:
        """Store an inference-provider failure for an in-progress claim."""
        with self._db.transaction():
            claim = self._load(claim_id)
            self._require_status(claim, ClaimStatus.IN_PROGRESS, "mark as error")
            self._claims.save_error(claim_id, request.reason)
        self._events.add(claim_id, "error", request.reason)
        return self._load(claim_id)

    def record_recovery(self, claim_id: str, request: RecoveryRequest) -> Claim:
        """Record the latest durable graph checkpoint state."""
        with self._db.transaction():
            self._load(claim_id)
            self._claims.save_recovery(claim_id, request.status, request.checkpoint_at)
        return self._load(claim_id)

    def retry(self, claim_id: str) -> Claim:
        """Return a failed claim to waiting so a fresh worker can start it."""
        with self._db.transaction():
            claim = self._load(claim_id)
            self._require_status(claim, ClaimStatus.ERROR, "retry")
            self._claims.set_status(claim_id, ClaimStatus.WAITING)
        self._events.add(claim_id, "retry", "Retry requested by a handler")
        return self._load(claim_id)

    def retry_failed(self) -> list[str]:
        """Return all failed claims to waiting for one bounded dispatch."""
        with self._db.transaction():
            claim_ids = self._claims.reset_failed()
        for claim_id in claim_ids:
            self._events.add(
                claim_id,
                "retry",
                "Bulk retry requested by a handler",
            )
        return claim_ids

    def restore_failed(self, claim_ids: list[str]) -> None:
        """Restore failed status after a bulk retry dispatch failure."""
        with self._db.transaction():
            self._claims.restore_failed(claim_ids)

    def reset_claim(self, claim_id: str) -> Claim:
        """Return one active, decided or errored live claim to waiting."""
        self.reset_claims([claim_id])
        claim = self._claims.get(claim_id)
        if claim is None:
            raise WorkflowError(NOT_FOUND, f"Claim {claim_id} not found")
        return claim

    def reset_claims(self, claim_ids: list[str]) -> list[str]:
        """Return selected or all resettable live claims to waiting."""
        with self._db.transaction():
            selected = claim_ids or self._claims.resettable_ids()
            for claim_id in selected:
                claim = self._load(claim_id)
                if claim.evaluation_copy:
                    raise WorkflowError(CONFLICT, "Evaluation claims cannot be reset")
                if claim.status not in {
                    ClaimStatus.IN_PROGRESS,
                    ClaimStatus.WAITING_FOR_SIGN_OFF,
                    ClaimStatus.DECIDED,
                    ClaimStatus.ERROR,
                }:
                    raise WorkflowError(
                        CONFLICT,
                        f"Claim {claim_id} is {claim.status}, "
                        "not active, decided or errored",
                    )
            self._claims.reset(selected)
        return selected

    def sign_off(self, claim_id: str, request: SignOffRequest) -> Claim:
        """Record a handler's sign-off of a payout over the limit."""
        if self._is_evaluation_copy(claim_id):
            raise WorkflowError(CONFLICT, "Evaluation claims cannot be signed off")
        with self._db.transaction():
            claim = self._load(claim_id)
            self._require_status(claim, ClaimStatus.WAITING_FOR_SIGN_OFF, "sign off")
            handler = self._handlers.get(request.handler_id)
            if handler is None:
                raise WorkflowError(
                    NOT_FOUND, f"Handler {request.handler_id} not found"
                )
            if not handler.can_approve_over_limit:
                raise WorkflowError(
                    FORBIDDEN, f"{handler.name} cannot sign off payouts over the limit"
                )
            self._claims.save_sign_off(claim_id, handler.handler_id)
            if claim.payout is None:
                raise WorkflowError(CONFLICT, "The claim has no approved payout")
            self._claims.save_payment(claim_id, claim.payout, now())
            self._claims.set_status(claim_id, ClaimStatus.DECIDED)
            self._events.add(claim_id, "sign_off", f"Signed off by {handler.name}")
            self._events.add(claim_id, "payment", f"Paid ${claim.payout:,.2f}")
        return self._load(claim_id)

    def reject_sign_off(self, claim_id: str, request: SignOffRejectionRequest) -> Claim:
        """Record a rejected payout so the agent can review it again."""
        if self._is_evaluation_copy(claim_id):
            raise WorkflowError(CONFLICT, "Evaluation claims cannot be signed off")
        with self._db.transaction():
            claim = self._load(claim_id)
            self._require_status(
                claim, ClaimStatus.WAITING_FOR_SIGN_OFF, "reject sign-off"
            )
            handler = self._handlers.get(request.handler_id)
            if handler is None:
                raise WorkflowError(
                    NOT_FOUND, f"Handler {request.handler_id} not found"
                )
            if not handler.can_approve_over_limit:
                raise WorkflowError(
                    FORBIDDEN, f"{handler.name} cannot reject payouts over the limit"
                )
            self._claims.save_sign_off_rejection(
                claim_id,
                handler.handler_id,
                request.note,
                ClaimStatus.IN_PROGRESS
                if self._durable
                else ClaimStatus.WAITING_FOR_SIGN_OFF,
            )
        self._events.add(
            claim_id,
            "sign_off_rejected",
            f"Rejected by {handler.name}: {request.note}",
        )
        return self._load(claim_id)

    def pay(self, claim_id: str, request: PaymentRequest) -> Payment:
        """Record a payment, unless the rules block it."""
        if self._is_evaluation_copy(claim_id):
            raise WorkflowError(CONFLICT, "Evaluation claims cannot be paid")
        try:
            payment = self._pay(claim_id, request)
        except WorkflowError as error:
            if error.status_code == CONFLICT:
                self._events.add(claim_id, "payment_blocked", error.message)
            raise
        self._events.add(claim_id, "payment", f"Paid ${payment.amount:,.2f}")
        return payment

    def _pay(self, claim_id: str, request: PaymentRequest) -> Payment:
        limit = self._company.get().payout_approval_limit
        if _cents(request.amount) > limit:
            raise WorkflowError(
                FORBIDDEN,
                f"A payout over ${limit:,.2f} needs a handler's sign-off first",
            )
        with self._db.transaction():
            claim = self._load(claim_id)
            if claim.paid_amount is not None:
                if _cents(request.amount) == claim.paid_amount:
                    return Payment(
                        claim_id=claim_id,
                        amount=claim.paid_amount,
                        paid_at=claim.paid_at or now(),
                    )
                raise WorkflowError(CONFLICT, "The claim is already paid")
            self._require_payable(claim, request.amount, limit)
            paid_at = now()
            payment = self._claims.save_payment(claim_id, request.amount, paid_at)
            if _cents(payment.amount) != _cents(request.amount):
                raise WorkflowError(CONFLICT, "The claim is already paid")
        return payment

    def _require_payable(self, claim: Claim, amount: float, limit: float) -> None:
        if claim.decision is not DecisionType.APPROVE:
            raise WorkflowError(CONFLICT, "Only approved claims can be paid")
        if claim.status not in (ClaimStatus.DECIDED, ClaimStatus.IN_PROGRESS):
            raise WorkflowError(CONFLICT, f"The claim is {claim.status}, not decided")
        if _cents(amount) != claim.payout:
            raise WorkflowError(
                UNPROCESSABLE,
                f"The amount must equal the approved payout of ${claim.payout:,.2f}",
            )

    def _is_evaluation_copy(self, claim_id: str) -> bool:
        """Return whether a claim belongs to an isolated evaluation."""
        return (
            self._db.fetch_one(
                "SELECT 1 FROM evaluation_claims WHERE copy_claim_id = ?",
                (claim_id,),
            )
            is not None
        )

    def _status_for(self, request: DecisionRequest) -> ClaimStatus:
        limit = self._company.get().payout_approval_limit
        if request.decision is DecisionType.APPROVE and request.payout > limit:
            return ClaimStatus.WAITING_FOR_SIGN_OFF
        return ClaimStatus.DECIDED

    def _check_record(self, request: DecisionRequest) -> None:
        """Refuse an incomplete decision record, naming claims manual section 14."""
        for value, name in (
            (request.reason, "a reason"),
            (request.policy_section, "the policy section relied on"),
            (request.decided_by, "who made the decision"),
        ):
            if not value.strip():
                raise WorkflowError(
                    UNPROCESSABLE,
                    f"Claims manual section 14: a decision record needs {name}",
                )
        if request.decision is DecisionType.APPROVE:
            if request.payout <= 0:
                raise WorkflowError(
                    UNPROCESSABLE,
                    "Claims manual section 14: an approval needs a payout above zero",
                )
        elif request.payout != 0:
            raise WorkflowError(
                UNPROCESSABLE,
                "Claims manual section 14: a decline or a referral has a payout of "
                "zero",
            )

    def _matching_calculation(
        self, claim: Claim, request: DecisionRequest
    ) -> list[dict[str, object]] | None:
        """Return the calculation an approval must carry, or none otherwise."""
        if request.decision is not DecisionType.APPROVE:
            return None
        saved = self._claims.get_calculation(claim.claim_id, claim.attempt_count)
        if saved is None:
            raise WorkflowError(
                UNPROCESSABLE,
                "Claims manual section 14: an approval carries the payout "
                "calculation, so calculate the payout first",
            )
        calculation, payout = saved
        if _cents(payout) != _cents(request.payout):
            raise WorkflowError(
                UNPROCESSABLE,
                f"Claims manual section 14: the payout must equal the calculated "
                f"${payout:,.2f}",
            )
        return calculation

    def _validate_payout(self, claim: Claim, request: DecisionRequest) -> None:
        if (
            request.decision is DecisionType.APPROVE
            and request.payout > claim.amount_claimed
        ):
            raise WorkflowError(
                UNPROCESSABLE,
                f"The payout cannot exceed the ${claim.amount_claimed:,.2f} claimed",
            )

    def _load(self, claim_id: str) -> Claim:
        claim = self._claims.get(claim_id)
        if claim is None:
            raise WorkflowError(NOT_FOUND, f"Claim {claim_id} not found")
        return claim

    def _require_status(self, claim: Claim, expected: ClaimStatus, action: str) -> None:
        if claim.status is not expected:
            raise WorkflowError(
                CONFLICT, f"Cannot {action} a claim that is {claim.status}"
            )

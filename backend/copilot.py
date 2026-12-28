"""Persistence for handler-owned Copilot conversations and turns."""

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import psycopg
from pydantic import BaseModel, Field

from backend.database import Database
from backend.models import (
    ClaimHistoryEntry,
    ClaimSummary,
    EvaluationMetric,
    PolicyDetail,
)

TurnStatus = Literal["working", "waiting_for_confirmation", "done", "failed", "stopped"]
StepStatus = Literal["working", "done", "refused", "failed"]
ConfirmationStatus = Literal["pending", "confirmed", "cancelled"]


class CopilotConflict(Exception):
    """A Copilot operation conflicts with the conversation's current state."""


class CopilotNotFound(Exception):
    """A Copilot resource is absent or not owned by the requesting handler."""


class CopilotConversation(BaseModel):
    """A conversation summary owned by one handler."""

    conversation_id: str
    title: str
    created_at: str
    updated_at: str


class CopilotTurn(BaseModel):
    """One user message and the Copilot's durable response state."""

    turn_id: str
    conversation_id: str
    user_message: str
    assistant_answer: str
    status: TurnStatus
    started_at: str
    completed_at: str | None
    model_calls: int
    cost: float
    duration_seconds: float
    error: str | None


class CopilotStep(BaseModel):
    """One sanitized, visible operation within a Copilot turn."""

    step_id: str
    turn_id: str
    sequence_number: int
    category: str
    name: str
    input: dict[str, object]
    output: dict[str, object]
    status: StepStatus
    started_at: str
    completed_at: str
    duration_seconds: float
    error: str | None


class CopilotConfirmation(BaseModel):
    """A persisted request for a handler to confirm a sign-off."""

    confirmation_id: str
    conversation_id: str
    turn_id: str
    claim_id: str
    customer_name: str
    amount: float
    reason: str
    status: ConfirmationStatus
    answer: str | None
    created_at: str
    resolved_at: str | None


class CopilotConversationDetail(CopilotConversation):
    """A conversation and its turns."""

    turns: list[CopilotTurn]
    confirmations: list[CopilotConfirmation] = Field(default_factory=list)


class CopilotConfirmationDraft(BaseModel):
    """Verified claim data to display before a handler signs off."""

    conversation_id: str
    turn_id: str
    claim_id: str
    customer_name: str
    amount: float = Field(gt=0, allow_inf_nan=False)
    reason: str


class CopilotTurnCompletion(BaseModel):
    """The result and usage data written when a turn finishes."""

    status: Literal["done", "failed", "stopped"]
    answer: str
    model_calls: int = Field(ge=0, le=25)
    cost: float = Field(ge=0, allow_inf_nan=False)
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    error: str | None


class CopilotCustomer(BaseModel):
    """A customer and the safe policy and claim records shown to the Copilot."""

    customer_id: str
    name: str
    policies: list[PolicyDetail]
    previous_claims: list[ClaimHistoryEntry]
    queue_claims: list[ClaimSummary]


class CopilotDispatchSummary(BaseModel):
    """The latest dispatch metadata without its individual claim list."""

    run_id: str
    status: str
    claim_cap: int
    summary: str | None
    created_at: str
    updated_at: str
    configuration_version: int
    concurrency: int


class CopilotEvaluationSummary(BaseModel):
    """An evaluation's measures without any labeled claim comparisons."""

    evaluation_id: str
    set_label: str
    status: str
    created_at: str
    started_at: str | None
    completed_at: str | None
    metrics: EvaluationMetric


class CopilotSettings(BaseModel):
    """The settings the Copilot needs to describe or start work."""

    default_concurrency: int = Field(ge=1, le=25)
    minimum_accuracy: float = Field(ge=0, le=1)
    approval_limit: float = Field(ge=0)


class CopilotComplianceCounts(BaseModel):
    """Code-computed paid-over-limit and signed-off payment totals."""

    paid_over_limit: int
    signed_off_over_limit: int


class CopilotSignOffEligibility(BaseModel):
    """Whether the authenticated handler can sign off a held payout."""

    can_sign_off: bool
    reason: str | None


class CopilotHandlerIdentity(BaseModel):
    """The handler identity and action permission verified from the bearer token."""

    handler_id: str
    name: str
    can_approve_over_limit: bool


class CopilotHandlerWorkItem(BaseModel):
    """One dispatch result that needs handler attention."""

    claim_id: str
    category: Literal["held_payout", "referral", "sent_back_unworked"]
    status: str
    summary: str
    reason: str | None
    payout: float | None


class CopilotSuccessCriteria(BaseModel):
    """Backend-computed figures for the three operational success criteria."""

    evaluation_id: str
    evaluation_status: str
    straight_through_rate: float | None
    straight_through_meets: bool | None
    accuracy: float | None
    accuracy_objective: float
    accuracy_meets: bool | None
    paid_over_limit: int
    signed_off_over_limit: int
    compliance_meets: bool
    no_over_limit_payments: bool


class CopilotRepository:
    """Read and write Copilot records with handler ownership checks."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def create_conversation(self, handler_id: str, message: str) -> CopilotTurn:
        """Create a conversation and its first active turn."""
        normalized = message.strip()
        if not normalized:
            raise ValueError("The first message cannot be blank")
        now = _now()
        conversation_id = str(uuid4())
        turn_id = str(uuid4())
        with self._database.transaction():
            self._database.execute(
                "INSERT INTO copilot_conversations "
                "(conversation_id, handler_id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (conversation_id, handler_id, normalized, now, now),
            )
            self._database.execute(
                "INSERT INTO copilot_turns "
                "(turn_id, conversation_id, user_message, status, started_at, "
                "working_since) VALUES (?, ?, ?, 'working', ?, ?)",
                (turn_id, conversation_id, normalized, now, now),
            )
        return self._get_turn(handler_id, conversation_id, turn_id)

    def list_conversations(self, handler_id: str) -> list[CopilotConversation]:
        """List the handler's conversations, newest first."""
        self.recover_stale_turns()
        rows = self._database.fetch_all(
            "SELECT conversation_id, title, created_at, updated_at "
            "FROM copilot_conversations WHERE handler_id = ? "
            "ORDER BY updated_at DESC, conversation_id",
            (handler_id,),
        )
        return [CopilotConversation.model_validate(dict(row)) for row in rows]

    def get_conversation(
        self, handler_id: str, conversation_id: str
    ) -> CopilotConversationDetail:
        """Return one owned conversation and its turns."""
        self.recover_stale_turns()
        row = self._database.fetch_one(
            "SELECT conversation_id, title, created_at, updated_at "
            "FROM copilot_conversations "
            "WHERE conversation_id = ? AND handler_id = ?",
            (conversation_id, handler_id),
        )
        if row is None:
            raise CopilotNotFound("Conversation not found")
        turns = self._database.fetch_all(
            "SELECT turn_id, conversation_id, user_message, assistant_answer, "
            "status, started_at, completed_at, model_calls, cost, "
            "duration_seconds, error FROM copilot_turns "
            "WHERE conversation_id = ? ORDER BY started_at, turn_id",
            (conversation_id,),
        )
        return CopilotConversationDetail(
            **dict(row),
            turns=[CopilotTurn.model_validate(dict(turn)) for turn in turns],
            confirmations=self._pending_confirmations(handler_id, conversation_id),
        )

    def start_turn(
        self, handler_id: str, conversation_id: str, message: str
    ) -> CopilotTurn:
        """Start a new turn when the handler owns the conversation."""
        normalized = message.strip()
        if not normalized:
            raise ValueError("The message cannot be blank")
        if not self._owned_conversation(handler_id, conversation_id):
            raise CopilotNotFound("Conversation not found")
        self.recover_stale_turns()
        now = _now()
        turn_id = str(uuid4())
        try:
            with self._database.transaction():
                self._database.execute(
                    "INSERT INTO copilot_turns "
                    "(turn_id, conversation_id, user_message, status, started_at, "
                    "working_since) VALUES (?, ?, ?, 'working', ?, ?)",
                    (turn_id, conversation_id, normalized, now, now),
                )
                self._database.execute(
                    "UPDATE copilot_conversations SET updated_at = ? "
                    "WHERE conversation_id = ? AND handler_id = ?",
                    (now, conversation_id, handler_id),
                )
        except (sqlite3.IntegrityError, psycopg.IntegrityError) as error:
            raise CopilotConflict(
                "This conversation already has an active turn"
            ) from error
        return self._get_turn(handler_id, conversation_id, turn_id)

    def list_steps(
        self, handler_id: str, conversation_id: str, turn_id: str
    ) -> list[CopilotStep]:
        """List the persisted steps for one owned turn."""
        if self._get_turn_or_none(handler_id, conversation_id, turn_id) is None:
            raise CopilotNotFound("Turn not found")
        rows = self._database.fetch_all(
            "SELECT step_id, turn_id, sequence_number, category, name, input_json, "
            "output_json, status, started_at, completed_at, duration_seconds, error "
            "FROM copilot_steps WHERE turn_id = ? ORDER BY sequence_number",
            (turn_id,),
        )
        return [_step_from_row(dict(row)) for row in rows]

    def save_step(
        self,
        handler_id: str,
        conversation_id: str,
        step: CopilotStep,
    ) -> CopilotStep:
        """Insert or update one visible step on an active owned turn."""
        if _contains_sensitive_key(step.input) or _contains_sensitive_key(step.output):
            raise ValueError("Step data must not contain credentials or secrets")

        values: tuple[object, ...] = (
            step.category,
            step.name,
            json.dumps(step.input, separators=(",", ":"), sort_keys=True),
            json.dumps(step.output, separators=(",", ":"), sort_keys=True),
            step.status,
            step.started_at,
            step.completed_at,
            step.duration_seconds,
            step.error,
        )
        with self._database.transaction():
            self._database.execute(
                "UPDATE copilot_turns SET status = 'working' WHERE turn_id = ? "
                "AND conversation_id = ? AND status = 'working' "
                "AND EXISTS (SELECT 1 FROM copilot_conversations "
                "WHERE conversation_id = ? AND handler_id = ?)",
                (step.turn_id, conversation_id, conversation_id, handler_id),
            )
            active_turn = self._get_turn_or_none(
                handler_id, conversation_id, step.turn_id
            )
            if active_turn is None:
                raise CopilotNotFound("Turn not found")
            if active_turn.status != "working":
                raise CopilotConflict("Steps can only be recorded on a working turn")
            existing = self._database.fetch_one(
                "SELECT step_id FROM copilot_steps WHERE step_id = ? AND turn_id = ?",
                (step.step_id, step.turn_id),
            )
            if existing is None:
                try:
                    self._database.execute(
                        "INSERT INTO copilot_steps "
                        "(step_id, turn_id, sequence_number, category, name, "
                        "input_json, output_json, status, started_at, completed_at, "
                        "duration_seconds, error) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (step.step_id, step.turn_id, step.sequence_number, *values),
                    )
                except (sqlite3.IntegrityError, psycopg.IntegrityError) as error:
                    raise CopilotConflict(
                        "Step ID or sequence number already exists"
                    ) from error
            else:
                self._database.execute(
                    "UPDATE copilot_steps SET category = ?, name = ?, input_json = ?, "
                    "output_json = ?, status = ?, started_at = ?, completed_at = ?, "
                    "duration_seconds = ?, error = ? WHERE step_id = ? AND turn_id = ?",
                    (*values, step.step_id, step.turn_id),
                )
        return step

    def create_confirmation(
        self,
        handler_id: str,
        draft: CopilotConfirmationDraft,
    ) -> CopilotConfirmation:
        """Persist a sign-off confirmation and pause its active turn."""
        conversation_id = draft.conversation_id
        turn_id = draft.turn_id
        if not self._owned_conversation(handler_id, conversation_id):
            raise CopilotNotFound("Conversation not found")
        turn = self._get_turn_or_none(handler_id, conversation_id, turn_id)
        if turn is None:
            raise CopilotNotFound("Turn not found")
        if turn.status != "working":
            raise CopilotConflict("Only a working turn can request confirmation")
        existing = self._database.fetch_one(
            "SELECT confirmation_id, claim_id FROM copilot_confirmations "
            "WHERE turn_id = ?",
            (turn_id,),
        )
        if existing is not None:
            if str(existing["claim_id"]) != draft.claim_id:
                raise CopilotConflict("This turn already requested another claim")
            return self._get_confirmation(
                handler_id, conversation_id, str(existing["confirmation_id"])
            )
        confirmation_id = str(uuid4())
        now = _now()
        try:
            with self._database.transaction():
                self._database.execute(
                    "INSERT INTO copilot_confirmations "
                    "(confirmation_id, conversation_id, turn_id, handler_id, claim_id, "
                    "customer_name, amount, reason, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                    (
                        confirmation_id,
                        conversation_id,
                        turn_id,
                        handler_id,
                        draft.claim_id,
                        draft.customer_name,
                        draft.amount,
                        draft.reason,
                        now,
                    ),
                )
                self._database.execute(
                    "UPDATE copilot_turns SET status = 'waiting_for_confirmation', "
                    "working_since = NULL "
                    "WHERE turn_id = ? AND conversation_id = ? AND status = 'working'",
                    (turn_id, conversation_id),
                )
                paused_turn = self._get_turn_or_none(
                    handler_id, conversation_id, turn_id
                )
                if (
                    paused_turn is None
                    or paused_turn.status != "waiting_for_confirmation"
                ):
                    raise CopilotConflict(
                        "Only a working turn can request confirmation"
                    )
        except (sqlite3.IntegrityError, psycopg.IntegrityError) as error:
            raise CopilotConflict("This turn already has a confirmation") from error
        return self._get_confirmation(handler_id, conversation_id, confirmation_id)

    def confirmation_for_turn(
        self, handler_id: str, conversation_id: str, turn_id: str
    ) -> CopilotConfirmation | None:
        """Return the one persisted sign-off card for replay of its turn."""
        row = self._database.fetch_one(
            "SELECT confirmation_id FROM copilot_confirmations "
            "WHERE turn_id = ? AND conversation_id = ? AND handler_id = ?",
            (turn_id, conversation_id, handler_id),
        )
        if row is None:
            return None
        return self._get_confirmation(
            handler_id, conversation_id, str(row["confirmation_id"])
        )

    def answer_confirmation(
        self,
        handler_id: str,
        conversation_id: str,
        confirmation_id: str,
        accepted: bool,
        before_accept: Callable[[CopilotConfirmation], None] | None = None,
    ) -> CopilotConfirmation:
        """Resolve an owned confirmation once and resume its turn."""
        answer = "confirmed" if accepted else "cancelled"
        row = self._owned_confirmation(handler_id, conversation_id, confirmation_id)
        if row is None:
            raise CopilotNotFound("Confirmation not found")
        confirmation = CopilotConfirmation.model_validate(dict(row))
        if confirmation.status != "pending":
            if confirmation.status == answer:
                return confirmation
            raise CopilotConflict("This confirmation has already been answered")
        now = _now()
        with self._database.transaction():
            current_turn = self._get_turn_or_none(
                handler_id, conversation_id, confirmation.turn_id
            )
            if (
                current_turn is None
                or current_turn.status != "waiting_for_confirmation"
            ):
                raise CopilotConflict("The confirmation turn is no longer waiting")
            if accepted and before_accept is not None:
                before_accept(confirmation)
            self._database.execute(
                "UPDATE copilot_confirmations SET status = ?, answer = ?, "
                "resolved_at = ? "
                "WHERE confirmation_id = ? AND handler_id = ? AND status = 'pending'",
                (answer, answer, now, confirmation_id, handler_id),
            )
            resolved = self._owned_confirmation(
                handler_id, conversation_id, confirmation_id
            )
            if resolved is None:
                raise CopilotNotFound("Confirmation not found")
            current = CopilotConfirmation.model_validate(dict(resolved))
            if current.status != answer:
                raise CopilotConflict("Confirmation changed before it was answered")
            self._database.execute(
                "UPDATE copilot_turns SET status = 'working', working_since = ? "
                "WHERE turn_id = ? AND status = 'waiting_for_confirmation'",
                (now, confirmation.turn_id),
            )
            current_turn = self._get_turn_or_none(
                handler_id, conversation_id, confirmation.turn_id
            )
            if current_turn is None or current_turn.status != "working":
                raise CopilotConflict("The confirmation turn changed while answering")
            self._database.execute(
                "UPDATE copilot_conversations SET updated_at = ? "
                "WHERE conversation_id = ? AND handler_id = ?",
                (now, conversation_id, handler_id),
            )
        return current

    def recover_stale_turns(
        self, *, now: datetime | None = None, stale_after_minutes: int = 20
    ) -> int:
        """Stop only working turns whose current working interval exceeded its limit."""
        cutoff = (now or datetime.now(UTC)).timestamp() - stale_after_minutes * 60
        cutoff_text = datetime.fromtimestamp(cutoff, UTC).isoformat()
        updated = _now()
        return self._database.execute(
            "UPDATE copilot_turns SET status = 'stopped', completed_at = ?, "
            "assistant_answer = ?, error = ?, working_since = NULL "
            "WHERE status = 'working' AND COALESCE(working_since, started_at) < ?",
            (
                updated,
                "This turn stopped after being inactive for 20 minutes. "
                "A provider-side operation may still be running.",
                "The turn was marked stopped after 20 minutes without an update.",
                cutoff_text,
            ),
        )

    def finish_turn(
        self,
        handler_id: str,
        conversation_id: str,
        turn_id: str,
        completion: CopilotTurnCompletion,
    ) -> CopilotTurn:
        """Finish a working turn and persist its result and usage."""
        turn = self._get_turn_or_none(handler_id, conversation_id, turn_id)
        if turn is None:
            raise CopilotNotFound("Turn not found")
        if turn.status != "working":
            raise CopilotConflict("Only a working turn can be finished")
        now = _now()
        with self._database.transaction():
            self._database.execute(
                "UPDATE copilot_turns SET assistant_answer = ?, status = ?, "
                "completed_at = ?, working_since = NULL, model_calls = ?, cost = ?, "
                "duration_seconds = ?, error = ? "
                "WHERE turn_id = ? AND conversation_id = ? AND status = 'working'",
                (
                    completion.answer,
                    completion.status,
                    now,
                    completion.model_calls,
                    completion.cost,
                    completion.duration_seconds,
                    completion.error,
                    turn_id,
                    conversation_id,
                ),
            )
            finished = self._get_turn_or_none(handler_id, conversation_id, turn_id)
            if finished is None:
                raise CopilotNotFound("Turn not found")
            if finished.status != completion.status:
                raise CopilotConflict("Turn state changed before it could finish")
            self._database.execute(
                "UPDATE copilot_conversations SET updated_at = ? "
                "WHERE conversation_id = ? AND handler_id = ?",
                (now, conversation_id, handler_id),
            )
        return self._get_turn(handler_id, conversation_id, turn_id)

    def _get_turn(
        self, handler_id: str, conversation_id: str, turn_id: str
    ) -> CopilotTurn:
        turn = self._get_turn_or_none(handler_id, conversation_id, turn_id)
        if turn is None:
            raise CopilotNotFound("Turn not found")
        return turn

    def _get_turn_or_none(
        self, handler_id: str, conversation_id: str, turn_id: str
    ) -> CopilotTurn | None:
        row = self._database.fetch_one(
            "SELECT t.turn_id, t.conversation_id, t.user_message, t.assistant_answer, "
            "t.status, t.started_at, t.completed_at, t.model_calls, t.cost, "
            "t.duration_seconds, t.error FROM copilot_turns AS t "
            "JOIN copilot_conversations AS c ON c.conversation_id = t.conversation_id "
            "WHERE t.turn_id = ? AND t.conversation_id = ? AND c.handler_id = ?",
            (turn_id, conversation_id, handler_id),
        )
        return CopilotTurn.model_validate(dict(row)) if row is not None else None

    def _owned_conversation(self, handler_id: str, conversation_id: str) -> bool:
        return (
            self._database.fetch_one(
                "SELECT conversation_id FROM copilot_conversations "
                "WHERE conversation_id = ? AND handler_id = ?",
                (conversation_id, handler_id),
            )
            is not None
        )

    def _get_confirmation(
        self, handler_id: str, conversation_id: str, confirmation_id: str
    ) -> CopilotConfirmation:
        row = self._owned_confirmation(handler_id, conversation_id, confirmation_id)
        if row is None:
            raise CopilotNotFound("Confirmation not found")
        return CopilotConfirmation.model_validate(dict(row))

    def _owned_confirmation(
        self, handler_id: str, conversation_id: str, confirmation_id: str
    ) -> sqlite3.Row | None:
        return self._database.fetch_one(
            "SELECT confirmation_id, conversation_id, turn_id, claim_id, "
            "customer_name, "
            "amount, reason, status, answer, created_at, resolved_at "
            "FROM copilot_confirmations WHERE confirmation_id = ? "
            "AND conversation_id = ? AND handler_id = ?",
            (confirmation_id, conversation_id, handler_id),
        )

    def _pending_confirmations(
        self, handler_id: str, conversation_id: str
    ) -> list[CopilotConfirmation]:
        rows = self._database.fetch_all(
            "SELECT confirmation_id, conversation_id, turn_id, claim_id, "
            "customer_name, amount, reason, status, answer, created_at, resolved_at "
            "FROM copilot_confirmations WHERE conversation_id = ? AND handler_id = ? "
            "AND status = 'pending' ORDER BY created_at, confirmation_id",
            (conversation_id, handler_id),
        )
        return [CopilotConfirmation.model_validate(dict(row)) for row in rows]


def _step_from_row(row: dict[str, object]) -> CopilotStep:
    """Decode a persisted step's JSON payload."""
    row["input"] = json.loads(str(row.pop("input_json")))
    row["output"] = json.loads(str(row.pop("output_json")))
    return CopilotStep.model_validate(row)


def _contains_sensitive_key(value: object) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).casefold()
            if (
                any(
                    fragment in normalized
                    for fragment in ("authorization", "password", "secret", "api_key")
                )
                or normalized in {"token", "access_token", "refresh_token"}
                or normalized.endswith("_token")
                or _contains_sensitive_key(nested)
            ):
                return True
    elif isinstance(value, list):
        return any(_contains_sensitive_key(item) for item in value)
    return False


def _now() -> str:
    return datetime.now(UTC).isoformat()

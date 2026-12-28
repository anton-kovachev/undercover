"""Application persistence with PostgreSQL as the production backend."""

import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, cast

import psycopg
from psycopg.rows import dict_row

from backend.pg_pool import CONNECTION_SETTINGS, get_pool

Record = dict[str, Any]

CONTEXT_TABLES = """
CREATE TABLE IF NOT EXISTS claim_decision_reviews (
    review_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    decision TEXT NOT NULL,
    payout DOUBLE PRECISION,
    reason TEXT,
    policy_section TEXT,
    decided_by TEXT,
    decided_at TEXT,
    handler_id TEXT NOT NULL,
    handler_name TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_resume_leases (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    token TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_review_locks (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id)
);
CREATE TABLE IF NOT EXISTS documents (
    source TEXT PRIMARY KEY,
    file TEXT NOT NULL,
    version TEXT NOT NULL,
    system TEXT NOT NULL,
    owner TEXT NOT NULL,
    reviewed TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_calculations (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    attempt INTEGER NOT NULL,
    benefit TEXT NOT NULL,
    calculation TEXT NOT NULL,
    payout DOUBLE PRECISION NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_tasks (
    task_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    customer_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_reset_markers (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id)
);
CREATE TABLE IF NOT EXISTS memory_cleanup_tasks (
    cleanup_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    customer_id TEXT NOT NULL,
    summary_task_ids TEXT NOT NULL,
    item_revision INTEGER,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    lease_token TEXT,
    lease_until DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS memory_publish_leases (
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    publisher_id TEXT NOT NULL,
    lease_token TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (claim_id, publisher_id)
);
CREATE TABLE IF NOT EXISTS item_memory_tasks (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    customer_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    screened_fingerprint TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_memory_backfill (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    status TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    error TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_memory_backfill_lease (
    id INTEGER PRIMARY KEY,
    token TEXT NOT NULL,
    expires_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS copilot_conversations (
    conversation_id TEXT PRIMARY KEY,
    handler_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS copilot_conversations_handler_updated
    ON copilot_conversations (handler_id, updated_at);
CREATE TABLE IF NOT EXISTS copilot_turns (
    turn_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES copilot_conversations (conversation_id),
    user_message TEXT NOT NULL,
    assistant_answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (
        status IN ('working', 'waiting_for_confirmation', 'done', 'failed', 'stopped')
    ),
    started_at TEXT NOT NULL,
    working_since TEXT,
    completed_at TEXT,
    model_calls INTEGER NOT NULL DEFAULT 0,
    cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS copilot_turns_conversation_started
    ON copilot_turns (conversation_id, started_at);
CREATE UNIQUE INDEX IF NOT EXISTS copilot_turns_one_active
    ON copilot_turns (conversation_id)
    WHERE status IN ('working', 'waiting_for_confirmation');
CREATE TABLE IF NOT EXISTS copilot_steps (
    step_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES copilot_turns (turn_id),
    sequence_number INTEGER NOT NULL,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('working', 'done', 'refused', 'failed')),
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    error TEXT,
    UNIQUE (turn_id, sequence_number)
);
CREATE INDEX IF NOT EXISTS copilot_steps_turn_sequence
    ON copilot_steps (turn_id, sequence_number);
CREATE TABLE IF NOT EXISTS copilot_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES copilot_conversations (conversation_id),
    turn_id TEXT NOT NULL REFERENCES copilot_turns (turn_id),
    handler_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    amount DOUBLE PRECISION NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    answer TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE (turn_id)
);
CREATE INDEX IF NOT EXISTS copilot_confirmations_handler_status
    ON copilot_confirmations (handler_id, status);
"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    policy_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    submitted_on TEXT NOT NULL,
    incident_date TEXT NOT NULL,
    incident_location TEXT NOT NULL,
    summary TEXT NOT NULL,
    story TEXT NOT NULL,
    items TEXT NOT NULL,
    amount_claimed REAL NOT NULL,
    documents TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    decision TEXT,
    payout REAL,
    reason TEXT,
    policy_section TEXT,
    decided_at TEXT,
    signed_off_by TEXT,
    signed_off_at TEXT,
    paid_amount REAL,
    paid_at TEXT,
    error_reason TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT,
    sign_off_status TEXT,
    sign_off_note TEXT,
    sign_off_requested_at TEXT,
    dispatch_status TEXT,
    recovery_status TEXT,
    last_checkpoint_at TEXT
);
CREATE TABLE IF NOT EXISTS reference (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_sources (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    source TEXT NOT NULL,
    section_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL UNIQUE REFERENCES claims (claim_id),
    amount REAL NOT NULL,
    paid_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harness_runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    claim_cap INTEGER NOT NULL,
    summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harness_todos (
    todo_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES harness_runs (run_id),
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    status TEXT NOT NULL,
    outcome TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id, claim_id)
);
CREATE TABLE IF NOT EXISTS harness_activity (
    activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES harness_runs (run_id),
    claim_id TEXT REFERENCES claims (claim_id),
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS circuit_breakers (
    category TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    opened_at TEXT,
    probe_started_at TEXT,
    reason TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_harness (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    retry_disabled INTEGER NOT NULL DEFAULT 0,
    failure_reason TEXT
);
CREATE TABLE IF NOT EXISTS model_usage (
    usage_id TEXT PRIMARY KEY,
    run_id TEXT,
    evaluation_id TEXT,
    claim_id TEXT REFERENCES claims (claim_id),
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    UNIQUE (usage_id)
);
CREATE TABLE IF NOT EXISTS claim_timing (
    timing_id TEXT PRIMARY KEY,
    run_id TEXT,
    evaluation_id TEXT,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    duration_seconds REAL NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    UNIQUE (timing_id)
);
CREATE TABLE IF NOT EXISTS evaluation_sets (
    set_label TEXT NOT NULL,
    source_claim_id TEXT NOT NULL,
    source_claim TEXT,
    handler_decision TEXT NOT NULL,
    handler_payout REAL NOT NULL,
    handler_reason TEXT NOT NULL,
    handler_reference TEXT NOT NULL DEFAULT '',
    tiny INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (set_label, source_claim_id)
);
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY,
    set_label TEXT NOT NULL,
    concurrency INTEGER NOT NULL,
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    summary TEXT,
    decision_accuracy REAL,
    accuracy REAL,
    mistake_cost REAL,
    straight_through_rate REAL,
    model_cost_per_claim REAL,
    time_per_claim REAL,
    whole_run_time REAL
    ,average_grade REAL
    ,grade_coverage REAL NOT NULL DEFAULT 0
    ,judge_cost REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evaluation_claims (
    evaluation_id TEXT NOT NULL REFERENCES evaluations (evaluation_id),
    copy_claim_id TEXT NOT NULL UNIQUE REFERENCES claims (claim_id),
    source_claim_id TEXT NOT NULL,
    agent_decision TEXT,
    agent_payout REAL,
    agent_reason TEXT,
    agent_section TEXT,
    grade REAL,
    grade_letter TEXT,
    same_grounds DOUBLE PRECISION,
    same_section DOUBLE PRECISION,
    judge_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'planned',
    cost REAL NOT NULL DEFAULT 0,
    duration_seconds REAL NOT NULL DEFAULT 0,
    miss_classification TEXT,
    PRIMARY KEY (evaluation_id, source_claim_id)
);
CREATE TABLE IF NOT EXISTS agent_configurations (
    version INTEGER PRIMARY KEY,
    instructions TEXT NOT NULL,
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    proposed_by TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    is_current INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recipe_versions (
    version INTEGER PRIMARY KEY,
    recipe TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    proposed_by TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    is_current INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS model_catalog (
    model TEXT PRIMARY KEY,
    reasoning_efforts TEXT NOT NULL,
    input_price REAL NOT NULL,
    output_price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS platform_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL,
    updated_by TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    setting_key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    handler_id TEXT,
    changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS improvement_rounds (
    round_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    recipe_version INTEGER NOT NULL,
    recipe_snapshot TEXT,
    settings_snapshot TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    tried_version INTEGER,
    reason TEXT,
    before_scores TEXT NOT NULL DEFAULT '{}',
    after_scores TEXT NOT NULL DEFAULT '{}',
    verdict TEXT,
    verdict_reason TEXT,
    cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    thread_id TEXT,
    progress TEXT,
    started_by TEXT,
    error_reason TEXT
);
CREATE TABLE IF NOT EXISTS improvement_proposals (
    proposal_id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES improvement_rounds (round_id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    instructions TEXT,
    recipe TEXT,
    model TEXT,
    reasoning_effort TEXT,
    diff TEXT,
    proposer_reason TEXT NOT NULL,
    handler_id TEXT,
    handler_reason TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS events_claim_id_idx ON events (claim_id, event_id);
CREATE INDEX IF NOT EXISTS claims_recovery_idx ON claims (status, thread_id);
"""
    + CONTEXT_TABLES
)

POSTGRES_SCHEMA = (
    """
CREATE SCHEMA IF NOT EXISTS undercover;
SET search_path TO undercover;
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    policy_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    submitted_on TEXT NOT NULL,
    incident_date TEXT NOT NULL,
    incident_location TEXT NOT NULL,
    summary TEXT NOT NULL,
    story TEXT NOT NULL,
    items TEXT NOT NULL,
    amount_claimed DOUBLE PRECISION NOT NULL,
    documents TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    decision TEXT,
    payout DOUBLE PRECISION,
    reason TEXT,
    policy_section TEXT,
    decided_at TEXT,
    signed_off_by TEXT,
    signed_off_at TEXT,
    paid_amount DOUBLE PRECISION,
    paid_at TEXT,
    error_reason TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT,
    sign_off_status TEXT,
    sign_off_note TEXT,
    sign_off_requested_at TEXT,
    dispatch_status TEXT,
    recovery_status TEXT,
    last_checkpoint_at TEXT
);
CREATE TABLE IF NOT EXISTS reference (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
CREATE TABLE IF NOT EXISTS events (
    event_id SERIAL PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_sources (
    source_id SERIAL PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    source TEXT NOT NULL,
    section_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    payment_id SERIAL PRIMARY KEY,
    claim_id TEXT NOT NULL UNIQUE REFERENCES claims (claim_id),
    amount DOUBLE PRECISION NOT NULL,
    paid_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harness_runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    claim_cap INTEGER NOT NULL,
    summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harness_todos (
    todo_id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES harness_runs (run_id),
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    status TEXT NOT NULL,
    outcome TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id, claim_id)
);
CREATE TABLE IF NOT EXISTS harness_activity (
    activity_id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES harness_runs (run_id),
    claim_id TEXT REFERENCES claims (claim_id),
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS circuit_breakers (
    category TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    opened_at TEXT,
    probe_started_at TEXT,
    reason TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_harness (
    claim_id TEXT PRIMARY KEY REFERENCES claims (claim_id),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    retry_disabled INTEGER NOT NULL DEFAULT 0,
    failure_reason TEXT
);
CREATE TABLE IF NOT EXISTS model_usage (
    usage_id TEXT PRIMARY KEY,
    run_id TEXT,
    evaluation_id TEXT,
    claim_id TEXT REFERENCES claims (claim_id),
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    UNIQUE (usage_id)
);
CREATE TABLE IF NOT EXISTS claim_timing (
    timing_id TEXT PRIMARY KEY,
    run_id TEXT,
    evaluation_id TEXT,
    claim_id TEXT NOT NULL REFERENCES claims (claim_id),
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    duration_seconds DOUBLE PRECISION NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    UNIQUE (timing_id)
);
CREATE TABLE IF NOT EXISTS evaluation_sets (
    set_label TEXT NOT NULL,
    source_claim_id TEXT NOT NULL,
    source_claim TEXT,
    handler_decision TEXT NOT NULL,
    handler_payout DOUBLE PRECISION NOT NULL,
    handler_reason TEXT NOT NULL,
    handler_reference TEXT NOT NULL DEFAULT '',
    tiny BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (set_label, source_claim_id)
);
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY,
    set_label TEXT NOT NULL,
    concurrency INTEGER NOT NULL,
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    summary TEXT,
    decision_accuracy DOUBLE PRECISION,
    accuracy DOUBLE PRECISION,
    mistake_cost DOUBLE PRECISION,
    straight_through_rate DOUBLE PRECISION,
    model_cost_per_claim DOUBLE PRECISION,
    time_per_claim DOUBLE PRECISION,
    whole_run_time DOUBLE PRECISION
    ,average_grade DOUBLE PRECISION
    ,grade_coverage DOUBLE PRECISION NOT NULL DEFAULT 0
    ,judge_cost DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evaluation_claims (
    evaluation_id TEXT NOT NULL REFERENCES evaluations (evaluation_id),
    copy_claim_id TEXT NOT NULL UNIQUE REFERENCES claims (claim_id),
    source_claim_id TEXT NOT NULL,
    agent_decision TEXT,
    agent_payout DOUBLE PRECISION,
    agent_reason TEXT,
    agent_section TEXT,
    grade DOUBLE PRECISION,
    grade_letter TEXT,
    same_grounds DOUBLE PRECISION,
    same_section DOUBLE PRECISION,
    judge_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'planned',
    cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    miss_classification TEXT,
    PRIMARY KEY (evaluation_id, source_claim_id)
);
CREATE TABLE IF NOT EXISTS agent_configurations (
    version INTEGER PRIMARY KEY,
    instructions TEXT NOT NULL,
    model TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    proposed_by TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    is_current BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS recipe_versions (
    version INTEGER PRIMARY KEY,
    recipe TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    proposed_by TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    is_current BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS model_catalog (
    model TEXT PRIMARY KEY,
    reasoning_efforts TEXT NOT NULL,
    input_price DOUBLE PRECISION NOT NULL,
    output_price DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS platform_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value TEXT NOT NULL,
    updated_by TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings_audit (
    audit_id SERIAL PRIMARY KEY,
    setting_key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    handler_id TEXT,
    changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS improvement_rounds (
    round_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    recipe_version INTEGER NOT NULL,
    recipe_snapshot TEXT,
    settings_snapshot TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    tried_version INTEGER,
    reason TEXT,
    before_scores TEXT NOT NULL DEFAULT '{}',
    after_scores TEXT NOT NULL DEFAULT '{}',
    verdict TEXT,
    verdict_reason TEXT,
    cost DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    thread_id TEXT,
    progress TEXT,
    started_by TEXT,
    error_reason TEXT
);
CREATE TABLE IF NOT EXISTS improvement_proposals (
    proposal_id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES improvement_rounds (round_id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    change_summary TEXT NOT NULL,
    instructions TEXT,
    recipe TEXT,
    model TEXT,
    reasoning_effort TEXT,
    diff TEXT,
    proposer_reason TEXT NOT NULL,
    handler_id TEXT,
    handler_reason TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
ALTER TABLE claims ADD COLUMN IF NOT EXISTS error_reason TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS thread_id TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS sign_off_status TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS sign_off_note TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS sign_off_requested_at TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS dispatch_status TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS recovery_status TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS last_checkpoint_at TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS decided_by TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS manual_version TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS calculation TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS hold_source TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS hold_reason TEXT;
ALTER TABLE claim_sources ADD COLUMN IF NOT EXISTS tool TEXT NOT NULL DEFAULT '';
ALTER TABLE claim_sources ADD COLUMN IF NOT EXISTS file TEXT NOT NULL DEFAULT '';
ALTER TABLE claim_sources ADD COLUMN IF NOT EXISTS system TEXT NOT NULL DEFAULT '';
ALTER TABLE claim_sources ADD COLUMN IF NOT EXISTS owner TEXT NOT NULL DEFAULT '';
ALTER TABLE claim_sources ADD COLUMN IF NOT EXISTS reviewed TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_sets ADD COLUMN IF NOT EXISTS source_claim TEXT;
ALTER TABLE evaluation_sets ADD COLUMN IF NOT EXISTS
    handler_reference TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS average_grade DOUBLE PRECISION;
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS
    grade_coverage DOUBLE PRECISION NOT NULL DEFAULT 0;
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS
    judge_cost DOUBLE PRECISION NOT NULL DEFAULT 0;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS agent_section TEXT;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS grade DOUBLE PRECISION;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS grade_letter TEXT;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS same_grounds DOUBLE PRECISION;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS same_section DOUBLE PRECISION;
ALTER TABLE evaluation_claims ADD COLUMN IF NOT EXISTS
    judge_cost DOUBLE PRECISION NOT NULL DEFAULT 0;
ALTER TABLE harness_runs ADD COLUMN IF NOT EXISTS
    configuration_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE harness_runs ADD COLUMN IF NOT EXISTS
    concurrency INTEGER NOT NULL DEFAULT 1;
ALTER TABLE improvement_proposals ADD COLUMN IF NOT EXISTS
    review_applied INTEGER NOT NULL DEFAULT 0;
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS
    configuration_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS round_id TEXT;
ALTER TABLE evaluations ADD COLUMN IF NOT EXISTS
    tiny INTEGER NOT NULL DEFAULT 0;
ALTER TABLE improvement_rounds ADD COLUMN IF NOT EXISTS thread_id TEXT;
ALTER TABLE improvement_rounds ADD COLUMN IF NOT EXISTS progress TEXT;
ALTER TABLE improvement_rounds ADD COLUMN IF NOT EXISTS started_by TEXT;
ALTER TABLE improvement_rounds ADD COLUMN IF NOT EXISTS recipe_snapshot TEXT;
ALTER TABLE improvement_rounds ADD COLUMN IF NOT EXISTS error_reason TEXT;
CREATE INDEX IF NOT EXISTS events_claim_id_idx ON events (claim_id, event_id);
CREATE INDEX IF NOT EXISTS claims_recovery_idx ON claims (status, thread_id);
"""
    + CONTEXT_TABLES
    + "\nALTER TABLE item_memory_tasks "
    "ADD COLUMN IF NOT EXISTS screened_fingerprint TEXT NOT NULL DEFAULT '';"
    "\nALTER TABLE memory_cleanup_tasks "
    "ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;"
    "\nALTER TABLE memory_cleanup_tasks "
    "ADD COLUMN IF NOT EXISTS summary_task_ids TEXT;"
    "\nALTER TABLE memory_cleanup_tasks "
    "ADD COLUMN IF NOT EXISTS item_revision INTEGER;"
    "\nALTER TABLE memory_cleanup_tasks ADD COLUMN IF NOT EXISTS last_error TEXT;"
    "\nALTER TABLE memory_cleanup_tasks ADD COLUMN IF NOT EXISTS lease_token TEXT;"
    "\nALTER TABLE memory_cleanup_tasks ADD COLUMN IF NOT EXISTS "
    "lease_until DOUBLE PRECISION;"
    "\nALTER TABLE copilot_turns ADD COLUMN IF NOT EXISTS working_since TEXT;"
)


class Database:
    """A SQLite connection guarded by a lock, or a bounded PostgreSQL pool."""

    @property
    def is_postgres(self) -> bool:
        """Return whether this connection uses PostgreSQL."""
        return self._postgres

    def __init__(self, path: str, durable: bool = False) -> None:
        self.durable = durable
        self._path = path
        self._postgres = path.startswith(("postgres://", "postgresql://"))
        self._lambda = bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))
        if self._postgres:
            self._local = threading.local()
            if not self._lambda:
                self._pool = get_pool(path, options="-c search_path=undercover")
            with self._postgres_connection() as conn:
                conn.execute(POSTGRES_SCHEMA, prepare=False)
        else:
            self._connection = sqlite3.connect(
                path, check_same_thread=False, isolation_level=None
            )
            self._connection.row_factory = sqlite3.Row
            self._lock = threading.RLock()
            self._local = threading.local()
            self._connection.executescript(SCHEMA)
            self._ensure_claim_columns()
            self._ensure_copilot_columns()

    @contextmanager
    def _postgres_connection(self) -> Iterator[Any]:
        """Yield the current transaction's connection, or check one out of the pool."""
        current = getattr(self._local, "connection", None)
        if current is not None:
            yield current
            return
        if self._lambda:
            with psycopg.connect(
                self._path,
                autocommit=True,
                prepare_threshold=None,
                row_factory=cast(Any, dict_row),
                options="-c search_path=undercover",
                **CONNECTION_SETTINGS,
            ) as conn:
                yield conn
            return
        with self._pool.connection() as conn:
            yield conn

    def _ensure_claim_columns(self) -> None:
        """Add columns introduced after a local database was first created."""
        self._ensure_memory_cleanup_columns()
        columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(claims)")
        }
        additions = {
            "error_reason": "TEXT",
            "attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "thread_id": "TEXT",
            "sign_off_status": "TEXT",
            "sign_off_note": "TEXT",
            "sign_off_requested_at": "TEXT",
            "dispatch_status": "TEXT",
            "recovery_status": "TEXT",
            "last_checkpoint_at": "TEXT",
            "decided_by": "TEXT",
            "manual_version": "TEXT",
            "calculation": "TEXT",
            "hold_source": "TEXT",
            "hold_reason": "TEXT",
        }
        for name, definition in additions.items():
            if name not in columns:
                self._connection.execute(
                    f"ALTER TABLE claims ADD COLUMN {name} {definition}"  # noqa: S608
                )
        source_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(claim_sources)")
        }
        for name in ("tool", "file", "system", "owner", "reviewed"):
            if name not in source_columns:
                self._connection.execute(
                    f"ALTER TABLE claim_sources ADD COLUMN {name} "  # noqa: S608
                    "TEXT NOT NULL DEFAULT ''"
                )
        round_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(improvement_rounds)")
        }
        if "error_reason" not in round_columns:
            self._connection.execute(
                "ALTER TABLE improvement_rounds ADD COLUMN error_reason TEXT"
            )
        evaluation_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(evaluations)")
        }
        evaluation_additions = {
            "average_grade": "REAL",
            "grade_coverage": "REAL NOT NULL DEFAULT 0",
            "judge_cost": "REAL NOT NULL DEFAULT 0",
            "configuration_version": "INTEGER NOT NULL DEFAULT 1",
            "round_id": "TEXT",
            "tiny": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in evaluation_additions.items():
            if name not in evaluation_columns:
                self._connection.execute(
                    f"ALTER TABLE evaluations ADD COLUMN {name} {definition}"  # noqa: S608
                )
        run_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(harness_runs)")
        }
        if "configuration_version" not in run_columns:
            self._connection.execute(
                "ALTER TABLE harness_runs "
                "ADD COLUMN configuration_version INTEGER NOT NULL DEFAULT 1"
            )
        self._ensure_coordination_columns(run_columns)

    def _ensure_memory_cleanup_columns(self) -> None:
        """Add memory task and cleanup lease columns to older databases."""
        item_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(item_memory_tasks)")
        }
        if "screened_fingerprint" not in item_columns:
            self._connection.execute(
                "ALTER TABLE item_memory_tasks ADD COLUMN "
                "screened_fingerprint TEXT NOT NULL DEFAULT ''"
            )
        cleanup_columns = {
            str(row["name"])
            for row in self._connection.execute(
                "PRAGMA table_info(memory_cleanup_tasks)"
            )
        }
        cleanup_additions = {
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "summary_task_ids": "TEXT",
            "item_revision": "INTEGER",
            "last_error": "TEXT",
            "lease_token": "TEXT",
            "lease_until": "REAL",
        }
        for name, definition in cleanup_additions.items():
            if name not in cleanup_columns:
                self._connection.execute(
                    f"ALTER TABLE memory_cleanup_tasks ADD COLUMN {name} "  # noqa: S608
                    f"{definition}"
                )

    def _ensure_coordination_columns(self, run_columns: set[str]) -> None:
        if "concurrency" not in run_columns:
            self._connection.execute(
                "ALTER TABLE harness_runs ADD COLUMN concurrency "
                "INTEGER NOT NULL DEFAULT 1"
            )
        proposal_columns = {
            str(row["name"])
            for row in self._connection.execute(
                "PRAGMA table_info(improvement_proposals)"
            )
        }
        if "review_applied" not in proposal_columns:
            self._connection.execute(
                "ALTER TABLE improvement_proposals "
                "ADD COLUMN review_applied INTEGER NOT NULL DEFAULT 0"
            )

    def _ensure_copilot_columns(self) -> None:
        """Add Copilot turn lifecycle fields to older local databases."""
        columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(copilot_turns)")
        }
        if "working_since" not in columns:
            self._connection.execute(
                "ALTER TABLE copilot_turns ADD COLUMN working_since TEXT"
            )
        self._connection.execute(
            "UPDATE copilot_turns SET working_since = started_at "
            "WHERE working_since IS NULL AND status = 'working'"
        )

    def execute(self, sql: str, params: Sequence[object] = ()) -> int:
        """Run one statement and return the id of the last inserted row."""
        if not self._postgres:
            with self._lock:
                return self._connection.execute(sql, params).lastrowid or 0
        statement = self._postgres_sql(sql)
        if statement.lstrip().upper().startswith("INSERT INTO events"):
            statement += " RETURNING event_id"
        elif statement.lstrip().upper().startswith("INSERT INTO harness_activity"):
            statement += " RETURNING activity_id"
        with self._postgres_connection() as conn:
            cursor = conn.execute(statement, params)
            row = cursor.fetchone() if cursor.description else None
            return int(next(iter(row.values()))) if row else 0

    def fetch_all(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        """Return every row a query produces."""
        if not self._postgres:
            with self._lock:
                return self._connection.execute(sql, params).fetchall()
        statement = self._postgres_sql(sql)
        with self._postgres_connection() as conn:
            return conn.execute(statement, params).fetchall()

    def fetch_one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        """Return the first row a query produces, if any."""
        if not self._postgres:
            with self._lock:
                return self._connection.execute(sql, params).fetchone()
        statement = self._postgres_sql(sql)
        with self._postgres_connection() as conn:
            return conn.execute(statement, params).fetchone()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the statements inside as one atomic step."""
        if self._postgres:
            current = getattr(self._local, "connection", None)
            if current is not None:
                with current.transaction():
                    yield
                return
            connection = (
                psycopg.connect(
                    self._path,
                    autocommit=True,
                    prepare_threshold=None,
                    row_factory=cast(Any, dict_row),
                    options="-c search_path=undercover",
                    **CONNECTION_SETTINGS,
                )
                if self._lambda
                else self._pool.connection()
            )
            with connection as conn, conn.transaction():
                self._local.connection = conn
                try:
                    yield
                finally:
                    del self._local.connection
            return
        with self._lock:
            depth = getattr(self._local, "sqlite_transaction_depth", 0)
            savepoint = f"undercover_nested_{depth}"
            if depth:
                self._connection.execute(f"SAVEPOINT {savepoint}")
            else:
                self._connection.execute("BEGIN IMMEDIATE")
            self._local.sqlite_transaction_depth = depth + 1
            try:
                yield
            except BaseException:
                if depth:
                    self._connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                else:
                    self._connection.execute("ROLLBACK")
                raise
            else:
                if depth:
                    self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                else:
                    self._connection.execute("COMMIT")
            finally:
                self._local.sqlite_transaction_depth = depth

    def close(self) -> None:
        """Close the connection. Pooled Postgres connections outlive this instance."""
        if not self._postgres:
            self._connection.close()

    def delete_checkpoints(self, thread_ids: list[str]) -> None:
        """Delete durable LangGraph state for the supplied claim threads."""
        if not self._postgres or not thread_ids:
            return
        with self._postgres_connection() as conn:
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                qualified_name = f"undercover.{table}"
                row = conn.execute(
                    "SELECT to_regclass(%s) AS table_name", (qualified_name,)
                ).fetchone()
                if row is not None and row["table_name"] is not None:
                    conn.execute(
                        f"DELETE FROM {table} WHERE thread_id = ANY(%s)",  # noqa: S608
                        (thread_ids,),
                    )

    @staticmethod
    def _postgres_sql(sql: str) -> str:
        """Translate the small SQL dialect used by repositories to Postgres."""
        ignore_insert = "INSERT OR IGNORE INTO" in sql.upper()
        statement = sql.replace("?", "%s")
        statement = statement.replace("INSERT OR IGNORE INTO", "INSERT INTO")
        statement = statement.replace("INSERT OR REPLACE INTO", "INSERT INTO")
        if "INSERT INTO reference" in statement and "ON CONFLICT" not in statement:
            statement += " ON CONFLICT (kind, key) DO UPDATE SET data = EXCLUDED.data"
        if "INSERT INTO documents" in statement and "ON CONFLICT" not in statement:
            statement += (
                " ON CONFLICT (source) DO UPDATE SET file = EXCLUDED.file, "
                "version = EXCLUDED.version, system = EXCLUDED.system, "
                "owner = EXCLUDED.owner, reviewed = EXCLUDED.reviewed, "
                "text = EXCLUDED.text"
            )
        if (
            "INSERT INTO claim_calculations" in statement
            and "ON CONFLICT" not in statement
        ):
            statement += (
                " ON CONFLICT (claim_id) DO UPDATE SET attempt = EXCLUDED.attempt, "
                "benefit = EXCLUDED.benefit, calculation = EXCLUDED.calculation, "
                "payout = EXCLUDED.payout, created_at = EXCLUDED.created_at"
            )
        if "INSERT INTO claims" in statement and "ON CONFLICT" not in statement:
            statement += " ON CONFLICT (claim_id) DO NOTHING"
        if "INSERT INTO payments" in statement and "ON CONFLICT" not in statement:
            statement += " ON CONFLICT (claim_id) DO NOTHING"
        if ignore_insert and "ON CONFLICT" not in statement:
            statement += " ON CONFLICT DO NOTHING"
        return statement

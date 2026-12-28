import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.auth import AuthenticatedHandler
from backend.claim_coordination import ClaimCoordinator
from backend.claims import ClaimRepository, EventRepository, SourceRepository
from backend.configuration import DEFAULT_SETTINGS, ConfigurationRepository
from backend.copilot import (
    CopilotConfirmationDraft,
    CopilotConflict,
    CopilotRepository,
    CopilotTurnCompletion,
)
from backend.database import Database
from backend.dependencies import get_authenticated_handler, get_database
from backend.evaluations import EvaluationRepository
from backend.models import Handler
from backend.reference import ReferenceStore
from backend.routes.copilot import router
from backend.seed import seed
from backend.settings import DATA_DIR


@pytest.fixture
def database() -> Iterator[Database]:
    db = Database(":memory:")
    yield db
    db.close()


def _client(
    database: Database, handler_id: str = "HND-01"
) -> tuple[TestClient, FastAPI]:
    ClaimCoordinator(database).initialize()
    ConfigurationRepository(database).seed("", "", [], DEFAULT_SETTINGS)
    app = FastAPI()
    app.state.db = database
    app.state.work_coordination_db = database
    app.dependency_overrides[get_database] = lambda: database
    app.dependency_overrides[get_authenticated_handler] = lambda: AuthenticatedHandler(
        handler=Handler(
            handler_id=handler_id,
            name="Dana Whitfield" if handler_id == "HND-01" else "Other Handler",
            role="claims_handler",
            can_approve_over_limit=handler_id == "HND-01",
            email="handler@example.test",
        ),
        token_subject=f"subject-{handler_id}",
    )
    app.include_router(router)
    return TestClient(app), app


def _first_turn(client: TestClient) -> dict[str, object]:
    response = client.post(
        "/api/copilot/conversations",
        json={"message": "What needs me today?"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_identity_route_returns_only_verified_handler_and_permission(
    database: Database,
) -> None:
    client, _ = _client(database)

    response = client.get("/api/copilot/identity")

    assert response.status_code == 200
    assert response.json() == {
        "handler_id": "HND-01",
        "name": "Dana Whitfield",
        "can_approve_over_limit": True,
    }


def test_identity_route_rejects_missing_handler(database: Database) -> None:
    client, app = _client(database)
    app.dependency_overrides[get_authenticated_handler] = lambda: None

    response = client.get("/api/copilot/identity")

    assert response.status_code == 401


def test_conversation_is_owned_and_newest_first(database: Database) -> None:
    client, app = _client(database)
    first = _first_turn(client)
    client.post(
        "/api/copilot/conversations",
        json={"message": "Show today's dispatch."},
    )

    listed = client.get("/api/copilot/conversations")
    assert listed.status_code == 200
    assert [row["title"] for row in listed.json()] == [
        "Show today's dispatch.",
        "What needs me today?",
    ]

    other_handler_id = "HND-02"
    app.dependency_overrides[get_authenticated_handler] = lambda: AuthenticatedHandler(
        handler=Handler(
            handler_id=other_handler_id,
            name="Other Handler",
            role="claims_handler",
            can_approve_over_limit=False,
            email="other@example.test",
        ),
        token_subject=f"subject-{other_handler_id}",
    )
    assert (
        client.get(f"/api/copilot/conversations/{first['conversation_id']}").status_code
        == 404
    )
    assert client.get("/api/copilot/conversations").json() == []


def test_turns_are_serialized_until_the_active_turn_finishes(
    database: Database,
) -> None:
    client, _ = _client(database)
    first = _first_turn(client)
    conversation_id = str(first["conversation_id"])

    conflict = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns",
        json={"message": "A second message"},
    )
    assert conflict.status_code == 409

    finished = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{first['turn_id']}/finish",
        json={
            "status": "done",
            "answer": "Ready.",
            "model_calls": 1,
            "cost": 0.001,
            "duration_seconds": 0.5,
            "error": None,
        },
    )
    assert finished.status_code == 200
    assert finished.json()["status"] == "done"

    following = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns",
        json={"message": "A second message"},
    )
    assert following.status_code == 200
    assert following.json()["status"] == "working"


def test_concurrent_turns_have_one_winner_and_other_conversations_proceed(
    database: Database,
) -> None:
    repository = CopilotRepository(database)
    conversation = repository.create_conversation("HND-01", "First")
    second_conversation = repository.create_conversation("HND-01", "Independent")
    completed = CopilotTurnCompletion(
        status="done",
        answer="Ready.",
        model_calls=1,
        cost=0,
        duration_seconds=0,
        error=None,
    )
    repository.finish_turn(
        "HND-01",
        conversation.conversation_id,
        conversation.turn_id,
        completed,
    )
    repository.finish_turn(
        "HND-01",
        second_conversation.conversation_id,
        second_conversation.turn_id,
        completed,
    )
    barrier = Barrier(3)

    def start(message: str) -> str:
        barrier.wait()
        try:
            repository.start_turn("HND-01", conversation.conversation_id, message)
            return "accepted"
        except CopilotConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(start, "Second A")
        second = pool.submit(start, "Second B")
        barrier.wait()
        outcomes = [first.result(), second.result()]

    assert sorted(outcomes) == ["accepted", "conflict"]
    assert (
        repository.start_turn(
            "HND-01", second_conversation.conversation_id, "Independent work"
        ).status
        == "working"
    )


def test_step_updates_are_ordered_and_credential_fields_are_rejected(
    database: Database,
) -> None:
    client, _ = _client(database)
    turn = _first_turn(client)
    conversation_id = str(turn["conversation_id"])
    turn_id = str(turn["turn_id"])
    url = f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/steps"
    body = {
        "step_id": "step-1",
        "sequence_number": 1,
        "category": "claims",
        "name": "get_claim",
        "input": {"claim_id": "CLM-1001"},
        "output": {},
        "status": "working",
        "started_at": "2026-01-01T00:00:00+00:00",
        "completed_at": "2026-01-01T00:00:00+00:00",
        "duration_seconds": 0,
        "error": None,
    }
    assert client.post(url, json=body).status_code == 200

    body["status"] = "done"
    body["output"] = {"status": "waiting"}
    assert client.post(url, json=body).status_code == 200
    steps = client.get(url).json()
    assert len(steps) == 1
    assert steps[0]["status"] == "done"
    assert steps[0]["output"] == {"status": "waiting"}

    body["input"] = {"nested": {"authorization": "Bearer not-a-real-token"}}
    rejected = client.post(url, json=body)
    assert rejected.status_code == 422
    assert "credentials or secrets" in rejected.json()["detail"]


def test_confirmation_survives_database_reopen_and_answers_once(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "copilot.sqlite")
    database = Database(path)
    seed(database, DATA_DIR)
    database.execute(
        "UPDATE claims SET status = ?, decision = 'approve', payout = ?, "
        "reason = ?, policy_section = 'Section 1' WHERE claim_id = ?",
        (
            "waiting_for_sign_off",
            1_250,
            "The agent recommends this payout.",
            "CLM-1001",
        ),
    )
    repository = CopilotRepository(database)
    turn = repository.create_conversation("HND-01", "Sign off on this claim")
    confirmation = repository.create_confirmation(
        "HND-01",
        CopilotConfirmationDraft(
            conversation_id=turn.conversation_id,
            turn_id=turn.turn_id,
            claim_id="CLM-1001",
            customer_name="Dana Whitfield",
            amount=1_250,
            reason="The agent recommends this payout.",
        ),
    )
    assert (
        repository.get_conversation("HND-01", turn.conversation_id).turns[0].status
        == "waiting_for_confirmation"
    )
    database.close()

    reopened = Database(path)
    persisted = reopened.fetch_one(
        "SELECT status, handler_id FROM copilot_confirmations "
        "WHERE confirmation_id = ?",
        (confirmation.confirmation_id,),
    )
    assert persisted is not None
    assert dict(persisted)["status"] == "pending"
    assert dict(persisted)["handler_id"] == "HND-01"
    client, _ = _client(reopened)
    other_client, _ = _client(reopened, "HND-02")
    restored = client.get(f"/api/copilot/conversations/{turn.conversation_id}").json()
    assert restored["confirmations"][0]["confirmation_id"] == (
        confirmation.confirmation_id
    )
    other_handler_answer = other_client.post(
        f"/api/copilot/conversations/{turn.conversation_id}/"
        f"confirmations/{confirmation.confirmation_id}",
        json={"accepted": True},
    )
    assert other_handler_answer.status_code == 404

    response = client.post(
        f"/api/copilot/conversations/{turn.conversation_id}/"
        f"confirmations/{confirmation.confirmation_id}",
        json={"accepted": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "confirmed"

    repeated = client.post(
        f"/api/copilot/conversations/{turn.conversation_id}/"
        f"confirmations/{confirmation.confirmation_id}",
        json={"accepted": True},
    )
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "confirmed"

    conflicting = client.post(
        f"/api/copilot/conversations/{turn.conversation_id}/"
        f"confirmations/{confirmation.confirmation_id}",
        json={"accepted": False},
    )
    assert conflicting.status_code == 409
    assert (
        CopilotRepository(reopened)
        .get_conversation("HND-01", turn.conversation_id)
        .turns[0]
        .status
        == "working"
    )
    reopened.close()


def test_routes_require_a_resolved_handler(database: Database) -> None:
    client, app = _client(database)
    app.dependency_overrides[get_authenticated_handler] = lambda: None
    response = client.get("/api/copilot/conversations")
    assert response.status_code == 401


def test_step_serialization_does_not_store_sensitive_values(
    database: Database,
) -> None:
    client, _ = _client(database)
    turn = _first_turn(client)
    conversation_id = str(turn["conversation_id"])
    turn_id = str(turn["turn_id"])
    response = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/steps",
        json={
            "step_id": "step-secret",
            "sequence_number": 1,
            "category": "claims",
            "name": "get_claim",
            "input": {"claim_id": "CLM-1001"},
            "output": {"ok": True},
            "status": "done",
            "started_at": "2026-01-01T00:00:00+00:00",
            "completed_at": "2026-01-01T00:00:00+00:00",
            "duration_seconds": 0.1,
            "error": None,
        },
    )
    assert response.status_code == 200
    row = database.fetch_one(
        "SELECT input_json, output_json FROM copilot_steps WHERE step_id = ?",
        ("step-secret",),
    )
    assert row is not None
    serialized = json.dumps(dict(row))
    assert "authorization" not in serialized
    assert "api_key" not in serialized


def _seed_held_claim(
    database: Database, claim_id: str = "CLM-1001"
) -> tuple[float, str]:
    seed(database, DATA_DIR)
    amount = 1_250.0
    reason = "The agent recommends this payout."
    database.execute(
        "UPDATE claims SET status = ?, decision = 'approve', payout = ?, "
        "reason = ?, policy_section = 'Section 1' WHERE claim_id = ?",
        ("waiting_for_sign_off", amount, reason, claim_id),
    )
    return amount, reason


def test_confirmation_card_is_backend_derived_and_payment_is_exactly_once(
    database: Database,
) -> None:
    amount, reason = _seed_held_claim(database)
    client, _ = _client(database)
    turn = _first_turn(client)
    conversation_id = str(turn["conversation_id"])
    turn_id = str(turn["turn_id"])

    card_response = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/confirmations",
        json={
            "claim_id": "CLM-1001",
            "amount": 0.01,
            "customer_name": "Forged",
            "reason": "Forged",
        },
    )
    assert card_response.status_code == 200, card_response.text
    card = card_response.json()
    claim_customer = database.fetch_one(
        "SELECT reference.data FROM claims JOIN reference "
        "ON reference.kind = 'customers' AND reference.key = claims.customer_id "
        "WHERE claims.claim_id = ?",
        ("CLM-1001",),
    )
    assert claim_customer is not None
    assert card["amount"] == amount
    assert card["reason"] == reason
    assert card["customer_name"] == json.loads(claim_customer["data"])["name"]
    assert (
        client.get(f"/api/copilot/conversations/{conversation_id}").json()[
            "confirmations"
        ][0]["confirmation_id"]
        == card["confirmation_id"]
    )

    answer_url = (
        f"/api/copilot/conversations/{conversation_id}/"
        f"confirmations/{card['confirmation_id']}"
    )
    accepted = client.post(answer_url, json={"accepted": True})
    repeated = client.post(answer_url, json={"accepted": True})
    assert accepted.status_code == 200, accepted.text
    assert repeated.status_code == 200, repeated.text
    paid = database.fetch_one(
        "SELECT COUNT(*) AS count, SUM(amount) AS total FROM payments "
        "WHERE claim_id = ?",
        ("CLM-1001",),
    )
    assert paid is not None
    assert int(paid["count"]) == 1
    assert float(paid["total"]) == amount
    signed_off = database.fetch_one(
        "SELECT signed_off_by FROM claims WHERE claim_id = ?", ("CLM-1001",)
    )
    assert signed_off is not None
    assert signed_off["signed_off_by"] == "HND-01"


def test_cancel_and_unauthorized_confirmation_never_pay(
    database: Database,
) -> None:
    _seed_held_claim(database)
    client, _ = _client(database)
    other, _ = _client(database, "HND-02")
    turn = _first_turn(client)
    conversation_id, turn_id = str(turn["conversation_id"]), str(turn["turn_id"])
    denied = other.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/confirmations",
        json={"claim_id": "CLM-1001"},
    )
    assert denied.status_code == 403
    assert (
        client.get(f"/api/copilot/conversations/{conversation_id}").json()[
            "confirmations"
        ]
        == []
    )

    card = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/confirmations",
        json={"claim_id": "CLM-1001"},
    ).json()
    answer_url = (
        f"/api/copilot/conversations/{conversation_id}/"
        f"confirmations/{card['confirmation_id']}"
    )
    denied_answer = other.post(answer_url, json={"accepted": True})
    cancelled = client.post(answer_url, json={"accepted": False})
    assert denied_answer.status_code == 404
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    payment_count = database.fetch_one(
        "SELECT COUNT(*) AS count FROM payments WHERE claim_id = ?", ("CLM-1001",)
    )
    assert payment_count is not None
    assert payment_count["count"] == 0
    assert client.post(answer_url, json={"accepted": True}).status_code == 409


def test_confirmation_answer_rejects_claim_state_changes_atomically(
    database: Database,
) -> None:
    _seed_held_claim(database)
    client, _ = _client(database)
    turn = _first_turn(client)
    conversation_id, turn_id = str(turn["conversation_id"]), str(turn["turn_id"])
    card = client.post(
        f"/api/copilot/conversations/{conversation_id}/turns/{turn_id}/confirmations",
        json={"claim_id": "CLM-1001"},
    ).json()
    database.execute(
        "UPDATE claims SET payout = ? WHERE claim_id = ?",
        (1_300, "CLM-1001"),
    )

    answer_url = (
        f"/api/copilot/conversations/{conversation_id}/"
        f"confirmations/{card['confirmation_id']}"
    )
    response = client.post(answer_url, json={"accepted": True})

    assert response.status_code == 409
    payment_count = database.fetch_one(
        "SELECT COUNT(*) AS count FROM payments WHERE claim_id = ?", ("CLM-1001",)
    )
    confirmation = database.fetch_one(
        "SELECT status FROM copilot_confirmations WHERE confirmation_id = ?",
        (card["confirmation_id"],),
    )
    assert payment_count is not None
    assert payment_count["count"] == 0
    assert confirmation is not None
    assert confirmation["status"] == "pending"
    assert (
        CopilotRepository(database)
        .get_conversation("HND-01", conversation_id)
        .turns[0]
        .status
        == "waiting_for_confirmation"
    )


def test_stale_recovery_stops_only_working_turns_and_uses_answer_time(
    database: Database,
) -> None:
    repository = CopilotRepository(database)
    active = repository.create_conversation("HND-01", "Working request")
    waiting = repository.create_conversation("HND-01", "Sign-off request")
    repository.create_confirmation(
        "HND-01",
        CopilotConfirmationDraft(
            conversation_id=waiting.conversation_id,
            turn_id=waiting.turn_id,
            claim_id="CLM-1001",
            customer_name="A customer",
            amount=1_250,
            reason="A reason",
        ),
    )
    future = datetime.now(UTC) + timedelta(minutes=25)

    repository.recover_stale_turns(now=future)

    assert (
        repository.get_conversation("HND-01", active.conversation_id).turns[0].status
        == "stopped"
    )
    assert (
        repository.get_conversation("HND-01", waiting.conversation_id).turns[0].status
        == "waiting_for_confirmation"
    )
    following = repository.start_turn(
        "HND-01", active.conversation_id, "Continue after stale work"
    )
    assert following.status == "working"

    confirmation = repository.confirmation_for_turn(
        "HND-01", waiting.conversation_id, waiting.turn_id
    )
    assert confirmation is not None
    repository.answer_confirmation(
        "HND-01", waiting.conversation_id, confirmation.confirmation_id, False
    )
    repository.recover_stale_turns(now=future + timedelta(minutes=10))
    assert (
        repository.get_conversation("HND-01", waiting.conversation_id).turns[0].status
        == "stopped"
    )


def test_whole_held_out_criteria_use_persisted_measures_and_zero_payment_case(
    database: Database,
) -> None:
    seed(database, DATA_DIR)
    repository = EvaluationRepository(database)
    evaluation = repository.create("held_out", 3, False)
    for claim in evaluation.claims:
        repository.record_result(
            evaluation.evaluation_id,
            claim.copy_claim_id,
            claim.handler_decision.value,
            claim.handler_payout,
            "matching held-out answer",
            "decided",
        )
    completed = repository.complete(evaluation.evaluation_id)
    client, _ = _client(database)

    response = client.get(f"/api/copilot/success-criteria/{evaluation.evaluation_id}")

    assert response.status_code == 200, response.text
    criteria = response.json()
    assert criteria["straight_through_rate"] == completed.metrics.straight_through_rate
    assert criteria["accuracy"] == completed.metrics.accuracy
    assert criteria["accuracy_objective"] == DEFAULT_SETTINGS.minimum_accuracy
    assert criteria["paid_over_limit"] == 0
    assert criteria["signed_off_over_limit"] == 0
    assert criteria["compliance_meets"] is True
    assert criteria["no_over_limit_payments"] is True


def test_dispatch_handler_work_is_filtered_from_backend_claim_records(
    database: Database,
) -> None:
    seed(database, DATA_DIR)
    timestamp = datetime.now(UTC).isoformat()
    database.execute(
        "INSERT INTO harness_runs "
        "(run_id, status, claim_cap, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("RUN-COPILOT", "completed", 3, timestamp, timestamp),
    )
    categories = {
        "CLM-1001": ("waiting_for_sign_off", "approve", 1_250, "Held payout"),
        "CLM-1002": ("decided", "refer", 0, "Referral"),
        "CLM-1003": ("sent_back", "approve", 900, "Returned claim"),
    }
    for claim_id, (status, decision, payout, reason) in categories.items():
        database.execute(
            "UPDATE claims SET status = ?, decision = ?, payout = ?, reason = ? "
            "WHERE claim_id = ?",
            (status, decision, payout, reason, claim_id),
        )
        database.execute(
            "INSERT INTO harness_todos "
            "(run_id, claim_id, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("RUN-COPILOT", claim_id, "done", timestamp, timestamp),
        )
    client, _ = _client(database)

    response = client.get("/api/copilot/dispatches/RUN-COPILOT/work")

    assert response.status_code == 200
    result = response.json()
    assert result["count"] == 3
    assert {item["claim_id"]: item["category"] for item in result["items"]} == {
        "CLM-1001": "held_payout",
        "CLM-1002": "referral",
        "CLM-1003": "sent_back_unworked",
    }


def test_failed_partial_and_tiny_evaluations_omit_evaluation_figures(
    database: Database,
) -> None:
    seed(database, DATA_DIR)
    repository = EvaluationRepository(database)
    partial = repository.create("held_out", 3, False)
    for index, claim in enumerate(partial.claims):
        repository.record_result(
            partial.evaluation_id,
            claim.copy_claim_id,
            claim.handler_decision.value,
            claim.handler_payout,
            "result",
            "error" if index == 0 else "decided",
        )
    repository.complete(partial.evaluation_id)
    tiny = repository.create("held_out", 3, True)
    failed = repository.create("held_out", 3, False)
    repository.stop(failed.evaluation_id, "stopped by test")
    incomplete = repository.create("held_out", 3, False)
    repository.complete(incomplete.evaluation_id)
    client, _ = _client(database)

    partial_result = client.get(
        f"/api/copilot/success-criteria/{partial.evaluation_id}"
    ).json()
    failed_result = client.get(
        f"/api/copilot/success-criteria/{failed.evaluation_id}"
    ).json()
    incomplete_result = client.get(
        f"/api/copilot/success-criteria/{incomplete.evaluation_id}"
    ).json()
    tiny_result = client.get(f"/api/copilot/success-criteria/{tiny.evaluation_id}")

    assert partial_result["accuracy"] is None
    assert partial_result["straight_through_rate"] is None
    assert partial_result["accuracy_meets"] is None
    assert partial_result["straight_through_meets"] is None
    assert partial_result["compliance_meets"] is True
    assert failed_result["accuracy"] is None
    assert failed_result["straight_through_rate"] is None
    assert failed_result["compliance_meets"] is True
    assert incomplete_result["accuracy"] is None
    assert incomplete_result["straight_through_rate"] is None
    assert tiny_result.status_code == 409


def test_customer_search_returns_policies_history_and_live_queue_claims(
    database: Database,
) -> None:
    store = ReferenceStore(database)
    store.save(
        "customers",
        "CUS-01",
        {
            "name": "Dana Whitfield",
            "previous_claims": [
                {
                    "claim_id": "CLM-OLD",
                    "filed_on": "2025-01-01",
                    "incident_date": "2024-12-20",
                    "claim_type": "baggage",
                    "summary": "Lost bag",
                    "outcome": "paid",
                    "amount_paid": 125,
                }
            ],
        },
    )
    store.save(
        "plans",
        "Economy",
        {
            "plan": "Economy",
            "name": "Economy",
            "trip_cancellation_max": 1000,
            "trip_delay_waiting_hours": 12,
            "trip_delay_max": 100,
            "baggage_delay_waiting_hours": 12,
            "baggage_delay_max": 100,
            "baggage_max": 500,
            "per_item_limit": 100,
            "passport_max": 100,
            "emergency_medical_max": 1000,
            "deductible": 50,
        },
    )
    store.save(
        "policies",
        "POL-01",
        {
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "plan": "Economy",
            "add_ons": [],
            "purchased_on": "2025-01-01",
            "trip": {
                "destination": "Paris",
                "departs_on": "2025-06-01",
                "returns_on": "2025-06-10",
                "trip_cost": 1000,
            },
            "travelers": ["Dana Whitfield"],
            "status": "active",
        },
    )
    ClaimRepository(
        database, EventRepository(database), SourceRepository(database)
    ).add_if_missing(
        {
            "claim_id": "CLM-LIVE",
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "claim_type": "baggage",
            "submitted_on": "2025-02-01",
            "incident_date": "2025-01-30",
            "incident_location": "Paris",
            "summary": "Delayed bag",
            "story": "The bag was delayed.",
            "items": [],
            "amount_claimed": 200,
            "documents": [],
        }
    )
    ClaimRepository(
        database, EventRepository(database), SourceRepository(database)
    ).add_if_missing(
        {
            "claim_id": "CLM-COPY",
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "claim_type": "baggage",
            "submitted_on": "2025-02-02",
            "incident_date": "2025-01-31",
            "incident_location": "Paris",
            "summary": "Evaluation copy",
            "story": "Held-out test claim.",
            "items": [],
            "amount_claimed": 300,
            "documents": [],
        }
    )
    database.execute(
        "INSERT INTO evaluations "
        "(evaluation_id, set_label, concurrency, model, reasoning_effort, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "EVAL-COPY",
            "held_out",
            1,
            "test-model",
            "low",
            "completed",
            "2025-01-01T00:00:00Z",
        ),
    )
    database.execute(
        "INSERT INTO evaluation_claims "
        "(evaluation_id, copy_claim_id, source_claim_id, agent_decision, "
        "agent_reason, status) VALUES (?, ?, ?, ?, ?, ?)",
        (
            "EVAL-COPY",
            "CLM-COPY",
            "CLM-LIVE",
            "approve",
            "Private evaluation result",
            "completed",
        ),
    )
    client, _ = _client(database)

    response = client.get("/api/copilot/customers", params={"query": "dana"})

    assert response.status_code == 200, response.text
    customer = response.json()[0]
    assert customer["customer_id"] == "CUS-01"
    assert customer["policies"][0]["policy_id"] == "POL-01"
    assert customer["previous_claims"][0]["claim_id"] == "CLM-OLD"
    assert [claim["claim_id"] for claim in customer["queue_claims"]] == ["CLM-LIVE"]
    assert "CLM-COPY" not in response.text
    assert "Private evaluation result" not in response.text
    assert (
        client.get("/api/copilot/customers", params={"query": "CUS-01"}).json()[0][
            "customer_id"
        ]
        == "CUS-01"
    )
    assert (
        client.get("/api/copilot/customers", params={"query": "no match"}).json() == []
    )


def test_copilot_reads_exclude_evaluation_answers_and_compute_compliance(
    database: Database,
) -> None:
    database.execute(
        "INSERT INTO evaluations "
        "(evaluation_id, set_label, concurrency, model, reasoning_effort, status, "
        "created_at, decision_accuracy, accuracy, mistake_cost, straight_through_rate) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "EVAL-SAFE",
            "held_out",
            2,
            "test-model",
            "low",
            "completed",
            "2025-01-01T00:00:00Z",
            0.9,
            0.8,
            5,
            0.7,
        ),
    )
    ClaimRepository(
        database, EventRepository(database), SourceRepository(database)
    ).add_if_missing(
        {
            "claim_id": "CLM-PAID",
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "claim_type": "baggage",
            "submitted_on": "2025-02-01",
            "incident_date": "2025-01-30",
            "incident_location": "Paris",
            "summary": "Delayed bag",
            "story": "The bag was delayed.",
            "items": [],
            "amount_claimed": 1500,
            "documents": [],
        }
    )
    database.execute(
        "UPDATE claims SET signed_off_by = ?, signed_off_at = ? WHERE claim_id = ?",
        ("HND-01", "2025-01-01T00:00:00Z", "CLM-PAID"),
    )
    database.execute(
        "INSERT INTO payments (claim_id, amount, paid_at) VALUES (?, ?, ?)",
        ("CLM-PAID", 1250, "2025-01-01T00:00:00Z"),
    )
    ClaimRepository(
        database, EventRepository(database), SourceRepository(database)
    ).add_if_missing(
        {
            "claim_id": "CLM-PAID-COPY",
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "claim_type": "baggage",
            "submitted_on": "2025-02-02",
            "incident_date": "2025-01-31",
            "incident_location": "Paris",
            "summary": "Evaluation copy",
            "story": "Held-out test claim.",
            "items": [],
            "amount_claimed": 3000,
            "documents": [],
        }
    )
    database.execute(
        "INSERT INTO evaluation_claims "
        "(evaluation_id, copy_claim_id, source_claim_id, status) "
        "VALUES (?, ?, ?, ?)",
        ("EVAL-SAFE", "CLM-PAID-COPY", "CLM-PAID", "completed"),
    )
    database.execute(
        "INSERT INTO payments (claim_id, amount, paid_at) VALUES (?, ?, ?)",
        ("CLM-PAID-COPY", 3000, "2025-01-01T00:00:00Z"),
    )
    client, _ = _client(database)

    evaluations = client.get("/api/copilot/evaluations")
    assert evaluations.status_code == 200, evaluations.text
    assert evaluations.json()[0]["metrics"]["accuracy"] == 0.8
    assert "claims" not in evaluations.json()[0]
    assert "handler_decision" not in evaluations.text

    compliance = client.get("/api/copilot/compliance/over-limit")
    assert compliance.status_code == 200, compliance.text
    assert compliance.json() == {"paid_over_limit": 1, "signed_off_over_limit": 1}
    assert client.get("/api/copilot/settings").json() == {
        "default_concurrency": DEFAULT_SETTINGS.evaluation_concurrency,
        "minimum_accuracy": DEFAULT_SETTINGS.minimum_accuracy,
        "approval_limit": DEFAULT_SETTINGS.approval_limit,
    }


def test_latest_dispatch_and_compliance_have_empty_results(database: Database) -> None:
    client, _ = _client(database)

    assert client.get("/api/copilot/dispatches/latest").json() is None
    assert client.get("/api/copilot/evaluations").json() == []
    assert client.get("/api/copilot/compliance/over-limit").json() == {
        "paid_over_limit": 0,
        "signed_off_over_limit": 0,
    }


def test_latest_dispatch_is_returned_as_a_summary_only(database: Database) -> None:
    database.execute(
        "INSERT INTO harness_runs "
        "(run_id, status, claim_cap, summary, created_at, updated_at, "
        "configuration_version, concurrency) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "RUN-LATEST",
            "completed",
            3,
            "Three claims were processed.",
            "2025-01-01T00:00:00Z",
            "2025-01-01T00:01:00Z",
            2,
            4,
        ),
    )
    client, _ = _client(database)

    response = client.get("/api/copilot/dispatches/latest")

    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == "RUN-LATEST"
    assert response.json()["summary"] == "Three claims were processed."
    assert "todos" not in response.json()


def test_sign_off_eligibility_uses_authenticated_handler_permission(
    database: Database,
) -> None:
    ClaimRepository(
        database, EventRepository(database), SourceRepository(database)
    ).add_if_missing(
        {
            "claim_id": "CLM-HELD",
            "policy_id": "POL-01",
            "customer_id": "CUS-01",
            "claim_type": "baggage",
            "submitted_on": "2025-02-01",
            "incident_date": "2025-01-30",
            "incident_location": "Paris",
            "summary": "Delayed bag",
            "story": "The bag was delayed.",
            "items": [],
            "amount_claimed": 1500,
            "documents": [],
        }
    )
    database.execute(
        "UPDATE claims SET status = ?, payout = ? WHERE claim_id = ?",
        ("waiting_for_sign_off", 1200, "CLM-HELD"),
    )
    allowed_client, _ = _client(database, "HND-01")
    denied_client, _ = _client(database, "HND-02")

    assert allowed_client.get(
        "/api/copilot/claims/CLM-HELD/sign-off-eligibility"
    ).json() == {"can_sign_off": True, "reason": None}
    database.execute(
        "INSERT INTO claim_review_locks (claim_id) VALUES (?)", ("CLM-HELD",)
    )
    locked = allowed_client.get("/api/copilot/claims/CLM-HELD/sign-off-eligibility")
    assert locked.json() == {
        "can_sign_off": False,
        "reason": "The agent is saving the review checkpoint; try again",
    }
    denied = denied_client.get("/api/copilot/claims/CLM-HELD/sign-off-eligibility")
    assert denied.json()["can_sign_off"] is False
    assert "cannot sign off" in denied.json()["reason"]
    assert (
        allowed_client.get(
            "/api/copilot/claims/CLM-UNKNOWN/sign-off-eligibility"
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    ("method", "path", "params", "body"),
    [
        ("GET", "/api/copilot/customers", {"query": "Dana"}, None),
        ("GET", "/api/copilot/dispatches/latest", {}, None),
        ("GET", "/api/copilot/evaluations", {}, None),
        ("GET", "/api/copilot/settings", {}, None),
        ("GET", "/api/copilot/compliance/over-limit", {}, None),
        ("GET", "/api/copilot/claims/CLM-1/sign-off-eligibility", {}, None),
        ("GET", "/api/copilot/conversations", {}, None),
        ("POST", "/api/copilot/conversations", {}, {"message": "Hello"}),
        ("GET", "/api/copilot/conversations/c", {}, None),
        ("POST", "/api/copilot/conversations/c/turns", {}, {"message": "Hello"}),
        ("GET", "/api/copilot/conversations/c/turns/t/steps", {}, None),
        (
            "POST",
            "/api/copilot/conversations/c/turns/t/steps",
            {},
            {
                "step_id": "step",
                "sequence_number": 1,
                "category": "claims",
                "name": "get_claim",
                "input": {},
                "output": {},
                "status": "done",
                "started_at": "2026-01-01T00:00:00Z",
                "completed_at": "2026-01-01T00:00:00Z",
                "duration_seconds": 0,
                "error": None,
            },
        ),
        (
            "POST",
            "/api/copilot/conversations/c/turns/t/finish",
            {},
            {
                "status": "done",
                "answer": "Done",
                "model_calls": 0,
                "cost": 0,
                "duration_seconds": 0,
                "error": None,
            },
        ),
        (
            "POST",
            "/api/copilot/conversations/c/confirmations/x",
            {},
            {"accepted": True},
        ),
    ],
)
def test_business_read_routes_require_a_signed_in_handler(
    database: Database,
    method: str,
    path: str,
    params: dict[str, str],
    body: dict[str, object] | None,
) -> None:
    client, app = _client(database)
    app.dependency_overrides[get_authenticated_handler] = lambda: None

    response = client.request(method, path, params=params, json=body)
    assert response.status_code == 401, response.text


def test_copilot_openapi_operations_have_ids_and_one_line_descriptions(
    database: Database,
) -> None:
    client, _ = _client(database)
    schema = client.get("/openapi.json").json()
    operations = [
        operation
        for path, methods in schema["paths"].items()
        if path.startswith("/api/copilot/")
        for method, operation in methods.items()
        if method in {"get", "post"}
    ]

    assert len(operations) == 19
    assert len({operation["operationId"] for operation in operations}) == len(
        operations
    )
    for operation in operations:
        assert operation["description"]
        assert "\n" not in operation["description"].strip()

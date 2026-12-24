"""The agent's only way to reach claims, policies and its instructions."""

import os
from typing import Any

import httpx

DEFAULT_BACKEND_URL = "http://localhost:8000"
REQUEST_TIMEOUT_SECONDS = 30
CLIENT_ERROR = 400
SERVER_ERROR = 500
NOT_FOUND = 404

JsonObject = dict[str, Any]


class BackendError(Exception):
    """The backend refused a request."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def backend_client() -> httpx.Client:
    """Return a client for the backend named in BACKEND_URL."""
    return httpx.Client(
        base_url=os.getenv("BACKEND_URL", DEFAULT_BACKEND_URL),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


class BackendApi:
    """Typed calls to the backend's API."""

    def __init__(self, client: httpx.Client, version: int | None = None) -> None:
        self._client = client
        self.version = version

    def list_claims(self) -> list[JsonObject]:
        """List the claims queue."""
        return self._request("GET", "/api/claims")

    def get_claim(self, claim_id: str) -> JsonObject:
        """Return a claim in full."""
        return self._request("GET", f"/api/claims/{claim_id}")

    def get_policy(self, policy_id: str) -> JsonObject:
        """Return a policy with its plan."""
        return self._request("GET", f"/api/policies/{policy_id}")

    def get_claim_history(self, customer_id: str) -> list[JsonObject]:
        """Return a customer's earlier claims."""
        return self._request("GET", f"/api/customers/{customer_id}/claim-history")

    def get_policy_wording(self) -> str:
        """Return the policy wording text."""
        return self._request("GET", "/api/policy-wording")["text"]

    def get_run_configuration(self, version: int | None = None) -> JsonObject:
        """Return the instructions, model and effort of a version, or the current."""
        chosen = version if version is not None else self.version
        path = "current" if chosen is None else str(chosen)
        return self._request("GET", f"/api/configuration/{path}/run")

    def get_instructions(self) -> str:
        """Return the instructions of the version this run uses."""
        return self.get_run_configuration()["instructions"]

    def get_approval_limit(self) -> float:
        """Return the payout above which a handler must sign off."""
        return self._request("GET", "/api/approval-limit")["limit"]

    def calculate_payout(  # noqa: PLR0913, PLR0917
        self,
        claim_id: str,
        policy_id: str,
        benefit: str,
        lines: list[JsonObject],
        paid_by_others: float = 0,
    ) -> JsonObject:
        """Calculate a claim payout using the backend rules."""
        return self._request(
            "POST",
            "/api/payout",
            {
                "claim_id": claim_id,
                "policy_id": policy_id,
                "benefit": benefit,
                "lines": lines,
                "paid_by_others": paid_by_others,
            },
        )

    def start_queue_run(self, claim_cap: int) -> JsonObject:
        """Create a capped persistent queue run."""
        return self._request("POST", "/api/runs", {"claim_cap": claim_cap})

    def get_current_queue_run(self) -> JsonObject | None:
        """Return the newest queue run, or none when no run exists."""
        try:
            return self._request("GET", "/api/runs/current")
        except BackendError as error:
            if error.status_code == NOT_FOUND:
                return None
            raise

    def list_available_claims(self) -> list[JsonObject]:
        """List claims eligible for a dispatch."""
        return self._request("GET", "/api/claims/available")

    def get_queue_run(self, run_id: str) -> JsonObject:
        """Return one persisted dispatch run."""
        return self._request("GET", f"/api/runs/{run_id}")

    def pause_queue_run(self, run_id: str) -> JsonObject:
        """Pause one persisted dispatch run."""
        return self._request("POST", f"/api/runs/{run_id}/pause")

    def resume_queue_run(self, run_id: str, concurrency: int) -> JsonObject:
        """Resume one paused dispatch run."""
        return self._request(
            "POST",
            f"/api/runs/{run_id}/resume",
            {"concurrency": concurrency},
        )

    def cancel_queue_run(self, run_id: str) -> JsonObject:
        """Cancel one persisted dispatch run."""
        return self._request("POST", f"/api/runs/{run_id}/cancel")

    def start_run_claim(self, run_id: str, claim_id: str) -> None:
        """Mark one planned claim as in progress."""
        self._request("POST", f"/api/runs/{run_id}/claims/{claim_id}/start", {})

    def complete_run_claim(self, run_id: str, claim_id: str, summary: str) -> None:
        """Mark one claim in a queue run as done."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/claims/{claim_id}/complete",
            {"summary": summary},
        )

    def retry_run_claim(self, run_id: str, claim_id: str, reason: str) -> None:
        """Schedule one failed queue-run claim for retry."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/claims/{claim_id}/retry",
            {"reason": reason},
        )

    def admit_breaker(self, category: str) -> JsonObject:
        """Ask whether new work may start against a dependency."""
        return self._request("POST", f"/api/breakers/{category}/admit")

    def record_breaker_failure(self, category: str, reason: str) -> JsonObject:
        """Record a retryable failure of a dependency."""
        return self._request(
            "POST", f"/api/breakers/{category}/failure", {"reason": reason}
        )

    def record_breaker_success(self, category: str) -> JsonObject:
        """Record a success of a dependency."""
        return self._request("POST", f"/api/breakers/{category}/success")

    def record_run_activity(
        self, run_id: str, claim_id: str, kind: str, message: str
    ) -> None:
        """Record coordinator activity on a queue run."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/activity",
            {
                "claim_id": claim_id,
                "source": "coordinator",
                "kind": kind,
                "message": message,
            },
        )

    def complete_queue_run(self, run_id: str, summary: str) -> None:
        """Finish a queue run with a handler-facing summary."""
        self._request("POST", f"/api/runs/{run_id}/complete", {"summary": summary})

    def create_evaluation(
        self, set_label: str, concurrency: int, tiny: bool
    ) -> JsonObject:
        """Create isolated evaluation copies."""
        return self._request(
            "POST",
            "/api/evaluations",
            {"set_label": set_label, "concurrency": concurrency, "tiny": tiny},
        )

    def start_evaluation(self, evaluation_id: str) -> JsonObject:
        """Mark an evaluation as running."""
        return self._request("POST", f"/api/evaluations/{evaluation_id}/start", {})

    def get_evaluation(self, evaluation_id: str) -> JsonObject:
        """Read an evaluation and its copies."""
        return self._request("GET", f"/api/evaluations/{evaluation_id}")

    def list_evaluations(self) -> list[JsonObject]:
        """List evaluations newest first."""
        return self._request("GET", "/api/evaluations")

    def record_evaluation_result(
        self, evaluation_id: str, copy_claim_id: str, result: JsonObject
    ) -> None:
        """Persist one isolated claim result."""
        self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/claims/{copy_claim_id}/result",
            result,
        )

    def stop_evaluation(self, evaluation_id: str, reason: str) -> JsonObject:
        """Mark an evaluation stopped before it finished."""
        return self._request(
            "POST", f"/api/evaluations/{evaluation_id}/stop", {"reason": reason}
        )

    def complete_evaluation(self, evaluation_id: str) -> JsonObject:
        """Calculate and persist scoreboard metrics."""
        return self._request("POST", f"/api/evaluations/{evaluation_id}/complete", {})

    def start_claim(self, claim_id: str) -> JsonObject:
        """Mark a claim in progress."""
        return self._request("POST", f"/api/claims/{claim_id}/start")

    def mark_claim_error(self, claim_id: str, reason: str) -> JsonObject:
        """Record a model or inference-provider failure."""
        return self._request(
            "POST", f"/api/claims/{claim_id}/error", {"reason": reason}
        )

    def record_recovery(
        self, claim_id: str, status: str, checkpoint_at: str
    ) -> JsonObject:
        """Record the latest durable graph checkpoint state."""
        return self._request(
            "POST",
            f"/api/claims/{claim_id}/recovery",
            {"status": status, "checkpoint_at": checkpoint_at},
        )

    def record_decision(  # noqa: PLR0913, PLR0917
        self,
        claim_id: str,
        decision: str,
        payout: float,
        reason: str,
        policy_section: str,
        decided_by: str,
    ) -> JsonObject:
        """Record the decision on a claim."""
        body = {
            "decision": decision,
            "payout": payout,
            "reason": reason,
            "policy_section": policy_section,
            "decided_by": decided_by,
        }
        return self._request("POST", f"/api/claims/{claim_id}/decision", body)

    def record_event(self, claim_id: str, kind: str, message: str) -> JsonObject:
        """Log one step on a claim."""
        body = {"kind": kind, "message": message}
        return self._request("POST", f"/api/claims/{claim_id}/events", body)

    def record_claim_source(self, claim_id: str, lookup: JsonObject) -> JsonObject:
        """Log one lookup, with the file, system, owner and review date it came from."""
        return self._request("POST", f"/api/claims/{claim_id}/sources", lookup)

    def hold_payment(self, claim_id: str, reason: str) -> JsonObject:
        """Hold an approved payment for a handler because the Gateway refused it."""
        return self._request(
            "POST", f"/api/claims/{claim_id}/gateway-hold", {"reason": reason}
        )

    def memory_tasks(self) -> list[JsonObject]:
        """List the pending customer-memory writes."""
        return self._request("GET", "/api/memory-tasks")

    def queue_item_memory(self, claim_id: str, fingerprint: str) -> JsonObject | None:
        """Queue this screened claim's item snapshot."""
        return self._request(
            "POST",
            f"/api/item-memory-tasks/{claim_id}/queue",
            {"fingerprint": fingerprint},
        )

    def item_memory_tasks(self) -> list[JsonObject]:
        """List the pending item-memory snapshots."""
        return self._request("GET", "/api/item-memory-tasks")

    def item_backfill_batch(self, limit: int) -> list[str]:
        """List a bounded batch of live claims for historical screening."""
        return self._request("GET", f"/api/item-memory-backfill/batch/{limit}")

    def acquire_item_backfill_lease(self) -> str:
        """Acquire the exclusive historical backfill lease."""
        return self._request("POST", "/api/item-memory-backfill/lease")["token"]

    def release_item_backfill_lease(self, token: str) -> None:
        """Release this operator's backfill lease."""
        self._request("POST", "/api/item-memory-backfill/release", {"token": token})

    def queue_backfill_item(
        self, claim_id: str, fingerprint: str, token: str
    ) -> JsonObject | None:
        """Queue a screened historical snapshot under the current lease."""
        return self._request(
            "POST",
            f"/api/item-memory-backfill/queue/{claim_id}",
            {"fingerprint": fingerprint, "token": token},
        )

    def item_backfill_progress(self) -> JsonObject:
        """Read historical screening and pending-write counts."""
        return self._request("GET", "/api/item-memory-backfill/progress")

    def record_item_backfill(self, claim_id: str, result: JsonObject) -> JsonObject:
        """Persist one historical screening outcome."""
        return self._request("POST", f"/api/item-memory-backfill/{claim_id}", result)

    def finish_item_memory(
        self, claim_id: str, revision: int, error: str | None = None
    ) -> JsonObject:
        """Acknowledge one snapshot revision, or leave it pending."""
        status = "failed" if error else "done"
        return self._request(
            "POST",
            f"/api/item-memory-tasks/{claim_id}/{revision}/{status}",
            {"error": error} if error else None,
        )

    def finish_memory_task(self, task_id: str, error: str | None = None) -> JsonObject:
        """Mark a memory write saved, or keep it pending with its error."""
        path = f"/api/memory-tasks/{task_id}/{'failed' if error else 'done'}"
        return self._request("POST", path, {"error": error} if error else None)

    def record_model_usage(self, usage: JsonObject) -> None:
        """Record one model reply's usage metadata."""
        self._request("POST", "/api/usage/model", usage)

    def record_timing(self, timing: JsonObject) -> None:
        """Record one active claim-processing segment."""
        self._request("POST", "/api/usage/timing", timing)

    def pay_claim(self, claim_id: str, amount: float) -> JsonObject:
        """Pay a claim."""
        return self._request(
            "POST", f"/api/claims/{claim_id}/payment", {"amount": amount}
        )

    def _request(self, method: str, path: str, body: JsonObject | None = None) -> Any:  # noqa: ANN401
        headers = {"X-API-Key": os.getenv("UNDERCOVER_API_KEY", "")}
        response = self._client.request(
            method, path, json=body, headers=headers, timeout=720
        )
        if CLIENT_ERROR <= response.status_code < SERVER_ERROR:
            raise BackendError(response.status_code, str(response.json()["detail"]))
        response.raise_for_status()
        return response.json()

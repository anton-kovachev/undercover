"""The agent's only way to reach claims, policies and its instructions."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from agent.claim_context import current_claim

DEFAULT_BACKEND_URL = "http://localhost:8000"
REQUEST_TIMEOUT_SECONDS = 30
CLIENT_ERROR = 400
SERVER_ERROR = 500
NOT_FOUND = 404

JsonObject = dict[str, Any]


@dataclass(frozen=True)
class WorkOwner:
    """The backend-issued identity of one global worker."""

    kind: Literal["dispatch", "evaluation", "round"]
    work_id: str
    lease_token: str = field(repr=False)

    def body(self) -> dict[str, str]:
        """Return the backend's ownership payload."""
        return {
            "kind": self.kind,
            "work_id": self.work_id,
            "lease_token": self.lease_token,
        }


class WorkLeaseLost(RuntimeError):
    """A worker must stop because it no longer has a current lease."""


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

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        client: httpx.Client,
        version: int | None = None,
        owner: WorkOwner | None = None,
        check_work: Callable[[], None] | None = None,
        verify_work: Callable[[], None] | None = None,
        claim_id: str | None = None,
        claim_lease_token: str | None = None,
    ) -> None:
        self._client = client
        self.version = version
        self.owner = owner
        self.check_work = check_work
        self.verify_work = verify_work
        self.claim_id = claim_id
        self.claim_lease_token = claim_lease_token

    def for_claim(self, claim_id: str, token: str) -> "BackendApi":
        """Bind one worker to the capability issued for its claim."""
        return BackendApi(
            self._client,
            self.version,
            self.owner,
            self.check_work,
            self.verify_work,
            claim_id,
            token,
        )

    def claim_token(self, claim_id: str) -> str:
        """Return this worker's claim capability, never another claim's."""
        if self.claim_id == claim_id and self.claim_lease_token:
            return self.claim_lease_token
        local = current_claim.get()
        if local is not None and local.claim_id == claim_id:
            return local.token
        raise WorkLeaseLost("The claim worker has no matching capability")

    def _dispatch_body(self, run_id: str, body: JsonObject) -> JsonObject:
        if self.owner is None:
            return body
        if self.owner.kind != "dispatch" or self.owner.work_id != run_id:
            raise WorkLeaseLost("The dispatch owner does not match the run")
        return {**body, "lease_token": self.owner.lease_token}

    def heartbeat_work(self, owner: WorkOwner) -> None:
        """Renew a global work lease."""
        self._request("POST", "/api/work/heartbeat", owner.body(), timeout=10)

    def release_work(self, owner: WorkOwner) -> None:
        """Release a completed global work lease."""
        self._request("POST", "/api/work/release", owner.body(), timeout=10)

    def fail_work(self, owner: WorkOwner, reason: str) -> None:
        """Stop and release only this owner's failed work."""
        self._request(
            "POST", "/api/work/fail", {**owner.body(), "reason": reason}, timeout=10
        )

    def list_claims(self) -> list[JsonObject]:
        """List the claims queue."""
        return self._request("GET", "/api/claims")

    def get_claim(self, claim_id: str) -> JsonObject:
        """Return a claim in full."""
        return self._request("GET", f"/api/claims/{claim_id}")

    def take_sent_back_claim(self, claim_id: str, token: str) -> JsonObject:
        """Atomically lease a sent-back claim or reclaim a stale lease."""
        return self._request("POST", f"/api/claims/{claim_id}/take", {"token": token})

    def take_signed_off_claim(self, claim_id: str) -> JsonObject:
        """Take a paid claim's saved graph for independent resume."""
        return self._request("POST", f"/api/claims/{claim_id}/resume-lease")

    def heartbeat_claim(self, claim_id: str, token: str) -> None:
        """Renew a sent-back claim's lease."""
        self._request("POST", f"/api/claims/{claim_id}/heartbeat", {"token": token})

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
                "claim_lease_token": self.claim_token(claim_id),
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
        if self.owner is not None:
            self._dispatch_body(run_id, {})
            return self._request(
                "POST", f"/api/runs/{run_id}/agent-pause", self.owner.body()
            )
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
        body = self._dispatch_body(run_id, {})
        if self.owner is not None:
            body = self.owner.body()
        self._request("POST", f"/api/runs/{run_id}/claims/{claim_id}/start", body)

    def complete_run_claim(self, run_id: str, claim_id: str, summary: str) -> None:
        """Mark one claim in a queue run as done."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/claims/{claim_id}/complete",
            self._dispatch_body(run_id, {"summary": summary}),
        )

    def retry_run_claim(self, run_id: str, claim_id: str, reason: str) -> None:
        """Schedule one failed queue-run claim for retry."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/claims/{claim_id}/retry",
            self._dispatch_body(run_id, {"reason": reason}),
        )

    def leave_claim_for_handler(self, run_id: str, claim_id: str, reason: str) -> None:
        """Stop automatic work on a run claim."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/claims/{claim_id}/left-for-handler",
            self._dispatch_body(run_id, {"reason": reason}),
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
            self._dispatch_body(
                run_id,
                {
                    "claim_id": claim_id,
                    "source": "coordinator",
                    "kind": kind,
                    "message": message,
                },
            ),
        )

    def complete_queue_run(self, run_id: str, summary: str) -> None:
        """Finish a queue run with a handler-facing summary."""
        self._request(
            "POST",
            f"/api/runs/{run_id}/complete",
            self._dispatch_body(run_id, {"summary": summary}),
        )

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
        return self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/start",
            self.owner.body() if self.owner else {},
        )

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
            {**result, **self.owner.body()} if self.owner is not None else result,
        )

    def stop_evaluation(self, evaluation_id: str, reason: str) -> JsonObject:
        """Mark an evaluation stopped before it finished."""
        if self.owner is None or self.owner.kind not in {"evaluation", "round"}:
            raise WorkLeaseLost("An evaluation owner is required to stop work")
        return self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/agent-stop",
            {"reason": reason, **self.owner.body()},
        )

    def complete_evaluation(self, evaluation_id: str) -> JsonObject:
        """Calculate and persist scoreboard metrics."""
        return self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/complete",
            self.owner.body() if self.owner else {},
        )

    def start_claim(self, claim_id: str) -> JsonObject:
        """Mark a claim in progress."""
        if self.owner is None:
            raise WorkLeaseLost("A global work owner is required to start a claim")
        return self._request("POST", f"/api/claims/{claim_id}/start", self.owner.body())

    def start_direct_claim(self, claim_id: str) -> JsonObject:
        """Start a waiting claim as independently leased work."""
        return self._request("POST", f"/api/claims/{claim_id}/start-direct")

    def heartbeat_claim_capability(self, claim_id: str, token: str) -> None:
        """Renew a backend-issued claim capability."""
        self._request(
            "POST", f"/api/claims/{claim_id}/work-heartbeat", {"token": token}
        )

    def release_claim_capability(self, claim_id: str, token: str) -> None:
        """Release only this worker's claim capability."""
        self._request("POST", f"/api/claims/{claim_id}/work-release", {"token": token})

    def mark_claim_error(self, claim_id: str, reason: str) -> JsonObject:
        """Record a model or inference-provider failure."""
        return self._request(
            "POST",
            f"/api/claims/{claim_id}/error",
            {"reason": reason, "claim_lease_token": self.claim_token(claim_id)},
        )

    def record_recovery(
        self, claim_id: str, status: str, checkpoint_at: str
    ) -> JsonObject:
        """Record the latest durable graph checkpoint state."""
        return self._request(
            "POST",
            f"/api/claims/{claim_id}/recovery",
            {
                "status": status,
                "checkpoint_at": checkpoint_at,
                "claim_lease_token": self.claim_token(claim_id),
            },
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
            "claim_lease_token": self.claim_token(claim_id),
        }
        return self._request("POST", f"/api/claims/{claim_id}/decision", body)

    def record_event(self, claim_id: str, kind: str, message: str) -> JsonObject:
        """Log one step on a claim."""
        body = {
            "kind": kind,
            "message": message,
            "claim_lease_token": self.claim_token(claim_id),
        }
        return self._request("POST", f"/api/claims/{claim_id}/events", body)

    def record_claim_source(self, claim_id: str, lookup: JsonObject) -> JsonObject:
        """Log one lookup, with the file, system, owner and review date it came from."""
        return self._request(
            "POST",
            f"/api/claims/{claim_id}/sources",
            {**lookup, "claim_lease_token": self.claim_token(claim_id)},
        )

    def hold_payment(self, claim_id: str, reason: str) -> JsonObject:
        """Hold an approved payment for a handler because the Gateway refused it."""
        return self._request(
            "POST",
            f"/api/claims/{claim_id}/gateway-hold",
            {"reason": reason, "claim_lease_token": self.claim_token(claim_id)},
        )

    def memory_tasks(self) -> list[JsonObject]:
        """List the pending customer-memory writes."""
        return self._request("GET", "/api/memory-tasks")

    def current_memory_task(self, claim_id: str) -> JsonObject | None:
        """Read the authoritative published memory generation."""
        return self._request("GET", f"/api/memory-tasks/current/{claim_id}")

    def queue_item_memory(self, claim_id: str, fingerprint: str) -> JsonObject | None:
        """Queue this screened claim's item snapshot."""
        return self._request(
            "POST",
            f"/api/item-memory-tasks/{claim_id}/queue",
            {
                "fingerprint": fingerprint,
                "claim_lease_token": self.claim_token(claim_id),
            },
        )

    def item_memory_tasks(self) -> list[JsonObject]:
        """List the pending item-memory snapshots."""
        return self._request("GET", "/api/item-memory-tasks")

    def acquire_memory_publisher(
        self,
        claim_id: str,
        kind: Literal["summary", "items"],
        publisher_id: str,
        revision: int | None = None,
    ) -> str:
        """Fence a storage write against a concurrent reset cleanup."""
        response = self._request(
            "POST",
            "/api/memory-publishers/lease",
            {
                "claim_id": claim_id,
                "kind": kind,
                "publisher_id": publisher_id,
                "revision": revision,
            },
        )
        return str(response["token"])

    def release_memory_publisher(
        self,
        claim_id: str,
        kind: Literal["summary", "items"],
        publisher_id: str,
        token: str,
        revision: int | None = None,
    ) -> None:
        """Release a memory publisher lease after its storage calls have stopped."""
        self._request(
            "POST",
            "/api/memory-publishers/release",
            {
                "claim_id": claim_id,
                "kind": kind,
                "publisher_id": publisher_id,
                "revision": revision,
                "token": token,
            },
            timeout=30,
        )

    def renew_memory_publisher(
        self,
        claim_id: str,
        kind: Literal["summary", "items"],
        publisher_id: str,
        token: str,
        revision: int | None = None,
    ) -> None:
        """Renew a memory publisher immediately before each external write."""
        self._request(
            "POST",
            "/api/memory-publishers/heartbeat",
            {
                "claim_id": claim_id,
                "kind": kind,
                "publisher_id": publisher_id,
                "revision": revision,
                "token": token,
            },
            timeout=30,
        )

    def memory_cleanup_tasks(self) -> list[JsonObject]:
        """List pending reset cleanup work."""
        return self._request("GET", "/api/memory-cleanups")

    def claim_memory_cleanup(self, cleanup_id: str) -> str:
        """Lease one reset cleanup task."""
        response = self._request("POST", f"/api/memory-cleanups/{cleanup_id}/lease")
        return str(response["token"])

    def finish_memory_cleanup(
        self, cleanup_id: str, token: str, error: str | None = None
    ) -> None:
        """Complete cleanup or leave it pending with a safe failure label."""
        path = f"/api/memory-cleanups/{cleanup_id}/{'failed' if error else 'done'}"
        body = {"token": token, "error": error} if error else {"token": token}
        self._request("POST", path, body)

    def current_item_memory_task(self, claim_id: str) -> JsonObject | None:
        """Read the authoritative published item revision."""
        return self._request("GET", f"/api/item-memory-tasks/current/{claim_id}")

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
            "POST",
            f"/api/claims/{claim_id}/payment",
            {"amount": amount, "claim_lease_token": self.claim_token(claim_id)},
        )

    def _request(  # noqa: ANN401
        self,
        method: str,
        path: str,
        body: JsonObject | None = None,
        *,
        timeout: float = 720,
    ) -> Any:
        if self.check_work is not None:
            self.check_work()
        headers = {"X-API-Key": os.getenv("UNDERCOVER_API_KEY", "")}
        response = self._client.request(
            method, path, json=body, headers=headers, timeout=timeout
        )
        if CLIENT_ERROR <= response.status_code < SERVER_ERROR:
            if response.status_code == 409 and self.verify_work is not None:  # noqa: PLR2004
                self.verify_work()
            raise BackendError(response.status_code, str(response.json()["detail"]))
        response.raise_for_status()
        return response.json()

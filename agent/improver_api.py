"""The improver's own backend client.

It is separate from the claim agent's client on purpose: the claim agent must
never be able to reach scores, evaluations or the improver's operations.
"""

import os
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

from agent.api import (
    CLIENT_ERROR,
    BackendError,
    WorkLeaseLost,
    WorkOwner,
)

JsonObject = dict[str, Any]


class ImproverApi:
    """Typed calls to the backend's improvement operations."""

    def __init__(
        self,
        client: httpx.Client,
        owner: WorkOwner | None = None,
        check_work: Callable[[], None] | None = None,
        verify_work: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self.owner = owner
        self.check_work = check_work
        self.verify_work = verify_work

    def _owned(self, body: JsonObject) -> JsonObject:
        return {**body, "lease_token": self.owner.lease_token} if self.owner else body

    def get_round(self, round_id: str) -> JsonObject:
        """Read a round's durable state."""
        return self._request("GET", f"/api/improvement/rounds/{quote(round_id)}")

    def get_settings(self) -> JsonObject:
        """Read the objectives, tolerances, budget and allowed models."""
        return self._request("GET", "/api/settings")

    def get_run_configuration(self, version: int | None) -> JsonObject:
        """Read one version, or the current one."""
        path = "current" if version is None else str(version)
        return self._request("GET", f"/api/configuration/{path}/run")

    def get_recipe(self, version: int) -> JsonObject:
        """Read one improver recipe version."""
        recipes: list[JsonObject] = self._request("GET", "/api/recipes")
        return next(item for item in recipes if item["version"] == version)

    def open_rounds(self) -> list[JsonObject]:
        """Read the rounds that are not finished or stopped."""
        rounds: list[JsonObject] = self._request("GET", "/api/improvement/rounds")
        return [
            r for r in rounds if r["status"] not in {"finished", "stopped", "error"}
        ]

    def all_rounds(self) -> list[JsonObject]:
        """Read every round, newest first."""
        return self._request("GET", "/api/improvement/rounds")

    def stop_evaluation(self, evaluation_id: str, reason: str) -> JsonObject:
        """Mark an evaluation stopped."""
        if self.owner is None or self.owner.kind != "round":
            raise WorkLeaseLost("Round ownership is required to stop this evaluation")
        return self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/agent-stop",
            {"reason": reason, **self.owner.body()},
        )

    def round_evaluations(self, round_id: str) -> list[JsonObject]:
        """Read the evaluations that belong to a round."""
        evaluations: list[JsonObject] = self._request("GET", "/api/evaluations")
        return [item for item in evaluations if item.get("round_id") == round_id]

    def proposals(self, round_id: str) -> list[JsonObject]:
        """Read a round's proposals, newest first."""
        return self._request(
            "GET", f"/api/improvement/rounds/{quote(round_id)}/proposals"
        )

    def propose_configuration(self, round_id: str, body: JsonObject) -> JsonObject:
        """Submit a configuration proposal for handler approval."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/proposals/configuration",
            self._owned(body),
        )

    def propose_recipe(self, round_id: str, body: JsonObject) -> JsonObject:
        """Submit a recipe proposal for handler approval."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/proposals/recipe",
            self._owned(body),
        )

    def create_evaluation(
        self, round_id: str, set_label: str, tiny: bool, concurrency: int, version: int
    ) -> JsonObject:
        """Create an evaluation for the round; the backend checks the budget."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/evaluations",
            self._owned(
                {
                    "set_label": set_label,
                    "tiny": tiny,
                    "concurrency": concurrency,
                    "configuration_version": version,
                }
            ),
        )

    def start_evaluation(self, evaluation_id: str) -> JsonObject:
        """Mark an evaluation as running."""
        return self._request(
            "POST",
            f"/api/evaluations/{evaluation_id}/start",
            self.owner.body() if self.owner else {},
        )

    def set_progress(self, round_id: str, progress: str) -> JsonObject:
        """Say what the round is doing."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/progress",
            self._owned({"progress": progress}),
        )

    def set_cost(self, round_id: str, cost: float) -> JsonObject:
        """Record the improver's own model cost so far."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/cost",
            self._owned({"cost": cost}),
        )

    def conclude(self, round_id: str) -> JsonObject:
        """Apply the keep-or-roll-back rule."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/conclude",
            self.owner.body() if self.owner else {},
        )

    def finish(self, round_id: str) -> JsonObject:
        """Close the round."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/finish",
            self.owner.body() if self.owner else {},
        )

    def fail(self, round_id: str, reason: str) -> JsonObject:
        """Record an unexpected improver failure."""
        return self._request(
            "POST",
            f"/api/improvement/rounds/{quote(round_id)}/fail",
            self._owned({"reason": reason}),
        )

    def activate_review(self, proposal_id: str) -> JsonObject:
        """Apply a saved review for the round that this worker owns."""
        if self.owner is None or self.owner.kind != "round":
            raise RuntimeError("Round ownership is required to activate a review.")
        return self._request(
            "POST",
            f"/api/improvement/proposals/{quote(proposal_id)}/activate-review",
            self.owner.body(),
        )

    def record_decision(
        self, proposal_id: str, handler_id: str, approved: bool, reason: str
    ) -> JsonObject:
        """Record the handler's decision on a proposal."""
        return self._request(
            "POST",
            f"/api/improvement/proposals/{quote(proposal_id)}/record-decision",
            {"handler_id": handler_id, "approved": approved, "reason": reason},
        )

    def _request(self, method: str, path: str, body: JsonObject | None = None) -> Any:  # noqa: ANN401
        if self.check_work is not None:
            self.check_work()
        headers = {"X-API-Key": os.getenv("UNDERCOVER_API_KEY", "")}
        response = self._client.request(method, path, json=body, headers=headers)
        if response.status_code >= CLIENT_ERROR:
            if response.status_code == 409 and self.verify_work:  # noqa: PLR2004
                self.verify_work()
            raise BackendError(
                response.status_code,
                self._error_context(method, path, response),
            )
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _error_context(method: str, path: str, response: httpx.Response) -> str:
        """Describe an error response without propagating its untrusted body."""
        try:
            body = response.json()
        except ValueError:
            body_description = "non-JSON error body"
        else:
            body_description = (
                "JSON error detail"
                if isinstance(body, dict) and isinstance(body.get("detail"), str)
                else "JSON body without a string detail"
            )
        return (
            f"{method} {path} returned HTTP {response.status_code} ({body_description})"
        )

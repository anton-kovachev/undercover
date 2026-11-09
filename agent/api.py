"""The agent's only way to reach claims, policies and its instructions."""

import os
from typing import Any

import httpx

DEFAULT_BACKEND_URL = "http://localhost:8000"
REQUEST_TIMEOUT_SECONDS = 30
CLIENT_ERROR = 400
SERVER_ERROR = 500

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

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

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

    def get_instructions(self) -> str:
        """Return the agent's instructions."""
        return self._request("GET", "/api/instructions")["text"]

    def get_approval_limit(self) -> float:
        """Return the payout above which a handler must sign off."""
        return self._request("GET", "/api/approval-limit")["limit"]

    def start_claim(self, claim_id: str) -> JsonObject:
        """Mark a claim in progress."""
        return self._request("POST", f"/api/claims/{claim_id}/start")

    def record_decision(
        self,
        claim_id: str,
        decision: str,
        payout: float,
        reason: str,
        policy_section: str,
    ) -> JsonObject:
        """Record the decision on a claim."""
        body = {
            "decision": decision,
            "payout": payout,
            "reason": reason,
            "policy_section": policy_section,
        }
        return self._request("POST", f"/api/claims/{claim_id}/decision", body)

    def record_event(self, claim_id: str, kind: str, message: str) -> JsonObject:
        """Log one step on a claim."""
        body = {"kind": kind, "message": message}
        return self._request("POST", f"/api/claims/{claim_id}/events", body)

    def pay_claim(self, claim_id: str, amount: float) -> JsonObject:
        """Pay a claim."""
        return self._request(
            "POST", f"/api/claims/{claim_id}/payment", {"amount": amount}
        )

    def _request(self, method: str, path: str, body: JsonObject | None = None) -> Any:  # noqa: ANN401
        response = self._client.request(method, path, json=body)
        if CLIENT_ERROR <= response.status_code < SERVER_ERROR:
            raise BackendError(response.status_code, str(response.json()["detail"]))
        response.raise_for_status()
        return response.json()

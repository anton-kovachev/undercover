"""The Copilot's handler-bearer-only client for the UnderCover app."""

import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from backend.copilot import CopilotHandlerIdentity
from backend.observability import log_event

DEFAULT_APP_URL = "http://127.0.0.1:8000"
REQUEST_TIMEOUT_SECONDS = 180
MAX_ERROR_LENGTH = 1000
SERVER_ERROR = 500
MINIMUM_API_PATH_SEGMENTS = 3
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(openrouter_api_key|undercover_api_key|database_url|access_token|"
    r"refresh_token|api[_-]?key|authorization|token)\s*[:=]\s*[^\s,;&]+"
)

JsonObject = dict[str, Any]
logger = logging.getLogger(__name__)


class CopilotApiError(Exception):
    """A safe, non-secret app refusal or failure."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class CopilotApi:
    """Typed-enough app requests that never attach the agent API key."""

    def __init__(
        self, client: httpx.Client | None = None, *, trace_id: str | None = None
    ) -> None:
        self._client = client or httpx.Client(
            base_url=os.getenv(
                "UNDERCOVER_API",
                os.getenv("BACKEND_URL", DEFAULT_APP_URL),
            ),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        self._trace_id = (
            trace_id if trace_id and re.fullmatch(r"[a-f0-9]{32}", trace_id) else None
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def request(
        self,
        method: str,
        path: str,
        bearer_token: str,
        *,
        body: JsonObject | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Make one app request with only this handler's bearer credential."""
        started = time.monotonic()
        try:
            request = self._client.build_request(
                method,
                path,
                json=body,
                params=params,
                headers={"Authorization": f"Bearer {bearer_token}"},
            )
            request.headers.pop("x-api-key", None)
            if self._trace_id is not None:
                request.headers["X-Copilot-Trace-ID"] = self._trace_id
            response = self._client.send(request)
        except httpx.RequestError as error:
            log_event(
                logger,
                logging.WARNING,
                "copilot_app_request_failed",
                trace_id=self._trace_id,
                method=method.upper(),
                endpoint_group=_endpoint_group(path),
                status_code=None,
                duration_seconds=max(0.0, time.monotonic() - started),
                exception_type=type(error).__name__,
            )
            raise CopilotApiError(
                503, "The UnderCover app could not be reached."
            ) from None
        log_event(
            logger,
            logging.WARNING if response.is_error else logging.INFO,
            "copilot_app_request",
            trace_id=self._trace_id,
            method=method.upper(),
            endpoint_group=_endpoint_group(path),
            status_code=response.status_code,
            duration_seconds=max(0.0, time.monotonic() - started),
        )
        if response.is_error:
            detail = (
                "The app could not complete this operation."
                if response.status_code >= SERVER_ERROR
                else _safe_detail(response)
            )
            raise CopilotApiError(response.status_code, detail)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise CopilotApiError(
                502, "The UnderCover app returned an unreadable response."
            ) from None

    def validate_identity(self, bearer_token: str) -> CopilotHandlerIdentity:
        """Ask the app to verify the bearer and return its handler permissions."""
        result = self.request("GET", "/api/copilot/identity", bearer_token)
        try:
            return CopilotHandlerIdentity.model_validate(result)
        except ValidationError:
            raise CopilotApiError(
                502, "The app returned an invalid handler identity."
            ) from None

    def list_claims(self, bearer_token: str) -> Any:
        return self.request("GET", "/api/claims", bearer_token)

    def get_claim(self, bearer_token: str, claim_id: str) -> Any:
        return self.request(
            "GET", f"/api/claims/{quote(claim_id, safe='')}", bearer_token
        )

    def claim_customer_identity(self, bearer_token: str, claim_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/claims/{quote(claim_id, safe='')}/customer-identity",
            bearer_token,
        )

    def get_policy(self, bearer_token: str, policy_id: str) -> Any:
        return self.request(
            "GET", f"/api/policies/{quote(policy_id, safe='')}", bearer_token
        )

    def get_customer(self, bearer_token: str, query: str) -> Any:
        return self.request(
            "GET", "/api/copilot/customers", bearer_token, params={"query": query}
        )

    def latest_dispatch(self, bearer_token: str) -> Any:
        return self.request("GET", "/api/copilot/dispatches/latest", bearer_token)

    def dispatch_work(self, bearer_token: str, run_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/copilot/dispatches/{quote(run_id, safe='')}/work",
            bearer_token,
        )

    def evaluations(self, bearer_token: str) -> Any:
        return self.request("GET", "/api/copilot/evaluations", bearer_token)

    def evaluation_work(self, bearer_token: str, evaluation_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/copilot/evaluations/{quote(evaluation_id, safe='')}/work",
            bearer_token,
        )

    def success_criteria(self, bearer_token: str, evaluation_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/copilot/success-criteria/{quote(evaluation_id, safe='')}",
            bearer_token,
        )

    def settings(self, bearer_token: str) -> Any:
        return self.request("GET", "/api/copilot/settings", bearer_token)

    def compliance_counts(self, bearer_token: str) -> Any:
        return self.request("GET", "/api/copilot/compliance/over-limit", bearer_token)

    def sign_off_eligibility(self, bearer_token: str, claim_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/copilot/claims/{quote(claim_id, safe='')}/sign-off-eligibility",
            bearer_token,
        )

    def create_confirmation(
        self,
        bearer_token: str,
        conversation_id: str,
        turn_id: str,
        claim_id: str,
    ) -> Any:
        """Create or restore a backend-authoritative confirmation card."""
        return self.request(
            "POST",
            f"/api/copilot/conversations/{quote(conversation_id, safe='')}"
            f"/turns/{quote(turn_id, safe='')}/confirmations",
            bearer_token,
            body={"claim_id": claim_id},
        )

    def start_dispatch(self, bearer_token: str, concurrency: int) -> Any:
        return self.request(
            "POST",
            "/api/dispatches",
            bearer_token,
            body={"concurrency": concurrency},
        )

    def start_evaluation(
        self,
        bearer_token: str,
        set_label: str,
        tiny: bool,
        concurrency: int,
    ) -> Any:
        return self.request(
            "POST",
            "/api/evaluations/run",
            bearer_token,
            body={
                "set_label": set_label,
                "tiny": tiny,
                "concurrency": concurrency,
            },
        )

    def send_back(
        self, bearer_token: str, claim_id: str, handler_id: str, note: str
    ) -> Any:
        return self.request(
            "POST",
            f"/api/claims/{quote(claim_id, safe='')}/reject-sign-off",
            bearer_token,
            body={"handler_id": handler_id, "note": note},
        )

    def save_step(
        self, bearer_token: str, conversation_id: str, turn_id: str, step: JsonObject
    ) -> Any:
        return self.request(
            "POST",
            f"/api/copilot/conversations/{quote(conversation_id, safe='')}"
            f"/turns/{quote(turn_id, safe='')}/steps",
            bearer_token,
            body=step,
        )

    def list_steps(self, bearer_token: str, conversation_id: str, turn_id: str) -> Any:
        return self.request(
            "GET",
            f"/api/copilot/conversations/{quote(conversation_id, safe='')}"
            f"/turns/{quote(turn_id, safe='')}/steps",
            bearer_token,
        )

    def finish_turn(
        self,
        bearer_token: str,
        conversation_id: str,
        turn_id: str,
        completion: JsonObject,
    ) -> Any:
        return self.request(
            "POST",
            f"/api/copilot/conversations/{quote(conversation_id, safe='')}"
            f"/turns/{quote(turn_id, safe='')}/finish",
            bearer_token,
            body=completion,
        )

    def answer_confirmation(
        self,
        bearer_token: str,
        conversation_id: str,
        confirmation_id: str,
        accepted: bool,
    ) -> Any:
        """Submit one handler's answer to an existing confirmation."""
        return self.request(
            "POST",
            f"/api/copilot/conversations/{quote(conversation_id, safe='')}"
            f"/confirmations/{quote(confirmation_id, safe='')}",
            bearer_token,
            body={"accepted": accepted},
        )


def _safe_detail(response: httpx.Response) -> str:
    """Keep backend refusal details while excluding raw bodies and credentials."""
    try:
        detail = response.json().get("detail", "The app refused this operation.")
    except (ValueError, AttributeError):
        detail = "The app refused this operation."
    if not isinstance(detail, str):
        detail = "The app refused this operation."
    detail = detail.replace("\r", " ").replace("\n", " ")
    lowered = detail.casefold()
    if "bearer " in lowered:
        return "The app refused this operation."
    detail = SECRET_ASSIGNMENT.sub(r"\1=[redacted]", detail)
    return detail[:MAX_ERROR_LENGTH]


def _endpoint_group(path: str) -> str:
    """Return a static API group without logging identifiers or query values."""
    segments = path.split("/")
    if len(segments) >= MINIMUM_API_PATH_SEGMENTS and segments[1] == "api":
        return segments[2]
    return "other"

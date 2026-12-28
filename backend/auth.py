"""Authentication and handler authorization for dashboard actions."""

import logging
import re
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request
from jwt import PyJWKClient

from backend.models import Handler
from backend.observability import log_event
from backend.reference import HandlerRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuthenticatedHandler:
    """The handler resolved from the current access token."""

    handler: Handler
    token_subject: str


def get_current_handler(
    request: Request,
    handlers: HandlerRepository,
) -> AuthenticatedHandler | None:
    """Resolve the signed-in handler when authentication is enabled."""
    settings = request.app.state.settings
    if not settings.auth_enabled:
        return None
    authorization = request.headers.get("authorization")
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(401, "A signed-in handler is required")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "A signed-in handler is required")
    try:
        claims = _decode_token(token, settings.supabase_url, settings.auth_jwt_secret)
    except HTTPException as error:
        _log_copilot_auth_failure(request, error)
        raise
    email = claims.get("email")
    if not isinstance(email, str) or not email:
        raise HTTPException(401, "The access token has no handler email")
    handler = handlers.get_by_email(email)
    if handler is None:
        raise HTTPException(403, "The signed-in email is not a registered handler")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(401, "The access token has no subject")
    return AuthenticatedHandler(handler=handler, token_subject=subject)


def require_handler(
    current: AuthenticatedHandler | None,
) -> AuthenticatedHandler | None:
    """Require a handler for an action when authentication is enabled."""
    if current is None:
        return None
    return current


def _decode_token(token: str, supabase_url: str, jwt_secret: str) -> dict[str, object]:
    """Verify a Supabase JWT or a test token."""
    try:
        if jwt_secret:
            return dict(
                jwt.decode(
                    token,
                    jwt_secret,
                    algorithms=["HS256"],
                    audience="authenticated",
                )
            )
        if not supabase_url:
            raise HTTPException(503, "Supabase authentication is not configured")
        key = _jwks_client(f"{supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json")
        signing_key = key.get_signing_key_from_jwt(token)
        return dict(
            jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "ES256"],
                audience="authenticated",
            )
        )
    except HTTPException:
        raise
    except (jwt.PyJWTError, ValueError) as error:
        raise HTTPException(401, "The access token is invalid") from error


def _log_copilot_auth_failure(request: Request, error: HTTPException) -> None:
    if not request.url.path.startswith("/api/copilot/"):
        return
    route = getattr(request.scope.get("route"), "path", "/api/copilot")
    trace_id = request.headers.get("x-copilot-trace-id")
    request_id = request.headers.get("x-request-id")
    if not isinstance(trace_id, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", trace_id):
        trace_id = None
    if not isinstance(request_id, str) or not re.fullmatch(
        r"[a-fA-F0-9-]{36}", request_id
    ):
        request_id = None
    log_event(
        logger,
        logging.WARNING,
        "copilot_auth_rejected",
        source=(
            "copilot_worker" if trace_id else "dashboard" if request_id else "unknown"
        ),
        route=route if isinstance(route, str) else "/api/copilot",
        trace_id=trace_id,
        request_id=request_id,
        status_code=error.status_code,
        reason=_jwt_failure_category(error.__cause__),
    )


def _jwt_failure_category(error: BaseException | None) -> str:
    if isinstance(error, jwt.ExpiredSignatureError):
        return "expired"
    if isinstance(error, jwt.InvalidSignatureError):
        return "invalid_signature"
    if isinstance(error, jwt.InvalidAudienceError):
        return "invalid_audience"
    if isinstance(error, jwt.InvalidIssuerError):
        return "invalid_issuer"
    if isinstance(error, jwt.DecodeError):
        return "malformed"
    return "invalid_token"


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    """Cache the Supabase public-key client by endpoint."""
    return PyJWKClient(url)

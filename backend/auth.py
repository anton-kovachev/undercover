"""Authentication and handler authorization for dashboard actions."""

from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request
from jwt import PyJWKClient

from backend.models import Handler
from backend.reference import HandlerRepository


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
    claims = _decode_token(token, settings.supabase_url, settings.auth_jwt_secret)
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


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    """Cache the Supabase public-key client by endpoint."""
    return PyJWKClient(url)

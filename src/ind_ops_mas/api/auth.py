"""Lightweight session authentication and RBAC authorization helpers for FastAPI."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.db.models import User, UserSession
from ind_ops_mas.security import (
    UserRole,
    generate_session_token,
    hash_session_token,
)


@dataclass(frozen=True)
class AuthContext:
    """Resolved authentication context attached to an API request."""

    user: User | None
    token_hash: str | None
    authenticated: bool
    auth_required: bool


def extract_bearer_token(request: Request) -> str | None:
    """Extract a Bearer token from the ``Authorization`` header.

    Returns ``None`` when no ``Authorization`` header is present.
    Raises ``401 UNAUTHORIZED`` if the header is present but malformed.
    """
    auth_header = request.headers.get("authorization")
    if auth_header is None or not auth_header.strip():
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise ApiServiceError(
            401,
            "UNAUTHORIZED",
            "Malformed Authorization header; expected 'Bearer <token>'.",
        )
    return parts[1].strip()


def extract_device_token(request: Request) -> str | None:
    """Extract device ingest token from ``X-Device-Token`` or ``Authorization: Bearer``."""
    header_token = request.headers.get("x-device-token")
    if header_token is not None and header_token.strip():
        return header_token.strip()
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.strip():
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return None


def resolve_auth_context(
    request: Request,
    *,
    required_roles: tuple[UserRole, ...] | None = None,
) -> AuthContext:
    """Authenticate Bearer sessions and enforce role-based access control.

    Security invariants:
    - Whenever an ``Authorization`` header is present, the session token MUST be
      strictly validated and RBAC MUST be enforced regardless of ``auth_required``.
    - When ``auth_required=True`` and no ``Authorization`` header is sent, raises ``401``.
    - When ``auth_required=False`` and no ``Authorization`` header is sent, allows
      anonymous compatibility access for legacy headless callers.
    """
    runtime: ApiRuntime = request.app.state.runtime
    raw_token = extract_bearer_token(request)

    if raw_token is not None:
        token_hash = hash_session_token(raw_token)
        now = utc_now()
        with runtime.session_factory() as session:
            row = session.execute(
                select(UserSession, User)
                .join(User, UserSession.user_id == User.user_id)
                .where(UserSession.token_hash == token_hash)
            ).first()
            if row is None:
                raise ApiServiceError(
                    401,
                    "UNAUTHORIZED",
                    "Invalid or expired session token.",
                )
            user_session, user = row
            if user_session.revoked or user_session.expires_at <= now:
                raise ApiServiceError(
                    401,
                    "UNAUTHORIZED",
                    "Session token has expired or been revoked.",
                )
            if not user.is_active:
                raise ApiServiceError(
                    401,
                    "UNAUTHORIZED",
                    "User account is disabled.",
                )

        user_role = UserRole(user.role)
        if required_roles is not None and user_role not in required_roles:
            raise ApiServiceError(
                403,
                "FORBIDDEN",
                f"Role '{user_role.value}' does not have permission for this operation.",
                detail={
                    "role": user_role.value,
                    "required_roles": [r.value for r in required_roles],
                },
            )
        return AuthContext(
            user=user,
            token_hash=token_hash,
            authenticated=True,
            auth_required=runtime.settings.auth_required,
        )

    if runtime.settings.auth_required:
        raise ApiServiceError(
            401,
            "UNAUTHORIZED",
            "Authentication required. Please log in to obtain a Bearer token.",
            detail={"auth_required": True},
        )

    return AuthContext(
        user=None,
        token_hash=None,
        authenticated=False,
        auth_required=False,
    )


def create_user_session(
    session: Session,
    user: User,
    *,
    ttl_hours: float = 24.0,
) -> tuple[str, UserSession]:
    """Generate a fresh session token, persist only its SHA-256 hash, and return raw token."""
    raw_token = generate_session_token()
    now = utc_now()
    expires_at = now + timedelta(hours=ttl_hours)
    sess_row = UserSession(
        token_hash=hash_session_token(raw_token),
        user_id=user.user_id,
        created_at=now,
        expires_at=expires_at,
        revoked=False,
    )
    session.add(sess_row)
    session.flush()
    return raw_token, sess_row


__all__ = [
    "AuthContext",
    "create_user_session",
    "extract_bearer_token",
    "extract_device_token",
    "resolve_auth_context",
]

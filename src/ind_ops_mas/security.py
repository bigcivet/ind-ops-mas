"""Zero-dependency cryptographic helpers for password hashing, session tokens, and RBAC."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from enum import Enum
from typing import Final

_SCRYPT_N: Final[int] = 16384
_SCRYPT_R: Final[int] = 8
_SCRYPT_P: Final[int] = 1
_SCRYPT_DKLEN: Final[int] = 32
_SALT_BYTES: Final[int] = 16


class UserRole(str, Enum):
    """Supported RBAC user roles."""

    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


ROLE_PERMISSIONS: Final[dict[UserRole, tuple[str, ...]]] = {
    UserRole.VIEWER: (
        "monitoring:read",
        "agents:read",
        "approvals:read",
        "mcp:read",
        "ingest:read",
        "knowledge:read",
    ),
    UserRole.OPERATOR: (
        "monitoring:read",
        "agents:read",
        "approvals:read",
        "mcp:read",
        "ingest:read",
        "knowledge:read",
        "knowledge:write",
        "agents:run",
        "approvals:decide",
        "lines:write",
        "devices:write",
        "devices:credentials",
    ),
    UserRole.ADMIN: (
        "monitoring:read",
        "agents:read",
        "approvals:read",
        "mcp:read",
        "ingest:read",
        "knowledge:read",
        "knowledge:write",
        "knowledge:delete",
        "agents:run",
        "approvals:decide",
        "lines:write",
        "lines:delete",
        "devices:write",
        "devices:delete",
        "devices:credentials",
        "mcp:toggle",
        "users:manage",
    ),
}


def permissions_for_role(role: UserRole | str) -> list[str]:
    """Return the ordered list of permission identifiers granted to ``role``."""
    resolved = role if isinstance(role, UserRole) else UserRole(str(role))
    return list(ROLE_PERMISSIONS[resolved])


def generate_ingest_token() -> str:
    """Generate a cryptographically random URL-safe device ingestion token."""
    return secrets.token_urlsafe(24)


def generate_session_token() -> str:
    """Generate a cryptographically random URL-safe user session Bearer token."""
    return secrets.token_urlsafe(32)


def hash_session_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a session token for database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """Hash a plaintext password with stdlib ``hashlib.scrypt`` and a random salt."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string.")
    salt = secrets.token_bytes(_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify ``password`` against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_dk = bytes.fromhex(parts[5])
    except (ValueError, TypeError):
        return False
    if n < 2 or r < 1 or p < 1 or not salt or not expected_dk:
        return False
    try:
        actual_dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected_dk),
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual_dk, expected_dk)


def constant_time_equals(provided: str | None, expected: str | None) -> bool:
    """Compare two secrets in constant time, rejecting empty or None values."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


__all__ = [
    "ROLE_PERMISSIONS",
    "UserRole",
    "constant_time_equals",
    "generate_ingest_token",
    "generate_session_token",
    "hash_password",
    "hash_session_token",
    "permissions_for_role",
    "verify_password",
]

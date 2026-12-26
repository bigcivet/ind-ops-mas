"""Zero-dependency cryptographic helpers, credential encryption, SSRF guardrails, and RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Final

_SCRYPT_N: Final[int] = 16384
_SCRYPT_R: Final[int] = 8
_SCRYPT_P: Final[int] = 1
_SCRYPT_DKLEN: Final[int] = 32
_SALT_BYTES: Final[int] = 16

_ENC_PREFIX: Final[str] = "enc:v1:"
_ENC_NONCE_BYTES: Final[int] = 16
_ENC_TAG_BYTES: Final[int] = 32
_BASE64_URLSAFE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+=*$")
_BEARER_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{4,}",
    flags=re.IGNORECASE,
)
_BASIC_AUTH_RE: Final[re.Pattern[str]] = re.compile(
    r"\bBasic\s+[A-Za-z0-9+/=]{4,}",
    flags=re.IGNORECASE,
)
_URL_EMBEDDED_CRED_RE: Final[re.Pattern[str]] = re.compile(
    r"(https?://[^/\s:@]+:)([^@\s/]+)(@)",
    flags=re.IGNORECASE,
)
_KV_SECRET_RE: Final[re.Pattern[str]] = re.compile(
    r"(\b(?:api_key|auth_token|ingest_token|access_token|refresh_token|password|"
    r"password_hash|secret|secret_key|token|x-device-token)\s*[:=]\s*)"
    r"(?!\[REDACTED\])([^\s,'\";&}\]]+)",
    flags=re.IGNORECASE,
)
_SK_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"\bsk-[A-Za-z0-9_-]{4,}",
    flags=re.IGNORECASE,
)
_INDOPS_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"\bindops_[A-Za-z0-9._~+/=-]{4,}",
    flags=re.IGNORECASE,
)
_KEY_FILE_LOCK = threading.Lock()

MAX_SAFE_HTTP_RESPONSE_BYTES: Final[int] = 1_048_576  # 1 MiB
MAX_SAFE_HTTP_TIMEOUT_SECONDS: Final[float] = 10.0
_MAX_SAFE_ERROR_BODY_BYTES: Final[int] = 65_536

_HEADER_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_FORBIDDEN_HEADER_NAMES: Final[frozenset[str]] = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "upgrade",
        "te",
        "trailer",
        "proxy-authorization",
    }
)
_SENSITIVE_HEADER_TOKENS: Final[tuple[str, ...]] = (
    "authorization",
    "cookie",
    "token",
    "secret",
    "password",
    "passwd",
    "api-key",
    "apikey",
    "api_key",
    "credential",
    "private-key",
    "private_key",
    "x-auth",
    "signature",
)
_HOSTNAME_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
)
_MAX_CUSTOM_PULL_HEADERS: Final[int] = 16
_MAX_CUSTOM_PULL_HEADER_VALUE_LEN: Final[int] = 2048
_BLOCKED_METADATA_HOSTS: Final[frozenset[str]] = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
    }
)
_BLOCKED_IPV4_NETWORKS: Final[tuple[ipaddress.IPv4Network, ...]] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("100.100.100.200/32"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)
_CGNAT_IPV4_NETWORK: Final[ipaddress.IPv4Network] = ipaddress.IPv4Network("100.64.0.0/10")
_BLOCKED_IPV6_NETWORKS: Final[tuple[ipaddress.IPv6Network, ...]] = (
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("100::/64"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("ff00::/8"),
    ipaddress.IPv6Network("fd00:ec2::254/128"),
)
_PRIVATE_IPV6_NETWORK: Final[ipaddress.IPv6Network] = ipaddress.IPv6Network("fc00::/7")
_IPV4_OBFUSCATED_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:0x[0-9a-f]+|0[0-7]*|[0-9]+)(?:\.(?:0x[0-9a-f]+|0[0-7]*|[0-9]+)){0,3}$",
    flags=re.IGNORECASE,
)


class SsrfValidationError(ValueError):
    """Raised when an external URL violates SSRF safety rules."""


class ResponseTooLargeError(RuntimeError):
    """Raised when an external HTTP response exceeds the maximum permitted byte size."""

    def __init__(self, message: str, *, partial: bytes = b"") -> None:
        super().__init__(message)
        self.partial = partial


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
        "workorders:read",
        "mcp:read",
        "ingest:read",
        "knowledge:read",
    ),
    UserRole.OPERATOR: (
        "monitoring:read",
        "agents:read",
        "approvals:read",
        "workorders:read",
        "workorders:execute",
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
        "workorders:read",
        "workorders:execute",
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
        "devices:thresholds",
        "devices:metrics",
        "devices:delete",
        "devices:credentials",
        "mcp:toggle",
        "mcp:manage",
        "llm:manage",
        "users:manage",
        "audit:read",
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


# ---------------------------------------------------------------------------
# Authenticated Local Credential Encryption (Zero-Dependency Encrypt-then-MAC)
# ---------------------------------------------------------------------------


def _derive_master_bytes(raw_key: str) -> bytes:
    return hashlib.sha256(f"ind-ops-mas:master-v1:{raw_key}".encode()).digest()


def resolve_master_key(
    *,
    secret_key: str | None = None,
    key_file: str | Path | None = None,
) -> bytes:
    """Resolve the 32-byte master key from explicit arg, env var, or auto-generated local file."""
    explicit = (secret_key or "").strip()
    if explicit:
        return _derive_master_bytes(explicit)

    env_key = os.environ.get("IND_OPS_SECRET_KEY", "").strip()
    if env_key:
        return _derive_master_bytes(env_key)

    resolved_path = Path(key_file) if key_file is not None else Path("data/.local_key")
    with _KEY_FILE_LOCK:
        if resolved_path.is_file():
            existing = resolved_path.read_text(encoding="utf-8").strip()
            if existing:
                return _derive_master_bytes(existing)

        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(resolved_path), flags, 0o600)
            try:
                os.write(fd, f"{generated}\n".encode())
            finally:
                os.close(fd)
        except FileExistsError:
            existing = resolved_path.read_text(encoding="utf-8").strip()
            if existing:
                return _derive_master_bytes(existing)
            resolved_path.write_text(f"{generated}\n", encoding="utf-8")
        return _derive_master_bytes(generated)


def _ctr_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    if length <= 0:
        return b""
    blocks: list[bytes] = []
    produced = 0
    counter = 0
    while produced < length:
        block = hmac.new(
            enc_key,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        blocks.append(block)
        produced += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def encrypt_secret(plaintext: str, *, master_key: bytes) -> str:
    """Encrypt a secret string using HMAC-SHA256 CTR stream + Encrypt-then-MAC authentication."""
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")
    enc_key = hmac.new(master_key, b"ind-ops-mas:enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"ind-ops-mas:mac-v1", hashlib.sha256).digest()
    nonce = secrets.token_bytes(_ENC_NONCE_BYTES)
    stream = _ctr_keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream, strict=True))
    tag = hmac.new(mac_key, b"v1:" + nonce + ciphertext, hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return f"{_ENC_PREFIX}{encoded}"


def decrypt_secret(encrypted_token: str | None, *, master_key: bytes) -> str:
    """Verify HMAC tag in constant time and decrypt a locally encrypted secret."""
    if not encrypted_token:
        return ""
    if not encrypted_token.startswith(_ENC_PREFIX):
        raise ValueError("Unsupported encrypted secret format.")
    payload_b64 = encrypted_token[len(_ENC_PREFIX) :]
    if not payload_b64 or not _BASE64_URLSAFE_RE.fullmatch(payload_b64):
        raise ValueError("Corrupted encrypted secret encoding.")
    try:
        blob = base64.urlsafe_b64decode(payload_b64.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("Corrupted encrypted secret encoding.") from exc
    if len(blob) < _ENC_NONCE_BYTES + _ENC_TAG_BYTES:
        raise ValueError("Truncated encrypted secret payload.")
    nonce = blob[:_ENC_NONCE_BYTES]
    tag = blob[-_ENC_TAG_BYTES:]
    ciphertext = blob[_ENC_NONCE_BYTES:-_ENC_TAG_BYTES]

    enc_key = hmac.new(master_key, b"ind-ops-mas:enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"ind-ops-mas:mac-v1", hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, b"v1:" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted secret authentication failed (wrong key or tampered data).")

    stream = _ctr_keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    return plaintext.decode("utf-8")


def mask_api_key(raw_key: str | None) -> str:
    """Return a safe display mask (e.g. ``sk-••••7f9a``) that never leaks secret material."""
    cleaned = (raw_key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "••••"
    if cleaned.startswith("sk-") and len(cleaned) >= 8:
        return f"sk-••••{cleaned[-4:]}"
    if len(cleaned) >= 10:
        return f"{cleaned[:2]}••••{cleaned[-4:]}"
    return f"••••{cleaned[-4:]}"


def mask_auth_token(raw_token: str | None) -> str:
    """Return a safe display mask (e.g. ``••••9a1c``) for custom MCP authentication tokens."""
    cleaned = (raw_token or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "••••"
    return f"••••{cleaned[-4:]}"


def redact_secret(text: str, *secrets_to_mask: str | None) -> str:
    """Redact explicit secret values (and URL-encoded/Bearer/sk- forms) from untrusted error text."""
    if not text:
        return ""
    sanitized = str(text)
    candidates: set[str] = set()
    for raw_secret in secrets_to_mask:
        if not raw_secret:
            continue
        cleaned = str(raw_secret).strip()
        if not cleaned:
            continue
        parts = [cleaned]
        if cleaned.lower().startswith("bearer ") and len(cleaned) > 7:
            inner = cleaned[7:].strip()
            if inner:
                parts.append(inner)
        for item in parts:
            candidates.add(item)
            quoted = urllib.parse.quote(item, safe="")
            if quoted:
                candidates.add(quoted)
            quoted_plus = urllib.parse.quote_plus(item)
            if quoted_plus:
                candidates.add(quoted_plus)

    for token in sorted(candidates, key=len, reverse=True):
        if token in sanitized:
            sanitized = sanitized.replace(token, "[REDACTED]")

    sanitized = _URL_EMBEDDED_CRED_RE.sub(r"\1[REDACTED]\3", sanitized)
    sanitized = _BEARER_TOKEN_RE.sub("[REDACTED]", sanitized)
    sanitized = _BASIC_AUTH_RE.sub("[REDACTED]", sanitized)
    sanitized = _KV_SECRET_RE.sub(r"\1[REDACTED]", sanitized)
    sanitized = _SK_KEY_RE.sub("[REDACTED]", sanitized)
    sanitized = _INDOPS_TOKEN_RE.sub("[REDACTED]", sanitized)
    return sanitized


# ---------------------------------------------------------------------------
# Strict SSRF Guardrails & Bounded No-Redirect HTTP Client
# ---------------------------------------------------------------------------


def validate_http_header_name(header_name: str) -> str:
    """Validate a custom HTTP authentication header name against CRLF and hop-by-hop abuse."""
    if not isinstance(header_name, str):
        raise ValueError(  # noqa: TRY004 - Pydantic validators expect ValueError
            "HTTP header name must be a string."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in header_name):
        raise ValueError("HTTP header name must not contain CR/LF or control characters.")
    cleaned = header_name.strip()
    if not cleaned or not _HEADER_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid auth_header_name; must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$."
        )
    if cleaned.lower() in _FORBIDDEN_HEADER_NAMES:
        raise ValueError(f"Header name '{cleaned}' is reserved and cannot be used for auth.")
    return cleaned


def is_sensitive_header_name(header_name: str) -> bool:
    """Return True when an HTTP header name may carry secrets, credentials, or session cookies."""
    lowered = (header_name or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in _SENSITIVE_HEADER_TOKENS)


def mask_header_value(raw_value: str | None) -> str:
    """Return a deterministic masked representation for sensitive HTTP header values."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "••••"
    return f"••••{cleaned[-4:]}"


def validate_custom_http_headers(
    headers: Mapping[str, Any] | None,
    *,
    max_headers: int = _MAX_CUSTOM_PULL_HEADERS,
    max_value_len: int = _MAX_CUSTOM_PULL_HEADER_VALUE_LEN,
) -> dict[str, str]:
    """Strictly validate custom outbound HTTP headers, rejecting CR/LF/control chars before strip."""
    if headers is None:
        return {}
    if not isinstance(headers, Mapping):
        raise ValueError(  # noqa: TRY004 - Pydantic validators expect ValueError
            "http_pull_headers must be a key-value object."
        )
    if len(headers) > max_headers:
        raise ValueError(f"http_pull_headers cannot exceed {max_headers} entries.")

    validated: dict[str, str] = {}
    seen_lower: set[str] = set()
    for raw_name, raw_val in headers.items():
        if not isinstance(raw_name, str) or not isinstance(raw_val, str):
            raise ValueError(  # noqa: TRY004 - Pydantic validators expect ValueError
                "HTTP header names and values must be strings."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_name):
            raise ValueError("HTTP header name must not contain CR/LF or control characters.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_val):
            raise ValueError(
                f"HTTP header '{raw_name.strip() or 'unknown'}' value must not contain "
                "CR/LF or control characters."
            )
        clean_name = validate_http_header_name(raw_name)
        lower_name = clean_name.lower()
        if lower_name in seen_lower:
            raise ValueError(f"Duplicate HTTP header name (case-insensitive): '{clean_name}'.")
        seen_lower.add(lower_name)

        clean_val = raw_val.strip()
        if not clean_val:
            raise ValueError(f"HTTP header '{clean_name}' value must not be empty.")
        if len(clean_val) > max_value_len:
            raise ValueError(
                f"HTTP header '{clean_name}' value exceeds {max_value_len} characters."
            )
        validated[clean_name] = clean_val
    return validated


def mask_headers_for_display(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Return a copy of ``headers`` with sensitive header values masked for API responses."""
    if not headers:
        return {}
    out: dict[str, str] = {}
    for name, val in headers.items():
        out[name] = mask_header_value(val) if is_sensitive_header_name(name) else val
    return out


def sanitize_headers_for_log(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Return a copy of ``headers`` with sensitive values replaced by ``[REDACTED]`` for logs."""
    if not headers:
        return {}
    out: dict[str, str] = {}
    for name, val in headers.items():
        out[name] = "[REDACTED]" if is_sensitive_header_name(name) else val
    return out


def merge_masked_headers(
    incoming: Mapping[str, str],
    existing: Mapping[str, str],
) -> dict[str, str]:
    """Merge PATCHed HTTP headers, preserving existing secret values when masks are unchanged."""
    existing_by_lower: dict[str, tuple[str, str]] = {
        k.lower(): (k, v) for k, v in existing.items()
    }
    merged: dict[str, str] = {}
    for name, val in incoming.items():
        if is_sensitive_header_name(name):
            prev = existing_by_lower.get(name.lower())
            if prev is not None and val == mask_header_value(prev[1]):
                merged[name] = prev[1]
                continue
        merged[name] = val
    return merged


def encrypt_headers_dict(
    headers: Mapping[str, str] | None,
    *,
    master_key: bytes,
) -> dict[str, str]:
    """Uniformly encrypt all HTTP header values before JSON persistence.

    Encrypting every value (rather than only sensitive keys) eliminates plaintext/ciphertext
    mixing and guarantees literal values starting with ``enc:v1:`` never collide with the
    storage format prefix.
    """
    if not headers:
        return {}
    out: dict[str, str] = {}
    for name, val in headers.items():
        out[name] = encrypt_secret(val, master_key=master_key) if val else ""
    return out


def decrypt_headers_dict(
    stored: Mapping[str, Any] | None,
    *,
    master_key: bytes,
) -> dict[str, str]:
    """Decrypt header values previously persisted by ``encrypt_headers_dict``."""
    if not stored:
        return {}
    out: dict[str, str] = {}
    for raw_name, raw_val in stored.items():
        if not isinstance(raw_name, str) or not isinstance(raw_val, str):
            continue
        if raw_val.startswith(_ENC_PREFIX):
            out[raw_name] = decrypt_secret(raw_val, master_key=master_key)
        else:
            out[raw_name] = raw_val
    return out


def validate_strict_network_hostname(host: str) -> str:
    """Validate a bare hostname or IP literal (no scheme, path, port, whitespace, or control chars)."""
    if not isinstance(host, str):
        raise ValueError(  # noqa: TRY004 - Pydantic validators expect ValueError
            "主机名必须为字符串。"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in host):
        raise ValueError("主机名不允许包含空白字符或控制字符。")
    cleaned = host.strip()
    if not cleaned:
        raise ValueError("主机名不能为空。")
    if len(cleaned) > 253:
        raise ValueError("主机名长度超过 253 字符上限。")
    if any(bad in cleaned for bad in ("/", "\\", "?", "#", "@", ",", ";")):
        raise ValueError("主机名不允许包含路径、查询参数或非法分隔符。")

    bare = cleaned[1:-1] if cleaned.startswith("[") and cleaned.endswith("]") else cleaned
    try:
        ipaddress.ip_address(bare)
        return bare
    except ValueError:
        pass

    if ":" in cleaned or "[" in cleaned or "]" in cleaned:
        raise ValueError("主机名不允许携带端口号或非法字符，请将端口填写在独立端口字段。")

    norm = cleaned.rstrip(".")
    if not norm:
        raise ValueError("主机名格式无效。")
    labels = norm.split(".")
    if any(not _HOSTNAME_LABEL_RE.fullmatch(label) for label in labels):
        raise ValueError(f"主机名 '{cleaned}' 格式无效。")
    return norm


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    stripped = host.strip("[]")
    try:
        return ipaddress.ip_address(stripped)
    except ValueError:
        pass
    # Catch obfuscated IPv4 notations (decimal/hex/octal such as 2852039166 or 0xa9fea9fe).
    if _IPV4_OBFUSCATED_RE.fullmatch(stripped):
        try:
            packed = socket.inet_aton(stripped)
            return ipaddress.IPv4Address(packed)
        except OSError:
            pass
    return None


def _validate_ip_address(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_and_loopback: bool,
) -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            _validate_ip_address(
                ip_obj.ipv4_mapped,
                allow_private_and_loopback=allow_private_and_loopback,
            )
            return
        if ip_obj.sixtofour is not None:
            _validate_ip_address(
                ip_obj.sixtofour,
                allow_private_and_loopback=allow_private_and_loopback,
            )
            return
        if ip_obj.teredo is not None:
            server_ip, client_ip = ip_obj.teredo
            _validate_ip_address(
                server_ip,
                allow_private_and_loopback=allow_private_and_loopback,
            )
            _validate_ip_address(
                client_ip,
                allow_private_and_loopback=allow_private_and_loopback,
            )
            return

    if isinstance(ip_obj, ipaddress.IPv4Address):
        for net in _BLOCKED_IPV4_NETWORKS:
            if ip_obj in net:
                raise SsrfValidationError(
                    f"目标 IP 地址 {ip_obj} 属于受禁网段（云元数据/链路本地/未指定地址），已被 SSRF 防护拦截。"
                )
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified or ip_obj.is_reserved:
            raise SsrfValidationError(
                f"目标 IP 地址 {ip_obj} 属于受禁保留地址，已被 SSRF 防护拦截。"
            )
        if not allow_private_and_loopback and (
            ip_obj.is_loopback
            or ip_obj.is_private
            or ip_obj in _CGNAT_IPV4_NETWORK
            or not ip_obj.is_global
        ):
            raise SsrfValidationError(
                f"目标 IP 地址 {ip_obj} 属于内网、CGNAT 或非公网地址，当前策略禁止访问。"
            )
        return

    # IPv6: block cloud metadata, unspecified, link-local, and multicast unconditionally
    for net in _BLOCKED_IPV6_NETWORKS:
        if ip_obj in net:
            raise SsrfValidationError(
                f"目标 IPv6 地址 {ip_obj} 属于受禁网段（云元数据/链路本地/未指定地址），已被 SSRF 防护拦截。"
            )
    if ip_obj.is_unspecified or ip_obj.is_link_local or ip_obj.is_multicast:
        raise SsrfValidationError(
            f"目标 IPv6 地址 {ip_obj} 属于受禁地址，已被 SSRF 防护拦截。"
        )
    # Check loopback/ULA private BEFORE is_reserved (Python 3.12 marks ::1 as both loopback and reserved)
    if ip_obj.is_loopback or ip_obj in _PRIVATE_IPV6_NETWORK:
        if not allow_private_and_loopback:
            raise SsrfValidationError(
                f"目标 IPv6 地址 {ip_obj} 属于内网或本地环回地址，当前策略禁止访问。"
            )
        return
    if ip_obj.is_reserved or ip_obj.is_private:
        raise SsrfValidationError(
            f"目标 IPv6 地址 {ip_obj} 属于受禁保留地址，已被 SSRF 防护拦截。"
        )
    if not allow_private_and_loopback and not ip_obj.is_global:
        raise SsrfValidationError(
            f"目标 IPv6 地址 {ip_obj} 属于非公网地址，当前策略禁止访问。"
        )


def validate_safe_http_url(
    url: str,
    *,
    allow_private_and_loopback: bool = True,
    resolve_dns: bool = True,
    require_dns_resolution: bool = False,
) -> str:
    """Validate an external HTTP/HTTPS URL against SSRF, scheme abuse, and metadata access."""
    if not isinstance(url, str):
        raise SsrfValidationError("URL 必须为字符串。")
    cleaned = url.strip()
    if not cleaned:
        raise SsrfValidationError("URL 不能为空。")
    if len(cleaned) > 2048:
        raise SsrfValidationError("URL 长度超过 2048 字符上限。")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in cleaned):
        raise SsrfValidationError("URL 包含非法控制字符或空白字符。")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SsrfValidationError(
            f"仅允许 http:// 或 https:// 协议，已拦截非法协议 '{parsed.scheme or 'unknown'}'。"
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SsrfValidationError("禁止在 URL 中内嵌账号密码凭证（user:pass@host）。")

    hostname = parsed.hostname
    if not hostname:
        raise SsrfValidationError("URL 缺少有效主机名。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SsrfValidationError(f"URL 端口号非法：{exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise SsrfValidationError(f"URL 端口号超出范围：{port}")

    host_norm = hostname.rstrip(".").lower()
    if host_norm in _BLOCKED_METADATA_HOSTS:
        raise SsrfValidationError(
            f"目标主机 '{hostname}' 属于受禁云元数据地址，已被 SSRF 防护拦截。"
        )

    ip_literal = _parse_ip_literal(host_norm)
    if ip_literal is not None:
        _validate_ip_address(
            ip_literal,
            allow_private_and_loopback=allow_private_and_loopback,
        )
        return cleaned

    if resolve_dns:
        resolved_port = port or (443 if scheme == "https" else 80)
        try:
            addr_infos = socket.getaddrinfo(
                hostname,
                resolved_port,
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            if require_dns_resolution:
                raise SsrfValidationError(f"目标域名 '{hostname}' 无法解析：{exc}") from exc
            return cleaned
        except OSError as exc:
            if require_dns_resolution:
                raise SsrfValidationError(f"目标主机 '{hostname}' 地址校验失败：{exc}") from exc
            return cleaned

        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            raw_ip = str(sockaddr[0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            _validate_ip_address(
                resolved_ip,
                allow_private_and_loopback=allow_private_and_loopback,
            )

    return cleaned


def validate_safe_network_target(
    host: str,
    port: int,
    *,
    allow_private_and_loopback: bool = False,
    resolve_dns: bool = True,
    require_dns_resolution: bool = False,
) -> list[str]:
    """Validate an outbound TCP host/port against SSRF rules and return validated resolved IPs."""
    try:
        cleaned_host = validate_strict_network_hostname(host)
    except ValueError as exc:
        raise SsrfValidationError(str(exc)) from exc

    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise SsrfValidationError(f"目标端口号非法：{port}（有效范围 1..65535）。")

    host_norm = cleaned_host.rstrip(".").lower()
    if host_norm in _BLOCKED_METADATA_HOSTS:
        raise SsrfValidationError(
            f"目标主机 '{cleaned_host}' 属于受禁云元数据地址，已被 SSRF 防护拦截。"
        )

    ip_literal = _parse_ip_literal(host_norm)
    if ip_literal is not None:
        _validate_ip_address(
            ip_literal,
            allow_private_and_loopback=allow_private_and_loopback,
        )
        return [str(ip_literal)]

    if not resolve_dns:
        return []

    try:
        addr_infos = socket.getaddrinfo(
            cleaned_host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        if require_dns_resolution:
            raise SsrfValidationError(f"目标域名 '{cleaned_host}' 无法解析：{exc}") from exc
        return []
    except OSError as exc:
        if require_dns_resolution:
            raise SsrfValidationError(f"目标主机 '{cleaned_host}' 地址校验失败：{exc}") from exc
        return []

    resolved_ips: list[str] = []
    seen_ips: set[str] = set()
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        _validate_ip_address(
            resolved_ip,
            allow_private_and_loopback=allow_private_and_loopback,
        )
        ip_text = str(resolved_ip)
        if ip_text not in seen_ips:
            seen_ips.add(ip_text)
            resolved_ips.append(ip_text)

    if require_dns_resolution and not resolved_ips:
        raise SsrfValidationError(f"目标域名 '{cleaned_host}' 未返回任何有效 IP 地址。")
    return resolved_ips


def resolve_and_validate_http_url_ips(
    url: str,
    *,
    allow_private_and_loopback: bool = False,
    require_dns_resolution: bool = True,
) -> tuple[urllib.parse.SplitResult, int, list[str]]:
    """Validate an HTTP/HTTPS URL and return ``(parsed, port, validated_ips)`` for pinned connect."""
    validated_url = validate_safe_http_url(
        url,
        allow_private_and_loopback=allow_private_and_loopback,
        resolve_dns=False,
    )
    parsed = urllib.parse.urlsplit(validated_url)
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    resolved_ips = validate_safe_network_target(
        hostname,
        port,
        allow_private_and_loopback=allow_private_and_loopback,
        resolve_dns=True,
        require_dns_resolution=require_dns_resolution,
    )
    return parsed, port, resolved_ips


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed HTTP redirect handler preventing SSRF redirect-chain bypasses."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise SsrfValidationError(
            f"目标地址返回 HTTP {code} 重定向，已按 SSRF 防护策略禁止自动跟随重定向。"
        )


def read_bounded_bytes(stream: Any, *, max_bytes: int = MAX_SAFE_HTTP_RESPONSE_BYTES) -> bytes:
    """Read an HTTP response stream in chunks, aborting immediately if ``max_bytes`` is exceeded."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 16384
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            chunks.append(chunk)
            partial = b"".join(chunks)[:max_bytes]
            raise ResponseTooLargeError(
                f"外部服务响应体超过安全上限（{max_bytes} bytes），已中止读取。",
                partial=partial,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def safe_http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout_seconds: float = MAX_SAFE_HTTP_TIMEOUT_SECONDS,
    max_response_bytes: int = MAX_SAFE_HTTP_RESPONSE_BYTES,
    allow_private_and_loopback: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """Execute a bounded, SSRF-checked, no-redirect HTTP/HTTPS request using stdlib urllib."""
    validated_url = validate_safe_http_url(
        url,
        allow_private_and_loopback=allow_private_and_loopback,
        resolve_dns=True,
    )
    clamped_timeout = max(0.5, min(float(timeout_seconds), MAX_SAFE_HTTP_TIMEOUT_SECONDS))
    req = urllib.request.Request(
        url=validated_url,
        data=body,
        headers=dict(headers or {}),
        method=method.upper(),
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=clamped_timeout) as resp:
            status_code = int(getattr(resp, "status", 200))
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw_len = resp_headers.get("content-length")
            if raw_len is not None:
                try:
                    if int(raw_len.strip()) > max_response_bytes:
                        raise ResponseTooLargeError(
                            f"外部服务响应体超过安全上限（{max_response_bytes} bytes），已中止读取。"
                        )
                except ValueError:
                    pass
            resp_body = read_bounded_bytes(resp, max_bytes=max_response_bytes)
            return status_code, resp_headers, resp_body
    except urllib.error.HTTPError as exc:
        err_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        err_body = b""
        if exc.fp is not None:
            try:
                err_body = read_bounded_bytes(exc.fp, max_bytes=_MAX_SAFE_ERROR_BODY_BYTES)
            except Exception:  # noqa: BLE001
                err_body = b""
        return int(exc.code), err_headers, err_body


__all__ = [
    "MAX_SAFE_HTTP_RESPONSE_BYTES",
    "MAX_SAFE_HTTP_TIMEOUT_SECONDS",
    "ROLE_PERMISSIONS",
    "ResponseTooLargeError",
    "SsrfValidationError",
    "UserRole",
    "constant_time_equals",
    "decrypt_headers_dict",
    "decrypt_secret",
    "encrypt_headers_dict",
    "encrypt_secret",
    "generate_ingest_token",
    "generate_session_token",
    "hash_password",
    "hash_session_token",
    "is_sensitive_header_name",
    "mask_api_key",
    "mask_auth_token",
    "mask_header_value",
    "mask_headers_for_display",
    "merge_masked_headers",
    "permissions_for_role",
    "read_bounded_bytes",
    "redact_secret",
    "resolve_and_validate_http_url_ips",
    "resolve_master_key",
    "safe_http_request",
    "sanitize_headers_for_log",
    "validate_custom_http_headers",
    "validate_http_header_name",
    "validate_safe_http_url",
    "validate_safe_network_target",
    "validate_strict_network_hostname",
    "verify_password",
]

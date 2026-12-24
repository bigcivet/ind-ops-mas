"""Admin-only read-only audit log query API with defensive credential redaction."""

from __future__ import annotations

import re
from typing import Annotated, Any, Final

from fastapi import APIRouter, Query, Request
from sqlalchemy import ColumnElement, and_, desc, false, func, or_, select

from ind_ops_mas.api.auth import resolve_auth_context
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import AuditLogItem, AuditLogListResponse, AuditLogStatus
from ind_ops_mas.db.models import AuditLog
from ind_ops_mas.security import UserRole, redact_secret

audit_router = APIRouter(tags=["audit"])

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_MAX_SUMMARY_CHARS: Final[int] = 1000
_VALID_AUDIT_STATUSES: Final[frozenset[str]] = frozenset({"success", "error", "blocked"})

# Keywords indicating a security guardrail or hot-plug policy blocked execution (ok=False).
_BLOCKED_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "disabled",
    "blocked",
    "forbidden",
    "refusing",
    "denied",
    "ssrf",
    "guardrail",
    "read-only",
    "readonly",
    "拦截",
    "禁止",
    "拒绝",
)

# Defensive JSON secret field redaction for legacy or third-party arguments payloads.
# Matches escaped quotes (e.g. \") inside JSON string values so tails are never leaked.
_JSON_SECRET_KV_RE: Final[re.Pattern[str]] = re.compile(
    r'("(?:api_key|auth_token|ingest_token|access_token|refresh_token|password|'
    r'password_hash|secret|secret_key|token|authorization|x-device-token)"\s*:\s*)"((?:\\.|[^"\\])*)"',
    flags=re.IGNORECASE,
)


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _clean_optional_str(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    if "\x00" in value:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            f"Query parameter '{field_name}' must not contain NUL bytes.",
            detail={"field": field_name},
        )
    cleaned = value.strip()
    return cleaned if cleaned else None


def _escape_like_pattern(raw: str) -> str:
    """Escape SQL LIKE wildcard characters ``\\``, ``%``, and ``_``."""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sanitize_audit_text(text: str | None, *, max_len: int | None = None) -> str:
    """Defensively redact Bearer, ``sk-...``, ``indops_...``, and JSON secret fields."""
    if not text:
        return ""
    masked = _JSON_SECRET_KV_RE.sub(
        lambda m: f'{m.group(1)}"[REDACTED]"' if m.group(2) else m.group(0),
        str(text),
    )
    masked = redact_secret(masked)
    if max_len is not None and len(masked) > max_len:
        return masked[: max_len - 1] + "…"
    return masked


def _derive_status(row: AuditLog) -> AuditLogStatus:
    """Derive a stable ``success`` / ``blocked`` / ``error`` status from ``AuditLog``."""
    if bool(row.ok):
        return "success"
    err_lower = (row.error_message or "").lower()
    if any(marker in err_lower for marker in _BLOCKED_ERROR_MARKERS):
        return "blocked"
    return "error"


def _blocked_error_sql_condition() -> ColumnElement[bool]:
    """SQLAlchemy expression matching ``_derive_status == 'blocked'`` for ``ok=False`` rows."""
    lowered = func.lower(func.coalesce(AuditLog.error_message, ""))
    return or_(
        *(
            lowered.like(f"%{_escape_like_pattern(marker)}%", escape="\\")
            for marker in _BLOCKED_ERROR_MARKERS
        )
    )


def _status_sql_condition(status_filter: str) -> ColumnElement[bool]:
    normalized = status_filter.lower()
    if normalized == "success":
        return AuditLog.ok.is_(True)
    if normalized == "blocked":
        return and_(AuditLog.ok.is_(False), _blocked_error_sql_condition())
    if normalized == "error":
        return and_(AuditLog.ok.is_(False), ~_blocked_error_sql_condition())
    return false()


def _row_to_audit_item(row: AuditLog) -> AuditLogItem:
    derived_status = _derive_status(row)
    args_summary = _sanitize_audit_text(row.arguments_json, max_len=_MAX_SUMMARY_CHARS)
    error_message: str | None = (
        _sanitize_audit_text(row.error_message, max_len=_MAX_SUMMARY_CHARS)
        if row.error_message is not None
        else None
    )
    if derived_status == "success":
        result_summary = "执行成功"
    elif derived_status == "blocked":
        detail_preview = (error_message or "安全护栏或服务停用拦截")[:240]
        result_summary = _sanitize_audit_text(f"已拦截：{detail_preview}", max_len=300)
    else:
        detail_preview = (error_message or "工具调用异常")[:240]
        result_summary = _sanitize_audit_text(f"执行失败：{detail_preview}", max_len=300)

    return AuditLogItem(
        id=int(row.id),
        trace_id=row.trace_id,
        caller_agent=row.caller_agent,
        server_name=row.server_name,
        tool_name=row.tool_name,
        args_summary=args_summary,
        status=derived_status,
        result_summary=result_summary,
        error_message=error_message,
        latency_ms=max(0.0, float(row.latency_ms)),
        created_at=row.created_at,
    )


@audit_router.get("/api/audit-logs", response_model=AuditLogListResponse)
def list_audit_logs(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    server_name: Annotated[str | None, Query(max_length=64)] = None,
    tool_name: Annotated[str | None, Query(max_length=128)] = None,
    caller_agent: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
    keyword: Annotated[str | None, Query(max_length=128)] = None,
) -> AuditLogListResponse:
    """Return read-only paginated, multi-dimensional filtered audit logs (admin only).

    ``status_counts`` reports counts for ``success`` / ``error`` / ``blocked`` across all rows
    matching the active non-status filters (``server_name``, ``tool_name``, ``caller_agent``,
    ``keyword``), matching global counts when no filters are supplied.
    """
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)

    cleaned_server = _clean_optional_str(server_name, field_name="server_name")
    cleaned_tool = _clean_optional_str(tool_name, field_name="tool_name")
    cleaned_agent = _clean_optional_str(caller_agent, field_name="caller_agent")
    cleaned_status = _clean_optional_str(status, field_name="status")
    cleaned_keyword = _clean_optional_str(keyword, field_name="keyword")

    if cleaned_status is not None and cleaned_status.lower() not in _VALID_AUDIT_STATUSES:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            (
                f"Invalid status filter '{cleaned_status}'; "
                "expected one of: success, error, blocked."
            ),
            detail={
                "field": "status",
                "allowed": sorted(_VALID_AUDIT_STATUSES),
            },
        )

    base_filters: list[Any] = []
    if cleaned_server is not None:
        base_filters.append(AuditLog.server_name == cleaned_server)
    if cleaned_tool is not None:
        base_filters.append(AuditLog.tool_name == cleaned_tool)
    if cleaned_agent is not None:
        base_filters.append(AuditLog.caller_agent == cleaned_agent)
    if cleaned_keyword is not None:
        like_expr = f"%{_escape_like_pattern(cleaned_keyword.lower())}%"
        base_filters.append(
            or_(
                func.lower(AuditLog.tool_name).like(like_expr, escape="\\"),
                func.lower(AuditLog.arguments_json).like(like_expr, escape="\\"),
                func.lower(func.coalesce(AuditLog.error_message, "")).like(like_expr, escape="\\"),
                func.lower(AuditLog.caller_agent).like(like_expr, escape="\\"),
                func.lower(AuditLog.server_name).like(like_expr, escape="\\"),
                func.lower(AuditLog.trace_id).like(like_expr, escape="\\"),
            )
        )

    all_filters = list(base_filters)
    if cleaned_status is not None:
        all_filters.append(_status_sql_condition(cleaned_status))

    with runtime.session_factory() as session:
        total = int(
            session.scalar(select(func.count(AuditLog.id)).where(*all_filters)) or 0
        )

        rows = list(
            session.scalars(
                select(AuditLog)
                .where(*all_filters)
                .order_by(desc(AuditLog.created_at), desc(AuditLog.id))
                .offset(offset)
                .limit(limit)
            ).all()
        )

        blocked_cond = _blocked_error_sql_condition()
        success_count = int(
            session.scalar(
                select(func.count(AuditLog.id)).where(*base_filters, AuditLog.ok.is_(True))
            )
            or 0
        )
        blocked_count = int(
            session.scalar(
                select(func.count(AuditLog.id)).where(
                    *base_filters, AuditLog.ok.is_(False), blocked_cond
                )
            )
            or 0
        )
        error_count = int(
            session.scalar(
                select(func.count(AuditLog.id)).where(
                    *base_filters, AuditLog.ok.is_(False), ~blocked_cond
                )
            )
            or 0
        )

        available_servers = sorted(
            str(v)
            for v in session.scalars(select(AuditLog.server_name).distinct()).all()
            if v
        )
        available_agents = sorted(
            str(v)
            for v in session.scalars(select(AuditLog.caller_agent).distinct()).all()
            if v
        )

    return AuditLogListResponse(
        items=[_row_to_audit_item(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        available_servers=available_servers,
        available_agents=available_agents,
        status_counts={
            "success": success_count,
            "error": error_count,
            "blocked": blocked_count,
        },
    )


__all__ = ["audit_router"]

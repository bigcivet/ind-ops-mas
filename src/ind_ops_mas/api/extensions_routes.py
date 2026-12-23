"""Open Extensions Center REST API: Custom External MCP CRUD/Probe & Runtime LLM Config."""

from __future__ import annotations

import json
import time
from typing import Annotated
from uuid import uuid4

import anyio
from fastapi import APIRouter, Body, Path, Request, status
from sqlalchemy import select

from ind_ops_mas.api.auth import resolve_auth_context
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    CustomMcpServerCreateRequest,
    CustomMcpServerDeleteResponse,
    CustomMcpServerUpdateRequest,
    LlmConfigResponse,
    LlmConfigTestRequest,
    LlmConfigTestResponse,
    LlmConfigUpdateRequest,
    McpDiscoveredToolItem,
    McpServerStatusItem,
    McpServerTestResponse,
)
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.contracts.mcp_tools import MCP_TOOL_CATALOG, McpServerName
from ind_ops_mas.db.models import AuditLog, CustomMcpServer
from ind_ops_mas.mcp_servers.external_mcp import (
    dump_discovered_tools_json,
    probe_external_mcp_server,
)
from ind_ops_mas.mcp_servers.gateway import custom_mcp_row_to_status_item
from ind_ops_mas.security import (
    SsrfValidationError,
    UserRole,
    decrypt_secret,
    encrypt_secret,
    mask_auth_token,
    resolve_master_key,
    validate_http_header_name,
    validate_safe_http_url,
)

extensions_router = APIRouter()

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_BUILTIN_MCP_NAMES: frozenset[str] = frozenset(srv.value for srv in McpServerName)


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _master_key(runtime: ApiRuntime) -> bytes:
    return resolve_master_key(
        secret_key=runtime.settings.secret_key,
        key_file=runtime.settings.local_key_path,
    )


def _validate_url_or_422(url: str, *, field_name: str) -> str:
    try:
        return validate_safe_http_url(url, resolve_dns=True)
    except SsrfValidationError as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            str(exc),
            detail={"field": field_name, "reason": "ssrf_guardrail"},
        ) from exc


def _validate_header_or_422(header_name: str) -> str:
    try:
        return validate_http_header_name(header_name)
    except ValueError as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            str(exc),
            detail={"field": "auth_header_name"},
        ) from exc


# ---------------------------------------------------------------------------
# 1. Custom External MCP Server Management (Admin Write / Probe)
# ---------------------------------------------------------------------------


@extensions_router.post(
    "/api/mcp/servers",
    response_model=McpServerStatusItem,
    status_code=status.HTTP_201_CREATED,
    tags=["mcp"],
)
def register_custom_mcp_server(
    request: Request,
    payload: CustomMcpServerCreateRequest,
) -> McpServerStatusItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    if payload.server_name in _BUILTIN_MCP_NAMES:
        raise ApiServiceError(
            409,
            "CONFLICT",
            f"MCP server name '{payload.server_name}' is reserved for a built-in server.",
            detail={"server_name": payload.server_name},
        )

    safe_url = _validate_url_or_422(payload.endpoint_url, field_name="endpoint_url")
    safe_header = _validate_header_or_422(payload.auth_header_name)
    raw_token = (payload.auth_token or "").strip()

    encrypted_token: str | None = None
    token_mask = ""
    if raw_token:
        encrypted_token = encrypt_secret(raw_token, master_key=_master_key(runtime))
        token_mask = mask_auth_token(raw_token)

    now = utc_now()
    with runtime.session_factory() as session:
        existing = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == payload.server_name)
        )
        if existing is not None:
            raise ApiServiceError(
                409,
                "CONFLICT",
                f"Custom MCP server '{payload.server_name}' already exists.",
                detail={"server_name": payload.server_name},
            )

        row = CustomMcpServer(
            server_name=payload.server_name,
            display_name=payload.display_name,
            description=payload.description,
            transport=payload.transport,
            endpoint_url=safe_url,
            permission_mode=payload.permission_mode,
            auth_header_name=safe_header,
            auth_token_encrypted=encrypted_token,
            auth_token_mask=token_mask,
            enabled=bool(payload.enabled),
            discovered_tools_json="[]",
            last_health_status="unknown",
            last_health_message="",
            last_checked_at=None,
            created_by=caller_name,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=row.server_name,
                caller_agent=caller_name,
                tool_name="register_custom_mcp",
                arguments_json=json.dumps(
                    {
                        "server_name": row.server_name,
                        "display_name": row.display_name,
                        "transport": row.transport,
                        "endpoint_url": row.endpoint_url,
                        "permission_mode": row.permission_mode,
                        "auth_header_name": row.auth_header_name,
                        "auth_configured": bool(encrypted_token),
                        "enabled": row.enabled,
                    },
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()
        session.refresh(row)
        return custom_mcp_row_to_status_item(row)


@extensions_router.patch(
    "/api/mcp/servers/{server_name}",
    response_model=McpServerStatusItem,
    tags=["mcp"],
)
def update_custom_mcp_server(
    request: Request,
    server_name: Annotated[str, Path(min_length=2, max_length=64)],
    payload: CustomMcpServerUpdateRequest,
) -> McpServerStatusItem:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    if server_name in _BUILTIN_MCP_NAMES:
        raise ApiServiceError(
            409,
            "CONFLICT",
            f"Built-in MCP server '{server_name}' cannot be modified.",
            detail={"server_name": server_name, "is_builtin": True},
        )

    safe_url: str | None = None
    if payload.endpoint_url is not None:
        safe_url = _validate_url_or_422(payload.endpoint_url, field_name="endpoint_url")

    safe_header: str | None = None
    if payload.auth_header_name is not None:
        safe_header = _validate_header_or_422(payload.auth_header_name)

    now = utc_now()
    with runtime.session_factory() as session:
        row = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
        )
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Custom MCP server '{server_name}' not found.",
                detail={"server_name": server_name},
            )

        updated_fields: list[str] = []
        if payload.display_name is not None:
            row.display_name = payload.display_name
            updated_fields.append("display_name")
        if payload.description is not None:
            row.description = payload.description
            updated_fields.append("description")
        if payload.transport is not None:
            row.transport = payload.transport
            updated_fields.append("transport")
        if safe_url is not None:
            row.endpoint_url = safe_url
            updated_fields.append("endpoint_url")
        if payload.permission_mode is not None:
            row.permission_mode = payload.permission_mode
            updated_fields.append("permission_mode")
        if safe_header is not None:
            row.auth_header_name = safe_header
            updated_fields.append("auth_header_name")
        if payload.enabled is not None:
            row.enabled = bool(payload.enabled)
            updated_fields.append("enabled")

        raw_token = (payload.auth_token or "").strip()
        if payload.clear_auth_token:
            row.auth_token_encrypted = None
            row.auth_token_mask = ""
            updated_fields.append("auth_token_cleared")
        elif raw_token:
            row.auth_token_encrypted = encrypt_secret(raw_token, master_key=_master_key(runtime))
            row.auth_token_mask = mask_auth_token(raw_token)
            updated_fields.append("auth_token_updated")

        row.updated_at = now
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=row.server_name,
                caller_agent=caller_name,
                tool_name="update_custom_mcp",
                arguments_json=json.dumps(
                    {
                        "server_name": row.server_name,
                        "updated_fields": updated_fields,
                        "endpoint_url": row.endpoint_url,
                        "permission_mode": row.permission_mode,
                        "auth_configured": bool(row.auth_token_encrypted),
                        "enabled": row.enabled,
                    },
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()
        session.refresh(row)
        return custom_mcp_row_to_status_item(row)


@extensions_router.delete(
    "/api/mcp/servers/{server_name}",
    response_model=CustomMcpServerDeleteResponse,
    tags=["mcp"],
)
def delete_custom_mcp_server(
    request: Request,
    server_name: Annotated[str, Path(min_length=2, max_length=64)],
) -> CustomMcpServerDeleteResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    if server_name in _BUILTIN_MCP_NAMES:
        raise ApiServiceError(
            409,
            "CONFLICT",
            f"Built-in MCP server '{server_name}' cannot be deleted.",
            detail={"server_name": server_name, "is_builtin": True},
        )

    now = utc_now()
    with runtime.session_factory() as session:
        row = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
        )
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Custom MCP server '{server_name}' not found.",
                detail={"server_name": server_name},
            )
        endpoint_url = row.endpoint_url
        session.delete(row)
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=server_name,
                caller_agent=caller_name,
                tool_name="delete_custom_mcp",
                arguments_json=json.dumps(
                    {"server_name": server_name, "endpoint_url": endpoint_url},
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()

    return CustomMcpServerDeleteResponse(ok=True, deleted_server_name=server_name)


@extensions_router.post(
    "/api/mcp/servers/{server_name}/test",
    response_model=McpServerTestResponse,
    tags=["mcp"],
)
async def test_mcp_server_connection(
    request: Request,
    server_name: Annotated[str, Path(min_length=2, max_length=64)],
) -> McpServerTestResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    if server_name in _BUILTIN_MCP_NAMES:
        builtin_enum = McpServerName(server_name)
        is_enabled = runtime.mcp_manager.is_enabled(builtin_enum)
        builtin_tools = [
            McpDiscoveredToolItem(
                name=spec.tool_name,
                description=spec.description,
                input_schema={},
            )
            for spec in MCP_TOOL_CATALOG
            if spec.server == builtin_enum
        ]
        now = utc_now()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return McpServerTestResponse(
            server_name=server_name,
            ok=is_enabled,
            status="online" if is_enabled else "error",
            latency_ms=latency_ms,
            discovered_tools=builtin_tools,
            message="内置 MCP 服务运行正常。" if is_enabled else "内置 MCP 服务当前已停用。",
            checked_at=now,
        )

    with runtime.session_factory() as session:
        row = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
        )
        if row is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"Custom MCP server '{server_name}' not found.",
                detail={"server_name": server_name},
            )
        endpoint_url = row.endpoint_url
        transport = row.transport
        auth_header_name = row.auth_header_name
        auth_token_encrypted = row.auth_token_encrypted

    decrypted_token: str | None = None
    if auth_token_encrypted:
        try:
            decrypted_token = decrypt_secret(
                auth_token_encrypted,
                master_key=_master_key(runtime),
            )
        except ValueError:
            now = utc_now()
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            fail_msg = "凭据解密失败（本地主密钥已变更或密文已损坏），请重新配置鉴权 Token 后再执行探活。"
            with runtime.session_factory() as session:
                row_to_update = session.scalar(
                    select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
                )
                if row_to_update is not None:
                    row_to_update.last_health_status = "error"
                    row_to_update.last_health_message = fail_msg
                    row_to_update.last_checked_at = now
                    row_to_update.updated_at = now
                session.add(
                    AuditLog(
                        trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                        server_name=server_name,
                        caller_agent=caller_name,
                        tool_name="test_custom_mcp",
                        arguments_json=json.dumps(
                            {
                                "server_name": server_name,
                                "endpoint_url": endpoint_url,
                                "transport": transport,
                                "discovered_count": 0,
                            },
                            ensure_ascii=False,
                        ),
                        ok=False,
                        error_message=fail_msg,
                        latency_ms=latency_ms,
                        created_at=now,
                    )
                )
                session.commit()
            return McpServerTestResponse(
                server_name=server_name,
                ok=False,
                status="error",
                latency_ms=latency_ms,
                discovered_tools=[],
                message=fail_msg,
                checked_at=now,
            )

    probe = await anyio.to_thread.run_sync(
        lambda: probe_external_mcp_server(
            endpoint_url=endpoint_url,
            transport=transport,
            auth_header_name=auth_header_name,
            auth_token=decrypted_token,
            timeout_seconds=min(runtime.settings.mcp_timeout_seconds, 10.0),
        )
    )
    now = utc_now()

    with runtime.session_factory() as session:
        row_to_update = session.scalar(
            select(CustomMcpServer).where(CustomMcpServer.server_name == server_name)
        )
        if row_to_update is not None:
            row_to_update.last_health_status = probe.status
            row_to_update.last_health_message = probe.message[:1000]
            row_to_update.last_checked_at = now
            row_to_update.updated_at = now
            if probe.ok:
                row_to_update.discovered_tools_json = dump_discovered_tools_json(
                    probe.discovered_tools
                )
        session.add(
            AuditLog(
                trace_id=f"trace-mcp-{uuid4().hex[:12]}",
                server_name=server_name,
                caller_agent=caller_name,
                tool_name="test_custom_mcp",
                arguments_json=json.dumps(
                    {
                        "server_name": server_name,
                        "endpoint_url": endpoint_url,
                        "transport": transport,
                        "discovered_count": len(probe.discovered_tools),
                    },
                    ensure_ascii=False,
                ),
                ok=probe.ok,
                error_message=None if probe.ok else probe.message[:500],
                latency_ms=probe.latency_ms,
                created_at=now,
            )
        )
        session.commit()

    return McpServerTestResponse(
        server_name=server_name,
        ok=probe.ok,
        status=probe.status,
        latency_ms=probe.latency_ms,
        discovered_tools=probe.discovered_tools,
        message=probe.message,
        checked_at=now,
    )


# ---------------------------------------------------------------------------
# 2. Hot-Reload Runtime LLM Configuration (Admin Only)
# ---------------------------------------------------------------------------


@extensions_router.get(
    "/api/llm/config",
    response_model=LlmConfigResponse,
    tags=["llm"],
)
def get_llm_config(request: Request) -> LlmConfigResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    return runtime.llm_config_service.get_public_config()


@extensions_router.put(
    "/api/llm/config",
    response_model=LlmConfigResponse,
    tags=["llm"],
)
def update_llm_config(
    request: Request,
    payload: LlmConfigUpdateRequest,
) -> LlmConfigResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    _validate_url_or_422(payload.base_url, field_name="base_url")
    try:
        updated, api_key_updated = runtime.llm_config_service.update_config(
            payload,
            updated_by=caller_name,
        )
    except SsrfValidationError as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            str(exc),
            detail={"field": "base_url", "reason": "ssrf_guardrail"},
        ) from exc

    now = utc_now()
    with runtime.session_factory() as session:
        session.add(
            AuditLog(
                trace_id=f"trace-llm-{uuid4().hex[:12]}",
                server_name="llm-config-api",
                caller_agent=caller_name,
                tool_name="update_llm_config",
                arguments_json=json.dumps(
                    {
                        "provider": updated.provider,
                        "base_url": updated.base_url,
                        "model": updated.model,
                        "timeout_seconds": updated.timeout_seconds,
                        "enabled": updated.enabled,
                        "has_api_key": updated.has_api_key,
                        "api_key_updated": api_key_updated,
                        "clear_api_key": payload.clear_api_key,
                    },
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()

    return updated


@extensions_router.post(
    "/api/llm/config/reset",
    response_model=LlmConfigResponse,
    tags=["llm"],
)
def reset_llm_config(request: Request) -> LlmConfigResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"
    t0 = time.perf_counter()

    restored = runtime.llm_config_service.reset_config()
    now = utc_now()
    with runtime.session_factory() as session:
        session.add(
            AuditLog(
                trace_id=f"trace-llm-{uuid4().hex[:12]}",
                server_name="llm-config-api",
                caller_agent=caller_name,
                tool_name="reset_llm_config",
                arguments_json=json.dumps(
                    {
                        "source": restored.source,
                        "provider": restored.provider,
                        "model": restored.model,
                    },
                    ensure_ascii=False,
                ),
                ok=True,
                error_message=None,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                created_at=now,
            )
        )
        session.commit()

    return restored


@extensions_router.post(
    "/api/llm/config/test",
    response_model=LlmConfigTestResponse,
    tags=["llm"],
)
async def test_llm_config(
    request: Request,
    payload: Annotated[LlmConfigTestRequest | None, Body()] = None,
) -> LlmConfigTestResponse:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    caller_name = auth_ctx.user.username if auth_ctx.user is not None else "admin"

    if payload is not None and payload.base_url is not None:
        _validate_url_or_422(payload.base_url, field_name="base_url")

    try:
        result = await anyio.to_thread.run_sync(
            lambda: runtime.llm_config_service.test_config(payload)
        )
    except SsrfValidationError as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            str(exc),
            detail={"field": "base_url", "reason": "ssrf_guardrail"},
        ) from exc

    now = utc_now()
    with runtime.session_factory() as session:
        session.add(
            AuditLog(
                trace_id=f"trace-llm-{uuid4().hex[:12]}",
                server_name="llm-config-api",
                caller_agent=caller_name,
                tool_name="test_llm_config",
                arguments_json=json.dumps(
                    {
                        "provider": result.provider,
                        "model": result.model,
                        "status_code": result.status_code,
                        "ok": result.ok,
                    },
                    ensure_ascii=False,
                ),
                ok=result.ok,
                error_message=None if result.ok else result.message[:500],
                latency_ms=result.latency_ms,
                created_at=now,
            )
        )
        session.commit()

    return result


__all__ = ["extensions_router"]

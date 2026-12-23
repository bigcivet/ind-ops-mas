"""Unified MCP tool gateway with hot-plug server management and mandatory audit logging."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Final, Literal, cast

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import get_settings
from ind_ops_mas.contracts.api import (
    McpDiscoveredToolItem,
    McpHealthStatus,
    McpPermissionMode,
    McpServerListResponse,
    McpServerStatusItem,
    McpServerToggleResponse,
    McpTransportType,
)
from ind_ops_mas.contracts.common import ApprovalActionType, ApprovalStatus, utc_now
from ind_ops_mas.contracts.mcp_tools import (
    MCP_TOOL_CATALOG,
    DetectDeviceAnomalyInput,
    DetectDeviceAnomalyOutput,
    DraftWorkorderInput,
    GetDeviceTelemetryInput,
    GetDeviceTelemetryOutput,
    GetWorkorderDetailInput,
    ListActiveAlertsInput,
    ListActiveAlertsOutput,
    ListDevicesInput,
    ListDevicesOutput,
    ListWorkordersInput,
    ListWorkordersOutput,
    McpServerName,
    McpToolEnvelope,
    McpToolSpec,
    PendingApprovalResult,
    RequestShutdownAdviceInput,
    RequestStatusChangeInput,
    SearchSopDocsInput,
    SearchSopDocsOutput,
    WorkorderDetail,
)
from ind_ops_mas.db.models import ApprovalRequest, AuditLog, CustomMcpServer
from ind_ops_mas.mcp_servers.external_mcp import (
    invoke_external_mcp_tool,
    parse_discovered_tools_json,
)
from ind_ops_mas.mcp_servers.knowledge_mcp import KnowledgeMcpService, build_knowledge_mcp_server
from ind_ops_mas.mcp_servers.telemetry_mcp import TelemetryMcpService, build_telemetry_mcp_server
from ind_ops_mas.mcp_servers.workorder_mcp import WorkorderMcpService, build_workorder_mcp_server
from ind_ops_mas.security import decrypt_secret, redact_secret, resolve_master_key

_SERVER_METADATA: Final[
    dict[McpServerName, tuple[Literal["read_only", "read_write_guarded"], str, str]]
] = {
    McpServerName.TELEMETRY: (
        "read_only",
        "只读工业遥测、设备台账、异常检测与活跃告警查询服务。",
        "遥测监控服务 (内置)",
    ),
    McpServerName.KNOWLEDGE: (
        "read_only",
        "只读工业设备维修 SOP 与故障代码知识库混合检索（RAG）服务。",
        "SOP 知识库服务 (内置)",
    ),
    McpServerName.WORKORDER: (
        "read_write_guarded",
        "读写权限隔离工单服务（写操作强制进入 Human-in-the-Loop 人工审批队列）。",
        "运维工单服务 (内置)",
    ),
}

_TOOL_TO_SERVER: Final[dict[str, McpServerName]] = {
    spec.tool_name: spec.server for spec in MCP_TOOL_CATALOG
}
_TOOLS_BY_SERVER: Final[dict[McpServerName, list[str]]] = {
    server: [spec.tool_name for spec in MCP_TOOL_CATALOG if spec.server == server]
    for server in McpServerName
}


_WRITE_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "draft_workorder",
        "request_status_change",
        "request_shutdown_advice",
    }
)


class McpServerDisabledError(RuntimeError):
    """Raised when an MCP tool call targets a hot-unplugged / disabled MCP server.

    FastAPI endpoints map this error to HTTP 503 (``MCP_SERVER_DISABLED``).
    """

    def __init__(self, server_name: McpServerName | str, tool_name: str | None = None) -> None:
        self.server_name = server_name
        self.tool_name = tool_name
        label = server_name.value if isinstance(server_name, McpServerName) else str(server_name)
        detail = (
            f"MCP server '{label}' is currently disabled; "
            f"refusing tool call '{tool_name}'."
            if tool_name
            else f"MCP server '{label}' is currently disabled."
        )
        super().__init__(detail)


def custom_mcp_row_to_status_item(row: CustomMcpServer) -> McpServerStatusItem:
    """Convert a ``CustomMcpServer`` ORM row into a safe public ``McpServerStatusItem``."""
    discovered = parse_discovered_tools_json(row.discovered_tools_json)
    perm_mode = cast(
        McpPermissionMode,
        "hitl_write" if row.permission_mode == "hitl_write" else "read_only",
    )
    transport = cast(
        McpTransportType,
        row.transport
        if row.transport in ("streamable_http", "http_jsonrpc", "sse")
        else "streamable_http",
    )
    health_status = cast(
        McpHealthStatus,
        row.last_health_status
        if row.last_health_status in ("unknown", "online", "error")
        else "unknown",
    )
    return McpServerStatusItem(
        server_name=row.server_name,
        enabled=bool(row.enabled),
        access_level="read_write_guarded" if perm_mode == "hitl_write" else "read_only",
        tools=[t.name for t in discovered],
        description=row.description or "",
        is_builtin=False,
        display_name=row.display_name,
        transport=transport,
        endpoint_url=row.endpoint_url,
        permission_mode=perm_mode,
        auth_configured=bool(row.auth_token_encrypted),
        auth_header_name=row.auth_header_name or "Authorization",
        auth_token_mask=row.auth_token_mask or "",
        discovered_tools=discovered,
        last_health_status=health_status,
        last_health_message=row.last_health_message or "",
        last_checked_at=row.last_checked_at,
    )


class McpToolNotFoundError(KeyError):
    """Raised when attempting to invoke an unregistered MCP tool."""

    def __init__(self, tool_name: str, server_name: McpServerName | None = None) -> None:
        self.tool_name = tool_name
        self.server_name = server_name
        msg = (
            f"Unknown MCP tool '{tool_name}' for server '{server_name.value}'."
            if server_name
            else f"Unknown MCP tool '{tool_name}'."
        )
        super().__init__(msg)


def _resolve_server_name(server_name: McpServerName | str) -> McpServerName:
    if isinstance(server_name, McpServerName):
        return server_name
    try:
        return McpServerName(str(server_name))
    except ValueError as exc:
        valid = ", ".join(s.value for s in McpServerName)
        raise KeyError(
            f"Unknown MCP server {server_name!r}; expected one of: {valid}."
        ) from exc


def _serialize_arguments(arguments: Mapping[str, Any] | BaseModel | None) -> str:
    if arguments is None:
        return "{}"
    if isinstance(arguments, BaseModel):
        return arguments.model_dump_json()
    try:
        return json.dumps(dict(arguments), ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps({"raw": str(arguments)}, ensure_ascii=False)


class McpToolGateway:
    """Unified invocation gateway for telemetry-mcp, knowledge-mcp, and workorder-mcp.

    Responsibilities:
    - Manage runtime hot-plug enable/disable state for all 3 MCP servers.
    - Enforce ``McpServerDisabledError`` rejection when a server is disabled.
    - Wrap tool results in frozen ``McpToolEnvelope`` with accurate ``latency_ms``.
    - Persist append-only ``audit_logs`` entries for every tool invocation attempt.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        sop_dir: str | Path | None = None,
        enabled_servers: Mapping[McpServerName | str, bool] | None = None,
        secret_key: str | None = None,
        local_key_path: str | Path | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secret_key = secret_key
        self._local_key_path = local_key_path
        self._lock = threading.RLock()
        self._ctx_trace_id: ContextVar[str | None] = ContextVar(
            f"ind_ops_mcp_trace_id_{id(self)}",
            default=None,
        )
        self._ctx_caller_agent: ContextVar[str | None] = ContextVar(
            f"ind_ops_mcp_caller_agent_{id(self)}",
            default=None,
        )
        self._telemetry = TelemetryMcpService(session_factory)
        self._knowledge = KnowledgeMcpService(
            sop_dir=sop_dir,
            session_factory=session_factory,
        )
        self._workorder = WorkorderMcpService(session_factory)

        self._enabled: dict[McpServerName, bool] = {
            McpServerName.TELEMETRY: True,
            McpServerName.KNOWLEDGE: True,
            McpServerName.WORKORDER: True,
        }
        if enabled_servers is not None:
            for srv_key, flag in enabled_servers.items():
                self._enabled[_resolve_server_name(srv_key)] = bool(flag)

    @property
    def telemetry(self) -> TelemetryMcpService:
        """Direct access to the underlying ``telemetry-mcp`` service."""
        return self._telemetry

    @property
    def knowledge(self) -> KnowledgeMcpService:
        """Direct access to the underlying ``knowledge-mcp`` service."""
        return self._knowledge

    def reload_knowledge_index(self) -> int:
        """Immediately rebuild the ``knowledge-mcp`` in-memory retrieval index."""
        return self._knowledge.reload_index()

    @property
    def workorder(self) -> WorkorderMcpService:
        """Direct access to the underlying ``workorder-mcp`` service."""
        return self._workorder

    def get_tool_catalog(self) -> tuple[McpToolSpec, ...]:
        """Return the frozen static catalog of all 10 standard MCP tools."""
        return MCP_TOOL_CATALOG

    def _resolve_master_key(self) -> bytes:
        cfg = get_settings()
        return resolve_master_key(
            secret_key=self._secret_key if self._secret_key is not None else cfg.secret_key,
            key_file=self._local_key_path if self._local_key_path is not None else cfg.local_key_path,
        )

    def _try_resolve_builtin(self, server_name: McpServerName | str) -> McpServerName | None:
        if isinstance(server_name, McpServerName):
            return server_name
        try:
            return McpServerName(str(server_name))
        except ValueError:
            return None

    def is_server_enabled(self, server_name: McpServerName | str) -> bool:
        """Return True if the specified built-in or external MCP server is currently enabled."""
        builtin = self._try_resolve_builtin(server_name)
        if builtin is not None:
            with self._lock:
                return self._enabled[builtin]
        name_str = str(server_name).strip()
        with self._session_factory() as session:
            row = session.scalar(
                select(CustomMcpServer).where(CustomMcpServer.server_name == name_str)
            )
            if row is None:
                raise KeyError(f"Unknown MCP server {server_name!r}.")
            return bool(row.enabled)

    def set_server_enabled(
        self,
        server_name: McpServerName | str,
        enabled: bool,
    ) -> McpServerToggleResponse:
        """Enable or disable a built-in or custom external MCP server at runtime (hot-plug)."""
        builtin = self._try_resolve_builtin(server_name)
        if builtin is not None:
            with self._lock:
                self._enabled[builtin] = bool(enabled)
                current_flag = self._enabled[builtin]
            return McpServerToggleResponse(
                server_name=builtin,
                enabled=current_flag,
                tools=list(_TOOLS_BY_SERVER[builtin]),
                updated_at=utc_now(),
            )
        name_str = str(server_name).strip()
        now = utc_now()
        with self._session_factory() as session:
            row = session.scalar(
                select(CustomMcpServer).where(CustomMcpServer.server_name == name_str)
            )
            if row is None:
                raise KeyError(f"Unknown MCP server {server_name!r}.")
            row.enabled = bool(enabled)
            row.updated_at = now
            tools = [t.name for t in parse_discovered_tools_json(row.discovered_tools_json)]
            session.commit()
        return McpServerToggleResponse(
            server_name=name_str,
            enabled=bool(enabled),
            tools=tools,
            updated_at=now,
        )

    def toggle_server(
        self,
        server_name: McpServerName | str,
        enabled: bool | None = None,
    ) -> McpServerToggleResponse:
        """Toggle an MCP server's enabled state (or set explicitly when ``enabled`` is provided)."""
        builtin = self._try_resolve_builtin(server_name)
        if builtin is not None:
            with self._lock:
                new_state = (not self._enabled[builtin]) if enabled is None else bool(enabled)
                self._enabled[builtin] = new_state
            return McpServerToggleResponse(
                server_name=builtin,
                enabled=new_state,
                tools=list(_TOOLS_BY_SERVER[builtin]),
                updated_at=utc_now(),
            )
        current = self.is_server_enabled(server_name)
        target = (not current) if enabled is None else bool(enabled)
        return self.set_server_enabled(server_name, target)

    def get_server_flags(self, *, include_external: bool = True) -> dict[str, bool]:
        """Return ``{server_name: enabled}`` mapping compatible with ``HealthResponse``."""
        with self._lock:
            flags = {srv.value: flag for srv, flag in self._enabled.items()}
        if include_external:
            with self._session_factory() as session:
                rows = list(
                    session.scalars(
                        select(CustomMcpServer).order_by(
                            CustomMcpServer.created_at.asc(),
                            CustomMcpServer.server_name.asc(),
                        )
                    ).all()
                )
                for row in rows:
                    flags[row.server_name] = bool(row.enabled)
        return flags

    def list_servers(self, *, include_external: bool = True) -> McpServerListResponse:
        """Return structured status descriptors for all built-in and registered external MCP servers."""
        with self._lock:
            items: list[McpServerStatusItem] = []
            for srv in McpServerName:
                access_level, description, display_name = _SERVER_METADATA[srv]
                srv_specs = [spec for spec in MCP_TOOL_CATALOG if spec.server == srv]
                is_enabled = self._enabled[srv]
                items.append(
                    McpServerStatusItem(
                        server_name=srv,
                        enabled=is_enabled,
                        access_level=access_level,
                        tools=[spec.tool_name for spec in srv_specs],
                        description=description,
                        is_builtin=True,
                        display_name=display_name,
                        transport="builtin",
                        endpoint_url=None,
                        permission_mode=(
                            "hitl_write" if access_level == "read_write_guarded" else "read_only"
                        ),
                        auth_configured=False,
                        auth_header_name=None,
                        auth_token_mask="",
                        discovered_tools=[
                            McpDiscoveredToolItem(
                                name=spec.tool_name,
                                description=spec.description,
                                input_schema={},
                            )
                            for spec in srv_specs
                        ],
                        last_health_status="online" if is_enabled else "unknown",
                        last_health_message="内置 MCP 服务就绪" if is_enabled else "已通过热插拔停用",
                        last_checked_at=None,
                    )
                )
        if include_external:
            with self._session_factory() as session:
                ext_rows = list(
                    session.scalars(
                        select(CustomMcpServer).order_by(
                            CustomMcpServer.created_at.asc(),
                            CustomMcpServer.server_name.asc(),
                        )
                    ).all()
                )
            items.extend(custom_mcp_row_to_status_item(row) for row in ext_rows)
        return McpServerListResponse(servers=items, total=len(items))

    def list_enabled_external_servers(self) -> list[McpServerStatusItem]:
        """Return all currently enabled custom external MCP servers."""
        with self._session_factory() as session:
            ext_rows = list(
                session.scalars(
                    select(CustomMcpServer)
                    .where(CustomMcpServer.enabled.is_(True))
                    .order_by(
                        CustomMcpServer.created_at.asc(),
                        CustomMcpServer.server_name.asc(),
                    )
                ).all()
            )
        return [custom_mcp_row_to_status_item(row) for row in ext_rows]

    def call_external_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        caller_agent: str | None = None,
        trace_id: str | None = None,
        run_id: str | None = None,
        approved_execution: bool = False,
    ) -> McpToolEnvelope[Any]:
        """Invoke a tool on a registered external MCP server with HITL and SSRF protection.

        Security invariant: when ``permission_mode == 'hitl_write'`` and
        ``approved_execution`` is False, the call NEVER reaches the external endpoint;
        instead it creates a ``pending`` ``ApprovalRequest`` and returns a frozen
        ``PendingApprovalResult`` with ``requires_human_approval=True``.
        """
        cleaned_server = str(server_name).strip()
        cleaned_tool = str(tool_name).strip()
        if not cleaned_tool:
            raise ValueError("External MCP tool_name must be a non-empty string.")

        resolved_caller = (
            (caller_agent.strip() if isinstance(caller_agent, str) and caller_agent.strip() else None)
            or self._ctx_caller_agent.get()
            or "system"
        )
        resolved_trace_id = (
            (trace_id.strip() if isinstance(trace_id, str) and trace_id.strip() else None)
            or self._ctx_trace_id.get()
            or f"trace-{uuid.uuid4().hex[:12]}"
        )
        safe_args = dict(arguments or {})
        args_json = _serialize_arguments(safe_args)
        start = time.perf_counter()

        with self._session_factory() as session:
            row = session.scalar(
                select(CustomMcpServer).where(CustomMcpServer.server_name == cleaned_server)
            )
            if row is None:
                raise KeyError(f"Unknown external MCP server '{cleaned_server}'.")
            enabled = bool(row.enabled)
            endpoint_url = row.endpoint_url
            permission_mode = row.permission_mode
            auth_header_name = row.auth_header_name
            auth_token_encrypted = row.auth_token_encrypted

        if not enabled:
            err = McpServerDisabledError(cleaned_server, cleaned_tool)
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=cleaned_server,
                caller_agent=resolved_caller,
                tool_name=cleaned_tool,
                arguments_json=args_json,
                ok=False,
                error_message=str(err),
                latency_ms=latency_ms,
            )
            raise err

        if permission_mode == "hitl_write" and not approved_execution:
            now = utc_now()
            approval_id = f"appr-ext-{uuid.uuid4().hex[:10]}"
            target_id = f"{cleaned_server}:{cleaned_tool}"[:64]
            summary = (
                f"外部 MCP 服务 {cleaned_server} 受控写工具调用 {cleaned_tool}（需人工审批后执行）"
            )[:1000]
            approval_payload = {
                "server_name": cleaned_server,
                "tool_name": cleaned_tool,
                "arguments": safe_args,
                "caller_agent": resolved_caller,
            }
            with self._session_factory() as session:
                session.add(
                    ApprovalRequest(
                        approval_id=approval_id,
                        run_id=run_id,
                        action_type=ApprovalActionType.EXTERNAL_MCP_WRITE.value,
                        target_id=target_id,
                        caller_agent=resolved_caller,
                        tool_name=cleaned_tool[:64],
                        payload_json=json.dumps(approval_payload, ensure_ascii=False, default=str),
                        summary=summary,
                        status=ApprovalStatus.PENDING.value,
                        reviewer=None,
                        review_comment=None,
                        created_at=now,
                        decided_at=None,
                    )
                )
                session.commit()

            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=cleaned_server,
                caller_agent=resolved_caller,
                tool_name=cleaned_tool[:64],
                arguments_json=args_json,
                ok=True,
                error_message=None,
                latency_ms=latency_ms,
            )
            pending = PendingApprovalResult(
                status="pending_approval",
                approval_id=approval_id,
                requires_human_approval=True,
                action_type=ApprovalActionType.EXTERNAL_MCP_WRITE,
                target_id=target_id,
                summary=summary,
                created_at=now,
            )
            return McpToolEnvelope(
                ok=True,
                tool=cleaned_tool[:64],
                data=pending,
                error=None,
                latency_ms=latency_ms,
            )

        decrypted_token: str | None = None
        try:
            decrypted_token = (
                decrypt_secret(auth_token_encrypted, master_key=self._resolve_master_key())
                if auth_token_encrypted
                else None
            )
            result_data = invoke_external_mcp_tool(
                endpoint_url=endpoint_url,
                tool_name=cleaned_tool,
                arguments=safe_args,
                auth_header_name=auth_header_name,
                auth_token=decrypted_token,
            )
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=cleaned_server,
                caller_agent=resolved_caller,
                tool_name=cleaned_tool[:64],
                arguments_json=args_json,
                ok=True,
                error_message=None,
                latency_ms=latency_ms,
            )
            return McpToolEnvelope(
                ok=True,
                tool=cleaned_tool[:64],
                data=result_data,
                error=None,
                latency_ms=latency_ms,
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            err_msg = redact_secret(str(exc) or exc.__class__.__name__, decrypted_token)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=cleaned_server,
                caller_agent=resolved_caller,
                tool_name=cleaned_tool[:64],
                arguments_json=args_json,
                ok=False,
                error_message=err_msg,
                latency_ms=latency_ms,
            )
            return McpToolEnvelope(
                ok=False,
                tool=cleaned_tool[:64],
                data=None,
                error=err_msg,
                latency_ms=latency_ms,
            )

    def build_fastmcp_servers(self) -> dict[str, Any]:
        """Build optional standard ``FastMCP`` server instances when ``mcp`` is installed."""
        return {
            McpServerName.TELEMETRY.value: build_telemetry_mcp_server(self._telemetry),
            McpServerName.KNOWLEDGE.value: build_knowledge_mcp_server(self._knowledge),
            McpServerName.WORKORDER.value: build_workorder_mcp_server(self._workorder),
        }

    def set_call_context(
        self,
        trace_id: str | None = None,
        caller_agent: str | None = None,
    ) -> None:
        """Set context-local default ``trace_id`` and ``caller_agent`` for subsequent tool calls."""
        self._ctx_trace_id.set(trace_id.strip() if isinstance(trace_id, str) and trace_id.strip() else None)
        self._ctx_caller_agent.set(
            caller_agent.strip()
            if isinstance(caller_agent, str) and caller_agent.strip()
            else None
        )

    def clear_call_context(self) -> None:
        """Clear context-local ``trace_id`` and ``caller_agent`` defaults."""
        self.set_call_context(trace_id=None, caller_agent=None)

    # ------------------------------------------------------------------
    # ToolGatewayProtocol-aligned named methods (10 standard MCP tools)
    # ------------------------------------------------------------------

    def list_devices(
        self,
        payload: ListDevicesInput | Mapping[str, Any] | None = None,
    ) -> McpToolEnvelope[ListDevicesOutput]:
        """Invoke ``telemetry-mcp.list_devices`` via unified gateway."""
        return self.call_tool("list_devices", payload, server_name=McpServerName.TELEMETRY)

    def get_device_telemetry(
        self,
        payload: GetDeviceTelemetryInput | Mapping[str, Any],
    ) -> McpToolEnvelope[GetDeviceTelemetryOutput]:
        """Invoke ``telemetry-mcp.get_device_telemetry`` via unified gateway."""
        return self.call_tool(
            "get_device_telemetry",
            payload,
            server_name=McpServerName.TELEMETRY,
        )

    def detect_device_anomaly(
        self,
        payload: DetectDeviceAnomalyInput | Mapping[str, Any],
    ) -> McpToolEnvelope[DetectDeviceAnomalyOutput]:
        """Invoke ``telemetry-mcp.detect_device_anomaly`` via unified gateway."""
        return self.call_tool(
            "detect_device_anomaly",
            payload,
            server_name=McpServerName.TELEMETRY,
        )

    def list_active_alerts(
        self,
        payload: ListActiveAlertsInput | Mapping[str, Any] | None = None,
    ) -> McpToolEnvelope[ListActiveAlertsOutput]:
        """Invoke ``telemetry-mcp.list_active_alerts`` via unified gateway."""
        return self.call_tool(
            "list_active_alerts",
            payload,
            server_name=McpServerName.TELEMETRY,
        )

    def search_sop_docs(
        self,
        payload: SearchSopDocsInput | Mapping[str, Any],
    ) -> McpToolEnvelope[SearchSopDocsOutput]:
        """Invoke ``knowledge-mcp.search_sop_docs`` via unified gateway."""
        return self.call_tool(
            "search_sop_docs",
            payload,
            server_name=McpServerName.KNOWLEDGE,
        )

    def list_workorders(
        self,
        payload: ListWorkordersInput | Mapping[str, Any] | None = None,
    ) -> McpToolEnvelope[ListWorkordersOutput]:
        """Invoke ``workorder-mcp.list_workorders`` via unified gateway."""
        return self.call_tool(
            "list_workorders",
            payload,
            server_name=McpServerName.WORKORDER,
        )

    def get_workorder_detail(
        self,
        payload: GetWorkorderDetailInput | Mapping[str, Any],
    ) -> McpToolEnvelope[WorkorderDetail]:
        """Invoke ``workorder-mcp.get_workorder_detail`` via unified gateway."""
        return self.call_tool(
            "get_workorder_detail",
            payload,
            server_name=McpServerName.WORKORDER,
        )

    def draft_workorder(
        self,
        payload: DraftWorkorderInput | Mapping[str, Any],
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Invoke ``workorder-mcp.draft_workorder`` via unified gateway (HITL guarded)."""
        return self.call_tool(
            "draft_workorder",
            payload,
            server_name=McpServerName.WORKORDER,
        )

    def request_status_change(
        self,
        payload: RequestStatusChangeInput | Mapping[str, Any],
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Invoke ``workorder-mcp.request_status_change`` via unified gateway (HITL guarded)."""
        return self.call_tool(
            "request_status_change",
            payload,
            server_name=McpServerName.WORKORDER,
        )

    def request_shutdown_advice(
        self,
        payload: RequestShutdownAdviceInput | Mapping[str, Any],
    ) -> McpToolEnvelope[PendingApprovalResult]:
        """Invoke ``workorder-mcp.request_shutdown_advice`` via unified gateway (HITL guarded)."""
        return self.call_tool(
            "request_shutdown_advice",
            payload,
            server_name=McpServerName.WORKORDER,
        )

    def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | BaseModel | None = None,
        *,
        server_name: McpServerName | str | None = None,
        caller_agent: str | None = None,
        trace_id: str | None = None,
        run_id: str | None = None,
    ) -> McpToolEnvelope[Any]:
        """Invoke a registered MCP tool with hot-plug gating, timing, and mandatory audit log."""
        if tool_name not in _TOOL_TO_SERVER:
            resolved_srv = _resolve_server_name(server_name) if server_name is not None else None
            raise McpToolNotFoundError(tool_name, resolved_srv)

        expected_server = _TOOL_TO_SERVER[tool_name]
        if server_name is not None:
            requested_server = _resolve_server_name(server_name)
            if requested_server != expected_server:
                raise McpToolNotFoundError(tool_name, requested_server)

        explicit_caller = (
            caller_agent.strip()
            if isinstance(caller_agent, str) and caller_agent.strip()
            else None
        )
        ctx_caller = self._ctx_caller_agent.get()
        override_caller = explicit_caller or ctx_caller
        resolved_caller = override_caller or self._extract_argument_caller(arguments, tool_name)
        resolved_trace_id = (
            (trace_id.strip() if isinstance(trace_id, str) and trace_id.strip() else None)
            or self._ctx_trace_id.get()
            or f"trace-{uuid.uuid4().hex[:12]}"
        )

        effective_arguments = (
            self._override_caller_agent(arguments, override_caller)
            if override_caller is not None and tool_name in _WRITE_TOOL_NAMES
            else arguments
        )
        args_json = _serialize_arguments(effective_arguments)
        start = time.perf_counter()

        # Hot-plug gate check
        if not self.is_server_enabled(expected_server):
            err = McpServerDisabledError(expected_server, tool_name)
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=expected_server.value,
                caller_agent=resolved_caller,
                tool_name=tool_name,
                arguments_json=args_json,
                ok=False,
                error_message=str(err),
                latency_ms=latency_ms,
            )
            raise err

        try:
            data = self._dispatch_tool(
                tool_name=tool_name,
                arguments=effective_arguments,
                caller_agent=resolved_caller,
                trace_id=resolved_trace_id,
                run_id=run_id,
            )
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=expected_server.value,
                caller_agent=resolved_caller,
                tool_name=tool_name,
                arguments_json=args_json,
                ok=True,
                error_message=None,
                latency_ms=latency_ms,
            )
            return McpToolEnvelope(
                ok=True,
                tool=tool_name,
                data=data,
                error=None,
                latency_ms=latency_ms,
            )
        except Exception as exc:  # noqa: BLE001 - intentional top-level MCP envelope boundary
            latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
            error_msg = str(exc) or exc.__class__.__name__
            self._write_audit_log(
                trace_id=resolved_trace_id,
                server_name=expected_server.value,
                caller_agent=resolved_caller,
                tool_name=tool_name,
                arguments_json=args_json,
                ok=False,
                error_message=error_msg,
                latency_ms=latency_ms,
            )
            return McpToolEnvelope(
                ok=False,
                tool=tool_name,
                data=None,
                error=error_msg,
                latency_ms=latency_ms,
            )

    def _dispatch_tool(
        self,
        *,
        tool_name: str,
        arguments: Mapping[str, Any] | BaseModel | None,
        caller_agent: str,
        trace_id: str,
        run_id: str | None,
    ) -> BaseModel:
        # Telemetry MCP (read-only)
        if tool_name == "list_devices":
            return self._telemetry.list_devices(arguments)
        if tool_name == "get_device_telemetry":
            return self._telemetry.get_device_telemetry(arguments or {})
        if tool_name == "detect_device_anomaly":
            return self._telemetry.detect_device_anomaly(arguments or {})
        if tool_name == "list_active_alerts":
            return self._telemetry.list_active_alerts(arguments)

        # Knowledge MCP (read-only RAG)
        if tool_name == "search_sop_docs":
            return self._knowledge.search_sop_docs(arguments or {})

        # Workorder MCP (read-only)
        if tool_name == "list_workorders":
            return self._workorder.list_workorders(arguments)
        if tool_name == "get_workorder_detail":
            return self._workorder.get_workorder_detail(arguments or {})

        # Workorder MCP (controlled writes; gateway records the single authoritative AuditLog)
        payload = self._override_caller_agent(arguments, caller_agent)
        if tool_name == "draft_workorder":
            return self._workorder.draft_workorder(
                payload,
                run_id=run_id,
                trace_id=trace_id,
                record_audit=False,
            )
        if tool_name == "request_status_change":
            return self._workorder.request_status_change(
                payload,
                run_id=run_id,
                trace_id=trace_id,
                record_audit=False,
            )
        if tool_name == "request_shutdown_advice":
            return self._workorder.request_shutdown_advice(
                payload,
                run_id=run_id,
                trace_id=trace_id,
                record_audit=False,
            )

        raise McpToolNotFoundError(tool_name)

    @staticmethod
    def _extract_argument_caller(
        arguments: Mapping[str, Any] | BaseModel | None,
        tool_name: str,
    ) -> str:
        raw_caller: Any = None
        if isinstance(arguments, BaseModel):
            raw_caller = getattr(arguments, "caller_agent", None)
        elif isinstance(arguments, Mapping):
            raw_caller = arguments.get("caller_agent")
        if isinstance(raw_caller, str) and raw_caller.strip():
            return raw_caller.strip()
        return "operations" if tool_name in _WRITE_TOOL_NAMES else "system"

    @staticmethod
    def _override_caller_agent(
        arguments: Mapping[str, Any] | BaseModel | None,
        caller_agent: str,
    ) -> Mapping[str, Any] | BaseModel:
        if isinstance(arguments, BaseModel):
            if hasattr(arguments, "caller_agent"):
                return arguments.model_copy(update={"caller_agent": caller_agent})
            return arguments
        data = dict(arguments) if arguments is not None else {}
        data["caller_agent"] = caller_agent
        return data

    def _write_audit_log(
        self,
        *,
        trace_id: str,
        server_name: str,
        caller_agent: str,
        tool_name: str,
        arguments_json: str,
        ok: bool,
        error_message: str | None,
        latency_ms: float,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                AuditLog(
                    trace_id=trace_id,
                    server_name=server_name,
                    caller_agent=caller_agent,
                    tool_name=tool_name,
                    arguments_json=arguments_json,
                    ok=ok,
                    error_message=error_message,
                    latency_ms=max(0.0, latency_ms),
                    created_at=utc_now(),
                )
            )
            session.commit()


__all__ = [
    "McpServerDisabledError",
    "McpToolGateway",
    "McpToolNotFoundError",
    "custom_mcp_row_to_status_item",
]

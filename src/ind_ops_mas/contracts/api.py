"""Frozen Web REST API route definitions and Pydantic v2 request/response contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ind_ops_mas.contracts.agents import (
    MAX_AGENT_STEPS,
    AgentStepTrace,
    CollaborationRequest,
    CollaborationResponse,
    RunMode,
)
from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    DeviceStatus,
    utc_now,
)
from ind_ops_mas.contracts.mcp_tools import (
    McpServerName,
    PendingApprovalResult,
    SopDocChunk,
    TelemetryPoint,
)
from ind_ops_mas.security import UserRole

USERNAME_PATTERN: Final[str] = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,31}$"
MQTT_TOPIC_PATTERN: Final[str] = r"^[a-zA-Z0-9/_.-]{1,256}$"
DeviceProtocol = Literal["mqtt", "http"]

# Frozen REST endpoint map shared between backend FastAPI and frontend Web UI.
API_ROUTES: Final[dict[str, tuple[str, str]]] = {
    "health": ("GET", "/api/health"),
    "list_devices": ("GET", "/api/devices"),
    "device_telemetry": ("GET", "/api/devices/{device_id}/telemetry"),
    "list_alerts": ("GET", "/api/alerts"),
    "collaborate": ("POST", "/api/agents/collaborate"),
    "list_agent_runs": ("GET", "/api/agents/runs"),
    "get_agent_run": ("GET", "/api/agents/runs/{run_id}"),
    "list_approvals": ("GET", "/api/approvals"),
    "decide_approval": ("POST", "/api/approvals/{approval_id}/decision"),
    "list_mcp_servers": ("GET", "/api/mcp/servers"),
    "toggle_mcp_server": ("POST", "/api/mcp/servers/{server_name}/toggle"),
}


# ---------------------------------------------------------------------------
# Unified Error Contract
# ---------------------------------------------------------------------------


class ApiErrorResponse(BaseModel):
    """Frozen error payload returned on 400/404/409/422/503 API failures."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    ok: Literal[False] = False
    error_code: str = Field(min_length=2, max_length=64)
    message: str = Field(min_length=1, max_length=1000)
    detail: dict[str, Any] | None = None
    trace_id: str | None = Field(default=None, min_length=3, max_length=64)


# ---------------------------------------------------------------------------
# Monitoring & Alerts
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    """Response for ``GET /api/health``."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"] = "ok"
    version: str
    offline_fallback: bool
    db_ok: bool
    mqtt_connected: bool
    mcp_servers_enabled: dict[str, bool] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utc_now)


class DeviceItem(BaseModel):
    """Device record returned by ``GET /api/devices`` (never leaks ``ingest_token``)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    name: str
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_type: str
    status: DeviceStatus
    protocol: DeviceProtocol = "mqtt"
    mqtt_topic: str | None = None
    simulator_enabled: bool = True
    temp_threshold: float
    vibration_threshold: float
    current_threshold: float
    rpm_min_threshold: float | None = None
    rpm_max_threshold: float | None = None
    latest_health_score: float | None = Field(default=None, ge=0.0, le=100.0)
    updated_at: datetime


class DeviceListResponse(BaseModel):
    """Response for ``GET /api/devices``."""

    model_config = ConfigDict(extra="forbid")

    devices: list[DeviceItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class DeviceTelemetryResponse(BaseModel):
    """Response for ``GET /api/devices/{device_id}/telemetry``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    records: list[TelemetryPoint] = Field(default_factory=list)
    count: int = Field(ge=0)


class AlertItem(BaseModel):
    """Alert record returned by ``GET /api/alerts``."""

    model_config = ConfigDict(extra="forbid")

    alert_id: str = Field(min_length=3, max_length=64)
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    severity: AlertSeverity
    category: str
    message: str
    status: AlertStatus
    created_at: datetime
    resolved_at: datetime | None = None


class AlertListResponse(BaseModel):
    """Response for ``GET /api/alerts``."""

    model_config = ConfigDict(extra="forbid")

    alerts: list[AlertItem] = Field(default_factory=list)
    total: int = Field(ge=0)


# ---------------------------------------------------------------------------
# Multi-Agent Collaboration
# ---------------------------------------------------------------------------


class AgentRunSummary(BaseModel):
    """Summary item for ``GET /api/agents/runs``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: str = Field(min_length=3, max_length=64)
    query: str
    mode: RunMode
    step_count: int = Field(ge=0, le=MAX_AGENT_STEPS)
    max_steps: int = Field(default=MAX_AGENT_STEPS, ge=1, le=MAX_AGENT_STEPS)
    offline_fallback: bool
    total_latency_ms: float = Field(ge=0.0)
    created_at: datetime

    @model_validator(mode="after")
    def _enforce_summary_step_guardrails(self) -> AgentRunSummary:
        if self.step_count > self.max_steps:
            raise ValueError(
                f"step_count ({self.step_count}) cannot exceed max_steps ({self.max_steps})."
            )
        return self


class AgentRunListResponse(BaseModel):
    """Response for ``GET /api/agents/runs``."""

    model_config = ConfigDict(extra="forbid")

    runs: list[AgentRunSummary] = Field(default_factory=list)
    total: int = Field(ge=0)


class AgentRunDetailResponse(BaseModel):
    """Response for ``GET /api/agents/runs/{run_id}``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: str = Field(min_length=3, max_length=64)
    query: str
    mode: RunMode
    step_count: int = Field(ge=0, le=MAX_AGENT_STEPS)
    max_steps: int = Field(default=MAX_AGENT_STEPS, ge=1, le=MAX_AGENT_STEPS)
    offline_fallback: bool
    final_answer: str
    route: list[AgentStepTrace] = Field(default_factory=list)
    citations: list[SopDocChunk] = Field(default_factory=list)
    pending_approvals: list[PendingApprovalResult] = Field(default_factory=list)
    total_latency_ms: float = Field(ge=0.0)
    created_at: datetime

    @model_validator(mode="after")
    def _enforce_detail_step_guardrails(self) -> AgentRunDetailResponse:
        if self.step_count > self.max_steps:
            raise ValueError(
                f"step_count ({self.step_count}) cannot exceed max_steps ({self.max_steps})."
            )
        if len(self.route) != self.step_count:
            raise ValueError(
                f"route length ({len(self.route)}) must equal step_count ({self.step_count})."
            )
        return self


# ---------------------------------------------------------------------------
# Human-in-the-Loop Approval Workflow
# ---------------------------------------------------------------------------


class ApprovalItem(BaseModel):
    """Approval queue item returned by ``GET /api/approvals``.

    ``target_id`` follows the frozen semantics:
    - ``draft_workorder``: draft ``workorder_id`` (with full draft in ``payload``)
    - ``request_status_change``: existing ``workorder_id``
    - ``request_shutdown_advice``: target ``device_id``
    """

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(min_length=3, max_length=64)
    run_id: str | None = Field(default=None, min_length=3, max_length=64)
    action_type: ApprovalActionType
    target_id: str
    caller_agent: str
    tool_name: str
    payload: dict[str, Any] = Field(default_factory=dict)
    summary: str
    status: ApprovalStatus
    reviewer: str | None = None
    review_comment: str | None = None
    created_at: datetime
    decided_at: datetime | None = None


class ApprovalListResponse(BaseModel):
    """Response for ``GET /api/approvals``."""

    model_config = ConfigDict(extra="forbid")

    approvals: list[ApprovalItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class ApprovalDecisionRequest(BaseModel):
    """Request body for ``POST /api/approvals/{approval_id}/decision``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["approved", "rejected"]
    reviewer: str = Field(min_length=1, max_length=64)
    comment: str | None = Field(default=None, max_length=1000)


class ApprovalDecisionResponse(BaseModel):
    """Response body for ``POST /api/approvals/{approval_id}/decision``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    approval_id: str = Field(min_length=3, max_length=64)
    status: Literal["approved", "rejected"]
    action_type: ApprovalActionType
    target_id: str = Field(min_length=1, max_length=64)
    reviewer: str = Field(min_length=1, max_length=64)
    review_comment: str | None = None
    decided_at: datetime = Field(default_factory=utc_now)
    executed_effect: str | None = None


# ---------------------------------------------------------------------------
# MCP Server Hot-Plug Status
# ---------------------------------------------------------------------------


class McpServerStatusItem(BaseModel):
    """Status descriptor for a single MCP server."""

    model_config = ConfigDict(extra="forbid")

    server_name: McpServerName
    enabled: bool
    access_level: Literal["read_only", "read_write_guarded"]
    tools: list[str] = Field(default_factory=list)
    description: str


class McpServerListResponse(BaseModel):
    """Response for ``GET /api/mcp/servers``."""

    model_config = ConfigDict(extra="forbid")

    servers: list[McpServerStatusItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class McpServerToggleRequest(BaseModel):
    """Request body for ``POST /api/mcp/servers/{server_name}/toggle``."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


class McpServerToggleResponse(BaseModel):
    """Response body for ``POST /api/mcp/servers/{server_name}/toggle``."""

    model_config = ConfigDict(extra="forbid")

    server_name: McpServerName
    enabled: bool
    tools: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)


# ---------------------------------------------------------------------------
# Extended Contracts: Auth/RBAC, Production Lines, Custom Devices & Unified Ingest
# ---------------------------------------------------------------------------


class UserItem(BaseModel):
    """Public user account view (never exposes ``password_hash``)."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=3, max_length=64)
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    role: UserRole
    is_active: bool = True
    created_at: datetime


class LoginRequest(BaseModel):
    """Request body for ``POST /api/auth/login``."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    """Response body for ``POST /api/auth/login``."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)
    expires_at: datetime
    user: UserItem
    permissions: list[str] = Field(default_factory=list)


class LogoutResponse(BaseModel):
    """Response body for ``POST /api/auth/logout``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    message: str = "Logged out."


class AuthMeResponse(BaseModel):
    """Response body for ``GET /api/auth/me``."""

    model_config = ConfigDict(extra="forbid")

    auth_required: bool
    authenticated: bool
    user: UserItem | None = None
    permissions: list[str] = Field(default_factory=list)


class UserListResponse(BaseModel):
    """Response body for ``GET /api/users``."""

    model_config = ConfigDict(extra="forbid")

    users: list[UserItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class UserCreateRequest(BaseModel):
    """Request body for ``POST /api/users``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=6, max_length=128)
    role: UserRole = UserRole.VIEWER
    is_active: bool = True


class UserUpdateRequest(BaseModel):
    """Request body for ``PATCH /api/users/{user_id}``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    role: UserRole | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=6, max_length=128)


class UserDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/users/{user_id}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    deleted_user_id: str


class ProductionLineItem(BaseModel):
    """Production line summary returned by ``GET /api/lines``."""

    model_config = ConfigDict(extra="forbid")

    line_id: str = Field(pattern=LINE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    location: str = ""
    created_at: datetime
    device_count: int = Field(default=0, ge=0)
    online_count: int = Field(default=0, ge=0)
    alert_count: int = Field(default=0, ge=0)
    fault_count: int = Field(default=0, ge=0)


class ProductionLineListResponse(BaseModel):
    """Response body for ``GET /api/lines``."""

    model_config = ConfigDict(extra="forbid")

    lines: list[ProductionLineItem] = Field(default_factory=list)
    total: int = Field(ge=0)


class ProductionLineCreateRequest(BaseModel):
    """Request body for ``POST /api/lines``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    line_id: str = Field(pattern=LINE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    location: str = Field(default="", max_length=128)


class ProductionLineDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/lines/{line_id}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    deleted_line_id: str


class DeviceCreateRequest(BaseModel):
    """Request body for ``POST /api/devices``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_type: str = Field(min_length=1, max_length=64)
    status: DeviceStatus = DeviceStatus.RUNNING
    protocol: DeviceProtocol = "mqtt"
    simulator_enabled: bool = True
    mqtt_topic: str | None = Field(default=None, pattern=MQTT_TOPIC_PATTERN)
    temp_threshold: float | None = Field(default=None, gt=0.0, le=250.0)
    vibration_threshold: float | None = Field(default=None, gt=0.0, le=100.0)
    current_threshold: float | None = Field(default=None, gt=0.0, le=500.0)
    rpm_min_threshold: float | None = Field(default=None, ge=0.0, le=30000.0)
    rpm_max_threshold: float | None = Field(default=None, gt=0.0, le=30000.0)

    @model_validator(mode="after")
    def _validate_rpm_range_and_topic(self) -> DeviceCreateRequest:
        if (
            self.rpm_min_threshold is not None
            and self.rpm_max_threshold is not None
            and self.rpm_min_threshold >= self.rpm_max_threshold
        ):
            raise ValueError("rpm_min_threshold must be strictly less than rpm_max_threshold.")
        if self.mqtt_topic is not None and ("+" in self.mqtt_topic or "#" in self.mqtt_topic):
            raise ValueError("mqtt_topic must not contain MQTT wildcards '+' or '#'.")
        return self


class DeviceUpdateRequest(BaseModel):
    """Request body for ``PATCH /api/devices/{device_id}``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    name: str | None = Field(default=None, min_length=1, max_length=128)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    device_type: str | None = Field(default=None, min_length=1, max_length=64)
    status: DeviceStatus | None = None
    protocol: DeviceProtocol | None = None
    simulator_enabled: bool | None = None
    mqtt_topic: str | None = Field(default=None, pattern=MQTT_TOPIC_PATTERN)
    temp_threshold: float | None = Field(default=None, gt=0.0, le=250.0)
    vibration_threshold: float | None = Field(default=None, gt=0.0, le=100.0)
    current_threshold: float | None = Field(default=None, gt=0.0, le=500.0)
    rpm_min_threshold: float | None = Field(default=None, ge=0.0, le=30000.0)
    rpm_max_threshold: float | None = Field(default=None, gt=0.0, le=30000.0)

    @model_validator(mode="after")
    def _validate_topic_and_range(self) -> DeviceUpdateRequest:
        if (
            self.rpm_min_threshold is not None
            and self.rpm_max_threshold is not None
            and self.rpm_min_threshold >= self.rpm_max_threshold
        ):
            raise ValueError("rpm_min_threshold must be strictly less than rpm_max_threshold.")
        if self.mqtt_topic is not None and ("+" in self.mqtt_topic or "#" in self.mqtt_topic):
            raise ValueError("mqtt_topic must not contain MQTT wildcards '+' or '#'.")
        return self


class DeviceConnectionResponse(BaseModel):
    """Protocol connection credentials & ready-to-run push examples for a device."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    protocol: DeviceProtocol
    http_ingest_url: str
    ingest_token: str
    mqtt_host: str
    mqtt_port: int
    mqtt_topic: str
    curl_example: str
    python_http_example: str
    mqtt_example: str


class DeviceCreatedResponse(BaseModel):
    """Response body for ``POST /api/devices``."""

    model_config = ConfigDict(extra="forbid")

    device: DeviceItem
    ingest_token: str
    connection: DeviceConnectionResponse


class DeviceDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/devices/{device_id}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    deleted_device_id: str


class DeviceTokenRotateResponse(BaseModel):
    """Response body for ``POST /api/devices/{device_id}/rotate-token``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    ingest_token: str
    rotated_at: datetime = Field(default_factory=utc_now)


class HttpTelemetryIngestRequest(BaseModel):
    """Request body for ``POST /api/ingest/http/{device_id}``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    temperature: float = Field(ge=-40.0, le=250.0)
    vibration: float = Field(ge=0.0, le=100.0)
    current: float = Field(ge=0.0, le=500.0)
    rpm: float = Field(ge=0.0, le=30000.0)
    timestamp: datetime | None = None
    status_hint: DeviceStatus | None = None
    extra: dict[str, Any] | None = None


class HttpTelemetryIngestResponse(BaseModel):
    """Response body for ``POST /api/ingest/http/{device_id}``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ok: Literal[True] = True
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    telemetry_record_id: int
    health_score: float = Field(ge=0.0, le=100.0)
    is_anomaly: bool
    alerts_created: list[str] = Field(default_factory=list)
    alerts_updated: list[str] = Field(default_factory=list)
    device_status: DeviceStatus
    ts: datetime


class IngestStatusResponse(BaseModel):
    """Response body for ``GET /api/ingest/status``."""

    model_config = ConfigDict(extra="forbid")

    broker_mode: Literal["embedded", "external", "disabled"]
    mqtt_host: str
    mqtt_port: int
    mqtt_connected: bool
    mqtt_subscriber_active: bool
    live_stream_running: bool
    mqtt_messages_ingested: int = Field(ge=0)
    http_messages_ingested: int = Field(ge=0)
    active_simulated_devices: int = Field(ge=0)
    mqtt_devices: int = Field(ge=0)
    http_devices: int = Field(ge=0)
    last_mqtt_ingest_at: datetime | None = None
    last_http_ingest_at: datetime | None = None


# ---------------------------------------------------------------------------
# Dynamic SOP Knowledge Base Contracts (PR #13)
# ---------------------------------------------------------------------------

KnowledgeFileFormat = Literal["pdf", "docx", "md", "txt"]
KnowledgeScopeType = Literal["device", "device_type", "line", "global"]


class KnowledgeChunkItem(BaseModel):
    """Single indexed text chunk belonging to a SOP document."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1, max_length=128)
    chunk_index: int = Field(ge=0)
    section_title: str = Field(min_length=1, max_length=200)
    content: str
    keywords: list[str] = Field(default_factory=list)
    char_count: int = Field(ge=0)


class KnowledgeDocSummary(BaseModel):
    """Summary metadata for a built-in or dynamic custom SOP document."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=255)
    file_format: KnowledgeFileFormat
    scope_type: KnowledgeScopeType
    device_id: str | None = None
    device_type: str | None = None
    line_id: str | None = None
    scope_label: str = Field(min_length=1, max_length=128)
    description: str = ""
    chunk_count: int = Field(ge=0)
    char_count: int = Field(ge=0)
    is_active: bool = True
    is_builtin: bool = False
    uploaded_by: str = "system"
    created_at: datetime
    updated_at: datetime


class KnowledgeDocListResponse(BaseModel):
    """Response body for ``GET /api/knowledge/docs``."""

    model_config = ConfigDict(extra="forbid")

    total: int = Field(ge=0)
    builtin_count: int = Field(ge=0)
    custom_count: int = Field(ge=0)
    active_chunks: int = Field(ge=0)
    items: list[KnowledgeDocSummary] = Field(default_factory=list)


class KnowledgeDocDetailResponse(KnowledgeDocSummary):
    """Response body for ``GET /api/knowledge/docs/{doc_id}`` including full text and chunks."""

    content_text: str = ""
    chunks: list[KnowledgeChunkItem] = Field(default_factory=list)


class KnowledgeTextCreateRequest(BaseModel):
    """Request body for ``POST /api/knowledge/docs/text``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=2, max_length=200)
    content: str = Field(min_length=1, max_length=500_000)
    file_format: Literal["md", "txt"] = "md"
    scope_type: KnowledgeScopeType = "global"
    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    device_type: str | None = Field(default=None, max_length=64)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    description: str = Field(default="", max_length=1000)


class KnowledgeDocUpdateRequest(BaseModel):
    """Request body for ``PATCH /api/knowledge/docs/{doc_id}``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    scope_type: KnowledgeScopeType | None = None
    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    device_type: str | None = Field(default=None, max_length=64)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    is_active: bool | None = None


class KnowledgeDocDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/knowledge/docs/{doc_id}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    deleted_doc_id: str


class KnowledgeSearchRequest(BaseModel):
    """Request body for ``POST /api/knowledge/search``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=500)
    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    device_type: str | None = Field(default=None, max_length=64)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    top_k: int = Field(default=5, ge=1, le=10)


__all__ = [
    "API_ROUTES",
    "MQTT_TOPIC_PATTERN",
    "USERNAME_PATTERN",
    "AgentRunDetailResponse",
    "AgentRunListResponse",
    "AgentRunSummary",
    "AlertItem",
    "AlertListResponse",
    "ApiErrorResponse",
    "ApprovalDecisionRequest",
    "ApprovalDecisionResponse",
    "ApprovalItem",
    "ApprovalListResponse",
    "AuthMeResponse",
    "CollaborationRequest",
    "CollaborationResponse",
    "DeviceConnectionResponse",
    "DeviceCreateRequest",
    "DeviceCreatedResponse",
    "DeviceDeleteResponse",
    "DeviceItem",
    "DeviceListResponse",
    "DeviceProtocol",
    "DeviceTelemetryResponse",
    "DeviceTokenRotateResponse",
    "DeviceUpdateRequest",
    "HealthResponse",
    "HttpTelemetryIngestRequest",
    "HttpTelemetryIngestResponse",
    "IngestStatusResponse",
    "KnowledgeChunkItem",
    "KnowledgeDocDeleteResponse",
    "KnowledgeDocDetailResponse",
    "KnowledgeDocListResponse",
    "KnowledgeDocSummary",
    "KnowledgeDocUpdateRequest",
    "KnowledgeFileFormat",
    "KnowledgeScopeType",
    "KnowledgeSearchRequest",
    "KnowledgeTextCreateRequest",
    "LoginRequest",
    "LoginResponse",
    "LogoutResponse",
    "McpServerListResponse",
    "McpServerStatusItem",
    "McpServerToggleRequest",
    "McpServerToggleResponse",
    "ProductionLineCreateRequest",
    "ProductionLineDeleteResponse",
    "ProductionLineItem",
    "ProductionLineListResponse",
    "UserCreateRequest",
    "UserDeleteResponse",
    "UserItem",
    "UserListResponse",
    "UserRole",
    "UserUpdateRequest",
]

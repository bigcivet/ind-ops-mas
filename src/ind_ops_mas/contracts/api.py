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
    """Device record returned by ``GET /api/devices``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    name: str
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_type: str
    status: DeviceStatus
    temp_threshold: float
    vibration_threshold: float
    current_threshold: float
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


__all__ = [
    "API_ROUTES",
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
    "CollaborationRequest",
    "CollaborationResponse",
    "DeviceItem",
    "DeviceListResponse",
    "DeviceTelemetryResponse",
    "HealthResponse",
    "McpServerListResponse",
    "McpServerStatusItem",
    "McpServerToggleRequest",
    "McpServerToggleResponse",
]

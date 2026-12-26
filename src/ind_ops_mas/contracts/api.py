"""Frozen Web REST API route definitions and Pydantic v2 request/response contracts."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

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
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.contracts.mcp_tools import (
    McpServerName,
    PendingApprovalResult,
    SopDocChunk,
    TelemetryPoint,
)
from ind_ops_mas.security import (
    UserRole,
    validate_custom_http_headers,
    validate_strict_network_hostname,
)
from ind_ops_mas.thing_model import (
    BUILTIN_METRIC_SPEC_BY_KEY,
    MAX_CUSTOM_METRICS_PER_DEVICE,
    MAX_METRIC_RULES_PER_DEVICE,
    METRIC_KEY_PATTERN,
    extract_extra_metrics,
    validate_metric_key,
    validate_safe_text_field,
)

USERNAME_PATTERN: Final[str] = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,31}$"
MQTT_TOPIC_PATTERN: Final[str] = r"^[a-zA-Z0-9/_.-]{1,256}$"
MCP_SERVER_NAME_PATTERN: Final[str] = r"^[a-z0-9][a-z0-9_-]{1,63}$"
MAX_HTTP_TELEMETRY_BODY_BYTES: Final[int] = 65_536
MAX_HTTP_TELEMETRY_EXTRA_KEYS: Final[int] = 128
DeviceProtocol = Literal["mqtt", "http", "http_pull"]
MqttBrokerMode = Literal["platform", "custom"]
ExternalMqttConnectionState = Literal["idle", "connecting", "connected", "error"]
PublicEndpointSource = Literal["custom", "env", "default"]
McpTransportType = Literal["streamable_http", "http_jsonrpc", "sse"]
McpPermissionMode = Literal["read_only", "hitl_write"]
McpHealthStatus = Literal["unknown", "online", "error"]
LlmProvider = Literal["deepseek", "qwen", "openai", "siliconflow", "ollama", "custom"]
LlmConfigSource = Literal["custom", "env", "offline"]
MetricSource = Literal["builtin", "custom", "discovered"]
RuleSeverity = Literal["warning", "critical"]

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
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_source: LlmConfigSource | None = None
    timestamp: datetime = Field(default_factory=utc_now)


class DeviceMetricRuleInput(BaseModel):
    """Single dynamic metric threshold rule submitted via ``POST/PATCH /api/devices``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    metric_key: str = Field(min_length=2, max_length=48)
    label: str = Field(min_length=1, max_length=64)
    unit: str = Field(default="", max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity = "warning"
    enabled: bool = True
    precision: int = Field(default=1, ge=0, le=3)
    visible: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=10000)

    @model_validator(mode="before")
    @classmethod
    def _accept_display_name_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "label" not in data and "display_name" in data:
            copied = dict(data)
            copied["label"] = copied.pop("display_name")
            return copied
        return data

    @field_validator("metric_key")
    @classmethod
    def _validate_rule_metric_key(cls, value: str) -> str:
        return validate_metric_key(value, allow_builtin=True)

    @field_validator("label")
    @classmethod
    def _validate_rule_label(cls, value: str) -> str:
        return validate_safe_text_field(value, field_name="label", max_len=64, allow_empty=False)

    @field_validator("unit")
    @classmethod
    def _validate_rule_unit(cls, value: str) -> str:
        return validate_safe_text_field(value, field_name="unit", max_len=24, allow_empty=True)

    @field_validator("min_threshold", "max_threshold", "precision", "sort_order", mode="before")
    @classmethod
    def _reject_bool_numbers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Numeric threshold field must not be a boolean."
            )
        if isinstance(value, int):
            try:
                num = float(value)
            except (OverflowError, ValueError) as exc:
                raise ValueError("Numeric threshold field must be finite.") from exc
            if not math.isfinite(num):
                raise ValueError("Numeric threshold field must be finite.")
        return value

    @model_validator(mode="after")
    def _validate_rule_bounds(self) -> DeviceMetricRuleInput:
        if (
            self.min_threshold is not None
            and self.max_threshold is not None
            and self.min_threshold >= self.max_threshold
        ):
            raise ValueError("min_threshold must be strictly less than max_threshold.")
        builtin_limits: dict[str, tuple[float, float]] = {
            "temperature": (-40.0, 250.0),
            "vibration": (0.0, 100.0),
            "current": (0.0, 500.0),
            "rpm": (0.0, 30000.0),
        }
        if self.metric_key in builtin_limits:
            lo, hi = builtin_limits[self.metric_key]
            if self.min_threshold is not None and not (lo <= self.min_threshold <= hi):
                raise ValueError(
                    f"Built-in metric '{self.metric_key}' min_threshold must be within [{lo}, {hi}]."
                )
            if self.max_threshold is not None and not (0.0 < self.max_threshold <= hi):
                raise ValueError(
                    f"Built-in metric '{self.metric_key}' max_threshold must be within (0, {hi}]."
                )
        return self


class DeviceMetricRuleItem(BaseModel):
    """Serialized dynamic metric threshold rule returned on devices & templates."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric_key: str = Field(pattern=METRIC_KEY_PATTERN)
    label: str = Field(min_length=1, max_length=64)
    unit: str = Field(default="", max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity = "warning"
    enabled: bool = True
    is_builtin: bool = False
    precision: int = Field(default=1, ge=0, le=3)
    visible: bool = True
    source: MetricSource = "custom"
    sort_order: int = 100


class CommonMetricPresetItem(BaseModel):
    """Quick-pick industrial custom metric preset descriptor."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric_key: str = Field(pattern=METRIC_KEY_PATTERN)
    label: str = Field(min_length=1, max_length=64)
    unit: str = Field(default="", max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity = "warning"
    precision: int = Field(default=1, ge=0, le=3)


class DeviceTypeMetricTemplateItem(BaseModel):
    """Recommended metric rule template bundle for a single industrial device type."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_type: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=128)
    description: str = ""
    matched_preset: str = Field(min_length=1, max_length=64)
    is_fallback: bool = False
    rules: list[DeviceMetricRuleItem] = Field(default_factory=list)


class DeviceTypeTemplateListResponse(BaseModel):
    """Response body for ``GET /api/ingest/metric-templates`` and ``GET /api/device-types``."""

    model_config = ConfigDict(extra="forbid")

    templates: list[DeviceTypeMetricTemplateItem] = Field(default_factory=list)
    common_custom_metrics: list[CommonMetricPresetItem] = Field(default_factory=list)
    resolved_template: DeviceTypeMetricTemplateItem | None = None


class DeviceItem(BaseModel):
    """Device record returned by ``GET /api/devices`` (never leaks secrets or passwords)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    name: str
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_type: str
    status: DeviceStatus
    protocol: DeviceProtocol = "mqtt"
    mqtt_topic: str | None = None
    mqtt_broker_mode: MqttBrokerMode = "platform"
    mqtt_broker_host: str | None = None
    mqtt_broker_port: int | None = None
    mqtt_use_tls: bool = False
    mqtt_username: str | None = None
    has_mqtt_password: bool = False
    external_mqtt_status: ExternalMqttConnectionState | None = None
    external_mqtt_error: str | None = None
    http_pull_url: str | None = None
    http_pull_interval_sec: int = 5
    http_pull_headers: dict[str, str] = Field(default_factory=dict)
    http_pull_last_at: datetime | None = None
    http_pull_last_status_code: int | None = None
    http_pull_last_latency_ms: float | None = None
    http_pull_last_ok: bool | None = None
    http_pull_last_error: str | None = None
    simulator_enabled: bool = True
    temp_threshold: float
    vibration_threshold: float
    current_threshold: float
    rpm_min_threshold: float | None = None
    rpm_max_threshold: float | None = None
    metric_rules: list[DeviceMetricRuleItem] = Field(default_factory=list)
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
    archived_at: datetime | None = None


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


class McpDiscoveredToolItem(BaseModel):
    """Single discovered tool descriptor returned by an external or built-in MCP server."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


class McpServerStatusItem(BaseModel):
    """Status descriptor for a single built-in or external custom MCP server."""

    model_config = ConfigDict(extra="forbid")

    server_name: McpServerName | str
    enabled: bool
    access_level: Literal["read_only", "read_write_guarded"]
    tools: list[str] = Field(default_factory=list)
    description: str
    is_builtin: bool = True
    display_name: str | None = None
    transport: Literal["builtin", "streamable_http", "http_jsonrpc", "sse"] = "builtin"
    endpoint_url: str | None = None
    permission_mode: McpPermissionMode | None = None
    auth_configured: bool = False
    auth_header_name: str | None = None
    auth_token_mask: str = ""
    discovered_tools: list[McpDiscoveredToolItem] = Field(default_factory=list)
    last_health_status: McpHealthStatus = "unknown"
    last_health_message: str = ""
    last_checked_at: datetime | None = None

    @field_validator("server_name", mode="before")
    @classmethod
    def _coerce_builtin_server_name(cls, value: Any) -> Any:
        if isinstance(value, McpServerName):
            return value
        if isinstance(value, str):
            try:
                return McpServerName(value)
            except ValueError:
                return value
        return value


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

    server_name: McpServerName | str
    enabled: bool
    tools: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("server_name", mode="before")
    @classmethod
    def _coerce_builtin_toggle_name(cls, value: Any) -> Any:
        if isinstance(value, McpServerName):
            return value
        if isinstance(value, str):
            try:
                return McpServerName(value)
            except ValueError:
                return value
        return value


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
    mqtt_broker_mode: MqttBrokerMode = "platform"
    mqtt_broker_host: str | None = Field(default=None, max_length=255)
    mqtt_broker_port: int | None = Field(default=None, ge=1, le=65535)
    mqtt_use_tls: bool = False
    mqtt_username: str | None = Field(default=None, max_length=128)
    mqtt_password: str | None = Field(default=None, max_length=512)
    http_pull_url: str | None = Field(default=None, max_length=2048)
    http_pull_interval_sec: int = Field(default=5, ge=2, le=3600)
    http_pull_headers: dict[str, str] | None = None
    temp_threshold: float | None = Field(default=None, gt=0.0, le=250.0)
    vibration_threshold: float | None = Field(default=None, gt=0.0, le=100.0)
    current_threshold: float | None = Field(default=None, gt=0.0, le=500.0)
    rpm_min_threshold: float | None = Field(default=None, ge=0.0, le=30000.0)
    rpm_max_threshold: float | None = Field(default=None, gt=0.0, le=30000.0)
    metric_rules: list[DeviceMetricRuleInput] | None = Field(
        default=None,
        max_length=MAX_METRIC_RULES_PER_DEVICE,
    )

    @field_validator("mqtt_broker_port", "http_pull_interval_sec", mode="before")
    @classmethod
    def _reject_bool_int_fields(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Integer configuration field must not be a boolean."
            )
        return value

    @field_validator("mqtt_broker_host", "http_pull_url", mode="before")
    @classmethod
    def _reject_ctrl_before_strip(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "URL/host configuration must be a string."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("URL/host configuration must not contain control characters.")
        cleaned = value.strip()
        return cleaned or None

    @field_validator("http_pull_headers", mode="before")
    @classmethod
    def _validate_pull_headers_before_strip(cls, value: Any) -> Any:
        if value is None:
            return None
        return validate_custom_http_headers(value)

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
        if self.mqtt_broker_host is not None:
            self.mqtt_broker_host = validate_strict_network_hostname(self.mqtt_broker_host)
        if self.protocol == "mqtt" and self.mqtt_broker_mode == "custom":
            if not self.mqtt_broker_host:
                raise ValueError("Custom external MQTT broker mode requires mqtt_broker_host.")
            if self.mqtt_broker_port is None:
                self.mqtt_broker_port = 8883 if self.mqtt_use_tls else 1883
        if self.protocol == "http_pull":
            if not self.http_pull_url:
                raise ValueError("HTTP Pull protocol requires http_pull_url.")
            self.simulator_enabled = False
        if self.metric_rules is not None:
            seen_keys: set[str] = set()
            non_builtin_count = 0
            for rule in self.metric_rules:
                if rule.metric_key in seen_keys:
                    raise ValueError(
                        f"Duplicate metric_key '{rule.metric_key}' in metric_rules."
                    )
                seen_keys.add(rule.metric_key)
                if rule.metric_key not in BUILTIN_METRIC_SPEC_BY_KEY:
                    non_builtin_count += 1
            if non_builtin_count > MAX_CUSTOM_METRICS_PER_DEVICE:
                raise ValueError(
                    f"metric_rules allows at most {MAX_CUSTOM_METRICS_PER_DEVICE} custom metrics per device."
                )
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
    mqtt_broker_mode: MqttBrokerMode | None = None
    mqtt_broker_host: str | None = Field(default=None, max_length=255)
    mqtt_broker_port: int | None = Field(default=None, ge=1, le=65535)
    mqtt_use_tls: bool | None = None
    mqtt_username: str | None = Field(default=None, max_length=128)
    mqtt_password: str | None = Field(default=None, max_length=512)
    clear_mqtt_password: bool = False
    http_pull_url: str | None = Field(default=None, max_length=2048)
    http_pull_interval_sec: int | None = Field(default=None, ge=2, le=3600)
    http_pull_headers: dict[str, str] | None = None
    temp_threshold: float | None = Field(default=None, gt=0.0, le=250.0)
    vibration_threshold: float | None = Field(default=None, gt=0.0, le=100.0)
    current_threshold: float | None = Field(default=None, gt=0.0, le=500.0)
    rpm_min_threshold: float | None = Field(default=None, ge=0.0, le=30000.0)
    rpm_max_threshold: float | None = Field(default=None, gt=0.0, le=30000.0)
    metric_rules: list[DeviceMetricRuleInput] | None = Field(
        default=None,
        max_length=MAX_METRIC_RULES_PER_DEVICE,
    )

    @field_validator("mqtt_broker_port", "http_pull_interval_sec", mode="before")
    @classmethod
    def _reject_bool_int_fields(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Integer configuration field must not be a boolean."
            )
        return value

    @field_validator("mqtt_broker_host", "http_pull_url", mode="before")
    @classmethod
    def _reject_ctrl_before_strip(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "URL/host configuration must be a string."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("URL/host configuration must not contain control characters.")
        cleaned = value.strip()
        return cleaned or None

    @field_validator("http_pull_headers", mode="before")
    @classmethod
    def _validate_pull_headers_before_strip(cls, value: Any) -> Any:
        if value is None:
            return None
        return validate_custom_http_headers(value)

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
        if self.mqtt_broker_host is not None:
            self.mqtt_broker_host = validate_strict_network_hostname(self.mqtt_broker_host)
        if self.metric_rules is not None:
            seen_keys: set[str] = set()
            non_builtin_count = 0
            for rule in self.metric_rules:
                if rule.metric_key in seen_keys:
                    raise ValueError(
                        f"Duplicate metric_key '{rule.metric_key}' in metric_rules."
                    )
                seen_keys.add(rule.metric_key)
                if rule.metric_key not in BUILTIN_METRIC_SPEC_BY_KEY:
                    non_builtin_count += 1
            if non_builtin_count > MAX_CUSTOM_METRICS_PER_DEVICE:
                raise ValueError(
                    f"metric_rules allows at most {MAX_CUSTOM_METRICS_PER_DEVICE} custom metrics per device."
                )
        return self


class DeviceConnectionResponse(BaseModel):
    """Protocol connection credentials & ready-to-run push/pull details for a device."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    protocol: DeviceProtocol
    http_ingest_url: str
    ingest_token: str
    mqtt_host: str
    mqtt_port: int
    mqtt_topic: str
    mqtt_broker_mode: MqttBrokerMode = "platform"
    mqtt_use_tls: bool = False
    mqtt_username: str | None = None
    has_mqtt_password: bool = False
    external_mqtt_status: ExternalMqttConnectionState | None = None
    external_mqtt_error: str | None = None
    http_pull_url: str | None = None
    http_pull_interval_sec: int = 5
    http_pull_headers: dict[str, str] = Field(default_factory=dict)
    http_pull_last_at: datetime | None = None
    http_pull_last_status_code: int | None = None
    http_pull_last_latency_ms: float | None = None
    http_pull_last_ok: bool | None = None
    http_pull_last_error: str | None = None
    public_endpoints_source: PublicEndpointSource = "default"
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
    """Request body for ``POST /api/ingest/http/{device_id}``.

    Supports both the 4 core telemetry fields and arbitrary extension numeric
    metrics inside ``extra`` or top-level unknown keys for IIoT auto-discovery.
    """

    model_config = ConfigDict(extra="allow", allow_inf_nan=False)

    temperature: float | None = Field(default=None, ge=-40.0, le=250.0)
    vibration: float | None = Field(default=None, ge=0.0, le=100.0)
    current: float | None = Field(default=None, ge=0.0, le=500.0)
    rpm: float | None = Field(default=None, ge=0.0, le=30000.0)
    timestamp: datetime | None = None
    status_hint: DeviceStatus | None = None
    extra: dict[str, Any] | None = None
    _cached_extra_metrics: dict[str, float] | None = PrivateAttr(default=None)

    @field_validator("temperature", "vibration", "current", "rpm", mode="before")
    @classmethod
    def _reject_bool_core_metrics(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Core telemetry metric must be a finite number, not a boolean."
            )
        if isinstance(value, int):
            try:
                num = float(value)
            except (OverflowError, ValueError) as exc:
                raise ValueError("Core telemetry metric must be a finite number.") from exc
            if not math.isfinite(num):
                raise ValueError("Core telemetry metric must be a finite number.")
        return value

    @model_validator(mode="after")
    def _validate_metrics_presence_and_finiteness(self) -> HttpTelemetryIngestRequest:
        total_extra_keys = (len(self.extra) if isinstance(self.extra, dict) else 0) + (
            len(self.model_extra) if isinstance(self.model_extra, dict) else 0
        )
        if total_extra_keys > MAX_HTTP_TELEMETRY_EXTRA_KEYS:
            raise ValueError(
                f"Telemetry payload exceeds maximum allowed extension keys ({MAX_HTTP_TELEMETRY_EXTRA_KEYS})."
            )

        for container in (self.extra, self.model_extra):
            if isinstance(container, dict):
                for val in container.values():
                    if isinstance(val, bool):
                        continue
                    if isinstance(val, float):
                        if not math.isfinite(val):
                            raise ValueError(
                                "Telemetry extension metric values must be finite numbers."
                            )
                    elif isinstance(val, int):
                        try:
                            num = float(val)
                        except (OverflowError, ValueError) as exc:
                            raise ValueError(
                                "Telemetry extension metric values must be finite numbers."
                            ) from exc
                        if not math.isfinite(num):
                            raise ValueError(
                                "Telemetry extension metric values must be finite numbers."
                            )

        has_core = any(
            getattr(self, field_name) is not None
            for field_name in ("temperature", "vibration", "current", "rpm")
        )
        sanitized_extra = extract_extra_metrics(self.extra, top_level=self.model_extra)
        self._cached_extra_metrics = sanitized_extra
        if not has_core and not sanitized_extra:
            raise ValueError(
                "Telemetry payload must provide at least one core metric or valid numeric extra metric."
            )
        return self

    def provided_core_metrics(self) -> set[str]:
        """Return the subset of core metric names explicitly provided in this request."""
        return {
            field_name
            for field_name in ("temperature", "vibration", "current", "rpm")
            if getattr(self, field_name) is not None
        }

    def resolved_extra_metrics(self) -> dict[str, float]:
        """Return sanitized finite numeric extension metrics merged from top-level and ``extra``."""
        if self._cached_extra_metrics is None:
            self._cached_extra_metrics = extract_extra_metrics(
                self.extra,
                top_level=self.model_extra,
            )
        return dict(self._cached_extra_metrics)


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
    http_pull_devices: int = Field(default=0, ge=0)
    custom_mqtt_devices: int = Field(default=0, ge=0)
    external_mqtt_connected: int = Field(default=0, ge=0)
    last_mqtt_ingest_at: datetime | None = None
    last_http_ingest_at: datetime | None = None


class PublicIngestEndpointsResponse(BaseModel):
    """Response body for ``GET/PUT /api/ingest/public-endpoints``."""

    model_config = ConfigDict(extra="forbid")

    public_http_base_url: str | None = None
    public_mqtt_host: str | None = None
    public_mqtt_port: int | None = None
    public_mqtt_use_tls: bool = False
    effective_http_base_url: str
    effective_mqtt_host: str
    effective_mqtt_port: int
    effective_mqtt_use_tls: bool = False
    source: PublicEndpointSource = "default"
    updated_by: str | None = None
    updated_at: datetime | None = None


class PublicIngestEndpointsUpdateRequest(BaseModel):
    """Request body for ``PUT /api/ingest/public-endpoints`` (admin only)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    public_http_base_url: str | None = Field(default=None, max_length=2048)
    public_mqtt_host: str | None = Field(default=None, max_length=255)
    public_mqtt_port: int | None = Field(default=None, ge=1, le=65535)
    public_mqtt_use_tls: bool = False

    @field_validator("public_mqtt_port", mode="before")
    @classmethod
    def _reject_bool_port(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "public_mqtt_port must be an integer between 1 and 65535."
            )
        if value == "":
            return None
        return value

    @field_validator("public_http_base_url", "public_mqtt_host", mode="before")
    @classmethod
    def _reject_ctrl_before_strip(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Endpoint field must be a string."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("Endpoint field must not contain CR/LF or control characters.")
        cleaned = value.strip()
        return cleaned or None


class HttpPullNowResponse(BaseModel):
    """Response body for ``POST /api/devices/{device_id}/pull-now``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ok: bool
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    status_code: int | None = None
    latency_ms: float = Field(ge=0.0)
    pulled_at: datetime
    telemetry_record_id: int | None = None
    health_score: float | None = Field(default=None, ge=0.0, le=100.0)
    is_anomaly: bool | None = None
    alerts_created: list[str] = Field(default_factory=list)
    alerts_updated: list[str] = Field(default_factory=list)
    device_status: DeviceStatus
    error: str | None = None
    truncated: bool = False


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


# ---------------------------------------------------------------------------
# Open Extensions Center: Custom External MCP Servers & Hot-Reload LLM Config (PR #15)
# ---------------------------------------------------------------------------


class CustomMcpServerCreateRequest(BaseModel):
    """Request body for ``POST /api/mcp/servers``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    server_name: str = Field(pattern=MCP_SERVER_NAME_PATTERN)
    display_name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    transport: McpTransportType = "streamable_http"
    endpoint_url: str = Field(min_length=1, max_length=2048)
    permission_mode: McpPermissionMode = "read_only"
    auth_header_name: str = Field(default="Authorization", min_length=1, max_length=64)
    auth_token: str | None = Field(default=None, max_length=2048)
    enabled: bool = True


class CustomMcpServerUpdateRequest(BaseModel):
    """Request body for ``PATCH /api/mcp/servers/{server_name}``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    display_name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    transport: McpTransportType | None = None
    endpoint_url: str | None = Field(default=None, min_length=1, max_length=2048)
    permission_mode: McpPermissionMode | None = None
    auth_header_name: str | None = Field(default=None, min_length=1, max_length=64)
    auth_token: str | None = Field(default=None, max_length=2048)
    clear_auth_token: bool = False
    enabled: bool | None = None


class CustomMcpServerDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/mcp/servers/{server_name}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    deleted_server_name: str


class McpServerTestResponse(BaseModel):
    """Response body for ``POST /api/mcp/servers/{server_name}/test``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    server_name: str
    ok: bool
    status: McpHealthStatus
    latency_ms: float = Field(ge=0.0)
    discovered_tools: list[McpDiscoveredToolItem] = Field(default_factory=list)
    message: str
    checked_at: datetime = Field(default_factory=utc_now)


class LlmProviderPreset(BaseModel):
    """Built-in OpenAI-compatible LLM provider template."""

    model_config = ConfigDict(extra="forbid")

    provider: LlmProvider
    label: str
    default_base_url: str
    default_model: str
    requires_api_key: bool = True
    description: str = ""


class LlmConfigResponse(BaseModel):
    """Masked runtime LLM configuration returned by ``GET/PUT /api/llm/config``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source: LlmConfigSource
    provider: LlmProvider
    base_url: str
    model: str
    timeout_seconds: float = Field(ge=5.0, le=120.0)
    enabled: bool
    offline_fallback: bool
    has_api_key: bool
    api_key_mask: str = ""
    updated_by: str | None = None
    updated_at: datetime | None = None
    presets: list[LlmProviderPreset] = Field(default_factory=list)


class LlmConfigUpdateRequest(BaseModel):
    """Request body for ``PUT /api/llm/config``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    provider: LlmProvider
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=128)
    api_key: str | None = Field(default=None, max_length=2048)
    clear_api_key: bool = False
    timeout_seconds: float = Field(default=30.0, ge=5.0, le=120.0)
    enabled: bool = True


class LlmConfigTestRequest(BaseModel):
    """Optional request body for ``POST /api/llm/config/test`` (tests unsaved or saved config)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    provider: LlmProvider | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    model: str | None = Field(default=None, min_length=1, max_length=128)
    api_key: str | None = Field(default=None, max_length=2048)
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=120.0)


class LlmConfigTestResponse(BaseModel):
    """Response body for ``POST /api/llm/config/test``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ok: bool
    latency_ms: float = Field(ge=0.0)
    provider: LlmProvider
    model: str
    status_code: int | None = None
    message: str


# ---------------------------------------------------------------------------
# Maintenance Workorder Execution Closure Contracts (PR #19)
# ---------------------------------------------------------------------------


class WorkorderContextItem(BaseModel):
    """Enriched maintenance workorder item returned by ``GET /api/workorders`` and actions."""

    model_config = ConfigDict(extra="forbid")

    workorder_id: str = Field(min_length=3, max_length=64)
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    device_name: str
    line_id: str | None = None
    device_status: DeviceStatus
    active_alert_count: int = Field(default=0, ge=0)
    alert_id: str | None = None
    title: str = Field(min_length=1, max_length=200)
    description: str
    priority: WorkorderPriority
    status: WorkorderStatus
    created_by_agent: str
    resolution_notes: str = ""
    replaced_parts: str = ""
    started_by: str | None = None
    started_at: datetime | None = None
    completed_by: str | None = None
    completed_at: datetime | None = None
    sop_doc_id: str | None = None
    created_at: datetime
    updated_at: datetime


class WorkorderListResponse(BaseModel):
    """Response body for ``GET /api/workorders``."""

    model_config = ConfigDict(extra="forbid")

    total: int = Field(ge=0)
    counts: dict[str, int] = Field(default_factory=dict)
    items: list[WorkorderContextItem] = Field(default_factory=list)


class WorkorderStartRequest(BaseModel):
    """Optional empty request body for ``POST /api/workorders/{workorder_id}/start``."""

    model_config = ConfigDict(extra="forbid")


class WorkorderStartResponse(BaseModel):
    """Response body for ``POST /api/workorders/{workorder_id}/start``."""

    model_config = ConfigDict(extra="forbid")

    workorder: WorkorderContextItem


class WorkorderCompleteRequest(BaseModel):
    """Request body for ``POST /api/workorders/{workorder_id}/complete``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    resolution_notes: str = Field(min_length=5, max_length=4000)
    replaced_parts: str = Field(default="", max_length=500)
    restore_device_running: bool = True
    resolve_related_alerts: bool = True
    save_as_sop: bool = False
    sop_title: str | None = Field(default=None, max_length=200)

    @field_validator("resolution_notes", "replaced_parts")
    @classmethod
    def _reject_nul_required_or_default(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Text field must not contain NUL bytes.")
        return value

    @field_validator("sop_title")
    @classmethod
    def _validate_sop_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("sop_title must not contain NUL bytes.")
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) < 2:
            raise ValueError("sop_title must be at least 2 characters when provided.")
        return cleaned


class WorkorderCompleteResponse(BaseModel):
    """Response body for ``POST /api/workorders/{workorder_id}/complete``."""

    model_config = ConfigDict(extra="forbid")

    workorder: WorkorderContextItem
    device_restored: bool
    previous_device_status: DeviceStatus
    current_device_status: DeviceStatus
    resolved_alerts_count: int = Field(ge=0)
    created_sop_doc_id: str | None = None
    created_sop_title: str | None = None


# ---------------------------------------------------------------------------
# IIoT Custom Device Thing-Model Metric Contracts (PR #21)
# ---------------------------------------------------------------------------


class DeviceMetricItem(BaseModel):
    """Single built-in, custom, or auto-discovered thing-model metric descriptor."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric_key: str = Field(pattern=METRIC_KEY_PATTERN)
    display_name: str = Field(min_length=1, max_length=64)
    unit: str = Field(default="", max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity = "warning"
    enabled: bool = True
    precision: int = Field(default=1, ge=0, le=3)
    visible: bool = True
    source: MetricSource
    sort_order: int = 100
    is_builtin: bool = False
    last_value: float | None = None
    last_seen_at: datetime | None = None


class DeviceMetricListResponse(BaseModel):
    """Response body for ``GET /api/devices/{device_id}/metrics``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    total: int = Field(ge=0)
    builtin_count: int = Field(ge=0)
    custom_count: int = Field(ge=0)
    discovered_count: int = Field(ge=0)
    items: list[DeviceMetricItem] = Field(default_factory=list)


class DeviceMetricCreateRequest(BaseModel):
    """Request body for ``POST /api/devices/{device_id}/metrics`` (admin only)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    metric_key: str = Field(min_length=2, max_length=48)
    display_name: str = Field(min_length=1, max_length=64)
    unit: str = Field(default="", max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity = "warning"
    enabled: bool = True
    precision: int = Field(default=1, ge=0, le=3)
    visible: bool = True
    sort_order: int = Field(default=100, ge=0, le=10000)

    @field_validator("metric_key")
    @classmethod
    def _validate_metric_key(cls, value: str) -> str:
        return validate_metric_key(value, allow_builtin=True)

    @field_validator("display_name", "unit")
    @classmethod
    def _reject_nul_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Text field must not contain NUL bytes.")
        return value

    @field_validator("min_threshold", "max_threshold", "precision", "sort_order", mode="before")
    @classmethod
    def _reject_bool_numbers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Numeric field must not be a boolean."
            )
        return value

    @model_validator(mode="after")
    def _validate_threshold_range(self) -> DeviceMetricCreateRequest:
        if (
            self.min_threshold is not None
            and self.max_threshold is not None
            and self.min_threshold >= self.max_threshold
        ):
            raise ValueError("min_threshold must be strictly less than max_threshold.")
        return self


class DeviceMetricUpdateRequest(BaseModel):
    """Request body for ``PATCH /api/devices/{device_id}/metrics/{metric_key}`` (admin only)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    unit: str | None = Field(default=None, max_length=24)
    min_threshold: float | None = None
    max_threshold: float | None = None
    severity: RuleSeverity | None = None
    enabled: bool | None = None
    precision: int | None = Field(default=None, ge=0, le=3)
    visible: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=10000)

    @field_validator("display_name", "unit")
    @classmethod
    def _reject_nul_optional_text(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Text field must not contain NUL bytes.")
        return value

    @field_validator("min_threshold", "max_threshold", "precision", "sort_order", mode="before")
    @classmethod
    def _reject_bool_optional_numbers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(  # noqa: TRY004 - Pydantic v2 only converts ValueError to ValidationError
                "Numeric field must not be a boolean."
            )
        return value

    @model_validator(mode="after")
    def _validate_threshold_range(self) -> DeviceMetricUpdateRequest:
        if (
            self.min_threshold is not None
            and self.max_threshold is not None
            and self.min_threshold >= self.max_threshold
        ):
            raise ValueError("min_threshold must be strictly less than max_threshold.")
        return self


class DeviceMetricDeleteResponse(BaseModel):
    """Response body for ``DELETE /api/devices/{device_id}/metrics/{metric_key}``."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[True] = True
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    deleted_metric_key: str


# ---------------------------------------------------------------------------
# Admin-Only Read-Only Audit Logs Contracts (PR #23)
# ---------------------------------------------------------------------------

AuditLogStatus = Literal["success", "error", "blocked"]


class AuditLogItem(BaseModel):
    """Read-only sanitized audit log entry derived 1:1 from ``AuditLog`` ORM rows."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: int = Field(ge=1)
    trace_id: str
    caller_agent: str
    server_name: str
    tool_name: str
    args_summary: str
    status: AuditLogStatus
    result_summary: str
    error_message: str | None = None
    latency_ms: float = Field(ge=0.0)
    created_at: datetime


class AuditLogListResponse(BaseModel):
    """Response body for ``GET /api/audit-logs`` (admin-only read-only audit trail)."""

    model_config = ConfigDict(extra="forbid")

    items: list[AuditLogItem] = Field(default_factory=list)
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=200)
    offset: int = Field(ge=0, le=100_000)
    available_servers: list[str] = Field(default_factory=list)
    available_agents: list[str] = Field(default_factory=list)
    status_counts: dict[str, int] = Field(default_factory=dict)


__all__ = [
    "API_ROUTES",
    "MAX_HTTP_TELEMETRY_BODY_BYTES",
    "MAX_HTTP_TELEMETRY_EXTRA_KEYS",
    "MCP_SERVER_NAME_PATTERN",
    "METRIC_KEY_PATTERN",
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
    "AuditLogItem",
    "AuditLogListResponse",
    "AuditLogStatus",
    "AuthMeResponse",
    "CollaborationRequest",
    "CollaborationResponse",
    "CommonMetricPresetItem",
    "CustomMcpServerCreateRequest",
    "CustomMcpServerDeleteResponse",
    "CustomMcpServerUpdateRequest",
    "DeviceConnectionResponse",
    "DeviceCreateRequest",
    "DeviceCreatedResponse",
    "DeviceDeleteResponse",
    "DeviceItem",
    "DeviceListResponse",
    "DeviceMetricCreateRequest",
    "DeviceMetricDeleteResponse",
    "DeviceMetricItem",
    "DeviceMetricListResponse",
    "DeviceMetricRuleInput",
    "DeviceMetricRuleItem",
    "DeviceMetricUpdateRequest",
    "DeviceProtocol",
    "DeviceTelemetryResponse",
    "DeviceTokenRotateResponse",
    "DeviceTypeMetricTemplateItem",
    "DeviceTypeTemplateListResponse",
    "DeviceUpdateRequest",
    "ExternalMqttConnectionState",
    "HealthResponse",
    "HttpPullNowResponse",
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
    "LlmConfigResponse",
    "LlmConfigSource",
    "LlmConfigTestRequest",
    "LlmConfigTestResponse",
    "LlmConfigUpdateRequest",
    "LlmProvider",
    "LlmProviderPreset",
    "LoginRequest",
    "LoginResponse",
    "LogoutResponse",
    "McpDiscoveredToolItem",
    "McpHealthStatus",
    "McpPermissionMode",
    "McpServerListResponse",
    "McpServerStatusItem",
    "McpServerTestResponse",
    "McpServerToggleRequest",
    "McpServerToggleResponse",
    "McpTransportType",
    "MetricSource",
    "MqttBrokerMode",
    "ProductionLineCreateRequest",
    "ProductionLineDeleteResponse",
    "ProductionLineItem",
    "ProductionLineListResponse",
    "PublicEndpointSource",
    "PublicIngestEndpointsResponse",
    "PublicIngestEndpointsUpdateRequest",
    "RuleSeverity",
    "UserCreateRequest",
    "UserDeleteResponse",
    "UserItem",
    "UserListResponse",
    "UserRole",
    "UserUpdateRequest",
    "WorkorderCompleteRequest",
    "WorkorderCompleteResponse",
    "WorkorderContextItem",
    "WorkorderListResponse",
    "WorkorderStartRequest",
    "WorkorderStartResponse",
]

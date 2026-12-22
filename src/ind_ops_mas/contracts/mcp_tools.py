"""MCP tool envelope, 3 standard MCP server contracts, and readonly SQL guardrail."""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Final, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ind_ops_mas.contracts.common import (
    DEVICE_ID_PATTERN,
    LINE_ID_PATTERN,
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    DeviceStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)

T = TypeVar("T")

MAX_READONLY_SQL_LIMIT: Final[int] = 50


class SqlGuardrailError(ValueError):
    """Raised when a SQL query violates read-only execution security rules."""


_FORBIDDEN_SQL_KEYWORDS: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|"
    r"ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|TRIGGER|"
    r"EXEC|EXECUTE|LOAD_EXTENSION"
    r")\b",
    flags=re.IGNORECASE,
)
_SELECT_OR_WITH_START: Final[re.Pattern[str]] = re.compile(
    r"^(SELECT|WITH)\b",
    flags=re.IGNORECASE,
)
_SQL_COMMENT_PATTERN: Final[re.Pattern[str]] = re.compile(r"(--|/\*|\*/)")
_LIMIT_OFFSET_COMMA: Final[re.Pattern[str]] = re.compile(
    r"\bLIMIT\s+(\d+)\s*,\s*(\d+)\s*$",
    flags=re.IGNORECASE,
)
_LIMIT_STANDARD: Final[re.Pattern[str]] = re.compile(
    r"\bLIMIT\s+(\d+)(?:\s+OFFSET\s+(\d+))?\s*$",
    flags=re.IGNORECASE,
)
_OUTER_LIMIT_KEYWORD: Final[re.Pattern[str]] = re.compile(
    r"\bLIMIT\b(?!.*\))",
    flags=re.IGNORECASE | re.DOTALL,
)


def validate_readonly_sql(sql: str, *, max_limit: int = MAX_READONLY_SQL_LIMIT) -> str:
    """Validate and normalize a read-only SQL query for safe SQLite execution.

    Enforces:
    - Non-empty single ``SELECT`` or ``WITH`` statement (no stacked statements or comments).
    - Blocks ``INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|PRAGMA|VACUUM`` etc.
    - Ensures an outer ``LIMIT <= max_limit`` (default and hard cap ``50``).
    """
    if not isinstance(max_limit, int) or max_limit < 1 or max_limit > MAX_READONLY_SQL_LIMIT:
        raise SqlGuardrailError(
            f"max_limit must be an integer between 1 and {MAX_READONLY_SQL_LIMIT}."
        )
    if not isinstance(sql, str) or not sql.strip():
        raise SqlGuardrailError("SQL query must be a non-empty string.")

    cleaned = sql.strip()
    if _SQL_COMMENT_PATTERN.search(cleaned):
        raise SqlGuardrailError("SQL comments (-- or /* */) are forbidden in readonly queries.")

    # Allow at most a single trailing semicolon; reject any other semicolon.
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if ";" in cleaned:
        raise SqlGuardrailError("Multiple SQL statements or embedded semicolons are forbidden.")

    if not _SELECT_OR_WITH_START.match(cleaned):
        raise SqlGuardrailError("Only single SELECT or WITH queries are permitted.")

    forbidden_match = _FORBIDDEN_SQL_KEYWORDS.search(cleaned)
    if forbidden_match:
        raise SqlGuardrailError(
            f"Forbidden SQL keyword detected: {forbidden_match.group(1).upper()}"
        )

    comma_limit = _LIMIT_OFFSET_COMMA.search(cleaned)
    if comma_limit:
        offset_val = int(comma_limit.group(1))
        count_val = int(comma_limit.group(2))
        if count_val <= 0:
            raise SqlGuardrailError("LIMIT count must be greater than 0.")
        clamped = min(count_val, max_limit)
        prefix_sql = cleaned[: comma_limit.start()].rstrip()
        return f"{prefix_sql} LIMIT {clamped} OFFSET {offset_val}"

    std_limit = _LIMIT_STANDARD.search(cleaned)
    if std_limit:
        limit_val = int(std_limit.group(1))
        offset_raw = std_limit.group(2)
        if limit_val <= 0:
            raise SqlGuardrailError("LIMIT value must be greater than 0.")
        clamped = min(limit_val, max_limit)
        prefix_sql = cleaned[: std_limit.start()].rstrip()
        if offset_raw is not None:
            return f"{prefix_sql} LIMIT {clamped} OFFSET {int(offset_raw)}"
        return f"{prefix_sql} LIMIT {clamped}"

    if _OUTER_LIMIT_KEYWORD.search(cleaned):
        raise SqlGuardrailError(
            f"Invalid LIMIT clause; expected a positive integer <= {max_limit}."
        )

    return f"{cleaned} LIMIT {max_limit}"


class McpServerName(str, Enum):
    """Canonical identifiers for the 3 standard MCP servers."""

    TELEMETRY = "telemetry-mcp"
    KNOWLEDGE = "knowledge-mcp"
    WORKORDER = "workorder-mcp"


class McpAccessMode(str, Enum):
    """Permission isolation level of an MCP tool."""

    READ_ONLY = "read_only"
    WRITE_REQUIRES_APPROVAL = "write_requires_approval"


class McpToolEnvelope(BaseModel, Generic[T]):
    """Unified response envelope returned by all MCP server tools."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ok: bool
    tool: str = Field(min_length=1, max_length=64)
    data: T | None = None
    error: str | None = None
    latency_ms: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _validate_ok_error_consistency(self) -> McpToolEnvelope[T]:
        if self.ok and self.error is not None:
            raise ValueError("error must be None when ok is True.")
        if not self.ok and (self.error is None or not self.error.strip()):
            raise ValueError("error must be a non-empty message when ok is False.")
        return self


# ---------------------------------------------------------------------------
# 1. telemetry-mcp (Read-only)
# ---------------------------------------------------------------------------


class ListDevicesInput(BaseModel):
    """Input schema for ``telemetry-mcp.list_devices``."""

    model_config = ConfigDict(extra="forbid")

    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    status: DeviceStatus | None = None
    limit: int = Field(default=50, ge=1, le=50)


class DeviceSummary(BaseModel):
    """Device registry item returned by ``list_devices``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    name: str
    line_id: str = Field(pattern=LINE_ID_PATTERN)
    device_type: str
    status: DeviceStatus
    temp_threshold: float
    vibration_threshold: float
    current_threshold: float


class ListDevicesOutput(BaseModel):
    """Output schema for ``telemetry-mcp.list_devices``."""

    model_config = ConfigDict(extra="forbid")

    devices: list[DeviceSummary] = Field(default_factory=list)
    total: int = Field(ge=0)


class GetDeviceTelemetryInput(BaseModel):
    """Input schema for ``telemetry-mcp.get_device_telemetry``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    limit: int = Field(default=20, ge=1, le=50)
    only_anomalies: bool = False


class TelemetryPoint(BaseModel):
    """Single time-series telemetry reading."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: int | None = None
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    ts: datetime
    temperature: float
    vibration: float
    current: float
    rpm: float
    health_score: float = Field(ge=0.0, le=100.0)
    is_anomaly: bool


class GetDeviceTelemetryOutput(BaseModel):
    """Output schema for ``telemetry-mcp.get_device_telemetry``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    records: list[TelemetryPoint] = Field(default_factory=list)
    count: int = Field(ge=0)


class DetectDeviceAnomalyInput(BaseModel):
    """Input schema for ``telemetry-mcp.detect_device_anomaly``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    window_size: int = Field(default=10, ge=1, le=50)


class AnomalyMetricFinding(BaseModel):
    """Per-metric threshold comparison result."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric: str = Field(min_length=1, max_length=64)
    current_value: float
    threshold: float
    exceeded: bool


class DetectDeviceAnomalyOutput(BaseModel):
    """Output schema for ``telemetry-mcp.detect_device_anomaly``."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    is_anomaly: bool
    severity: AlertSeverity
    health_score: float = Field(ge=0.0, le=100.0)
    findings: list[AnomalyMetricFinding] = Field(default_factory=list)
    summary: str = Field(min_length=1, max_length=1000)


class ListActiveAlertsInput(BaseModel):
    """Input schema for ``telemetry-mcp.list_active_alerts``."""

    model_config = ConfigDict(extra="forbid")

    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)
    severity: AlertSeverity | None = None
    limit: int = Field(default=50, ge=1, le=50)


class AlertSummary(BaseModel):
    """Alert summary returned by ``list_active_alerts``."""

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


class ListActiveAlertsOutput(BaseModel):
    """Output schema for ``telemetry-mcp.list_active_alerts``."""

    model_config = ConfigDict(extra="forbid")

    alerts: list[AlertSummary] = Field(default_factory=list)
    total: int = Field(ge=0)


# ---------------------------------------------------------------------------
# 2. knowledge-mcp (Read-only RAG)
# ---------------------------------------------------------------------------


class SearchSopDocsInput(BaseModel):
    """Input schema for ``knowledge-mcp.search_sop_docs``."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=3, ge=1, le=10)
    device_type: str | None = Field(default=None, max_length=64)


class SopDocChunk(BaseModel):
    """Single retrieved SOP knowledge chunk with mandatory citation metadata."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    doc_name: str = Field(min_length=1, max_length=200)
    section: str = Field(min_length=1, max_length=200)
    score: float = Field(ge=0.0, le=1.0)
    excerpt: str = Field(min_length=1, max_length=2000)


class SearchSopDocsOutput(BaseModel):
    """Output schema for ``knowledge-mcp.search_sop_docs``."""

    model_config = ConfigDict(extra="forbid")

    query: str
    results: list[SopDocChunk] = Field(default_factory=list)
    total: int = Field(ge=0)


# ---------------------------------------------------------------------------
# 3. workorder-mcp (Read/Write isolated with mandatory Human-in-the-Loop)
# ---------------------------------------------------------------------------


class ListWorkordersInput(BaseModel):
    """Input schema for ``workorder-mcp.list_workorders`` (read-only)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    status: WorkorderStatus | None = None
    priority: WorkorderPriority | None = None
    limit: int = Field(default=50, ge=1, le=50)


class WorkorderSummary(BaseModel):
    """Compact workorder record returned by ``list_workorders``."""

    model_config = ConfigDict(extra="forbid")

    workorder_id: str = Field(min_length=3, max_length=64)
    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    alert_id: str | None = None
    title: str
    priority: WorkorderPriority
    status: WorkorderStatus
    created_by_agent: str
    created_at: datetime
    updated_at: datetime


class ListWorkordersOutput(BaseModel):
    """Output schema for ``workorder-mcp.list_workorders``."""

    model_config = ConfigDict(extra="forbid")

    workorders: list[WorkorderSummary] = Field(default_factory=list)
    total: int = Field(ge=0)


class GetWorkorderDetailInput(BaseModel):
    """Input schema for ``workorder-mcp.get_workorder_detail`` (read-only)."""

    model_config = ConfigDict(extra="forbid")

    workorder_id: str = Field(min_length=3, max_length=64)


class WorkorderDetail(WorkorderSummary):
    """Full workorder detail including description."""

    description: str


class PendingApprovalResult(BaseModel):
    """Mandatory return contract for ALL controlled write MCP tools.

    Strictly forbids skipping Human-in-the-Loop approval: ``status`` is locked to
    ``"pending_approval"`` and ``requires_human_approval`` is locked to ``True``.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending_approval"] = "pending_approval"
    approval_id: str = Field(min_length=3, max_length=64)
    requires_human_approval: Literal[True] = True
    action_type: ApprovalActionType
    target_id: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1, max_length=1000)
    created_at: datetime = Field(default_factory=utc_now)


class DraftWorkorderInput(BaseModel):
    """Input schema for ``workorder-mcp.draft_workorder`` (controlled write)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=4000)
    priority: WorkorderPriority = WorkorderPriority.MEDIUM
    alert_id: str | None = Field(default=None, min_length=3, max_length=64)
    caller_agent: str = Field(default="operations", min_length=1, max_length=64)


class RequestStatusChangeInput(BaseModel):
    """Input schema for ``workorder-mcp.request_status_change`` (controlled write)."""

    model_config = ConfigDict(extra="forbid")

    workorder_id: str = Field(min_length=3, max_length=64)
    target_status: WorkorderStatus
    reason: str = Field(min_length=3, max_length=1000)
    caller_agent: str = Field(default="operations", min_length=1, max_length=64)


class RequestShutdownAdviceInput(BaseModel):
    """Input schema for ``workorder-mcp.request_shutdown_advice`` (controlled write)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    reason: str = Field(min_length=3, max_length=1000)
    severity: AlertSeverity = AlertSeverity.CRITICAL
    estimated_downtime_minutes: int | None = Field(default=None, ge=1, le=1440)
    caller_agent: str = Field(default="operations", min_length=1, max_length=64)


class McpToolSpec(BaseModel):
    """Static catalog descriptor for a registered MCP tool."""

    model_config = ConfigDict(extra="forbid")

    server: McpServerName
    tool_name: str
    access_mode: McpAccessMode
    description: str


MCP_TOOL_CATALOG: Final[tuple[McpToolSpec, ...]] = (
    McpToolSpec(
        server=McpServerName.TELEMETRY,
        tool_name="list_devices",
        access_mode=McpAccessMode.READ_ONLY,
        description="List registered industrial devices filtered by line or status.",
    ),
    McpToolSpec(
        server=McpServerName.TELEMETRY,
        tool_name="get_device_telemetry",
        access_mode=McpAccessMode.READ_ONLY,
        description="Query recent time-series telemetry records for a specific device.",
    ),
    McpToolSpec(
        server=McpServerName.TELEMETRY,
        tool_name="detect_device_anomaly",
        access_mode=McpAccessMode.READ_ONLY,
        description="Analyze recent telemetry window against device thresholds.",
    ),
    McpToolSpec(
        server=McpServerName.TELEMETRY,
        tool_name="list_active_alerts",
        access_mode=McpAccessMode.READ_ONLY,
        description="List currently open or acknowledged equipment alerts.",
    ),
    McpToolSpec(
        server=McpServerName.KNOWLEDGE,
        tool_name="search_sop_docs",
        access_mode=McpAccessMode.READ_ONLY,
        description="Retrieve relevant maintenance SOP excerpts with citation metadata.",
    ),
    McpToolSpec(
        server=McpServerName.WORKORDER,
        tool_name="list_workorders",
        access_mode=McpAccessMode.READ_ONLY,
        description="List maintenance workorders filtered by device, status, or priority.",
    ),
    McpToolSpec(
        server=McpServerName.WORKORDER,
        tool_name="get_workorder_detail",
        access_mode=McpAccessMode.READ_ONLY,
        description="Get full details of a single maintenance workorder.",
    ),
    McpToolSpec(
        server=McpServerName.WORKORDER,
        tool_name="draft_workorder",
        access_mode=McpAccessMode.WRITE_REQUIRES_APPROVAL,
        description="Submit a draft maintenance workorder to the Human-in-the-Loop approval queue.",
    ),
    McpToolSpec(
        server=McpServerName.WORKORDER,
        tool_name="request_status_change",
        access_mode=McpAccessMode.WRITE_REQUIRES_APPROVAL,
        description="Request a workorder status transition pending human approval.",
    ),
    McpToolSpec(
        server=McpServerName.WORKORDER,
        tool_name="request_shutdown_advice",
        access_mode=McpAccessMode.WRITE_REQUIRES_APPROVAL,
        description="Submit an equipment shutdown recommendation pending human approval.",
    ),
)

__all__ = [
    "MAX_READONLY_SQL_LIMIT",
    "MCP_TOOL_CATALOG",
    "AlertSummary",
    "AnomalyMetricFinding",
    "DetectDeviceAnomalyInput",
    "DetectDeviceAnomalyOutput",
    "DeviceSummary",
    "DraftWorkorderInput",
    "GetDeviceTelemetryInput",
    "GetDeviceTelemetryOutput",
    "GetWorkorderDetailInput",
    "ListActiveAlertsInput",
    "ListActiveAlertsOutput",
    "ListDevicesInput",
    "ListDevicesOutput",
    "ListWorkordersInput",
    "ListWorkordersOutput",
    "McpAccessMode",
    "McpServerName",
    "McpToolEnvelope",
    "McpToolSpec",
    "PendingApprovalResult",
    "RequestShutdownAdviceInput",
    "RequestStatusChangeInput",
    "SearchSopDocsInput",
    "SearchSopDocsOutput",
    "SopDocChunk",
    "SqlGuardrailError",
    "TelemetryPoint",
    "WorkorderDetail",
    "WorkorderSummary",
    "validate_readonly_sql",
]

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
    r"EXEC|EXECUTE|LOAD_EXTENSION|"
    r"RECURSIVE|EXPLAIN|ANALYZE|SAVEPOINT|BEGIN|COMMIT|ROLLBACK|"
    r"ZEROBLOB|RANDOMBLOB"
    r")\b",
    flags=re.IGNORECASE,
)
_FORBIDDEN_PRAGMA_TVF: Final[re.Pattern[str]] = re.compile(
    r"\bPRAGMA_[A-Z0-9_]+\b",
    flags=re.IGNORECASE,
)
_FORBIDDEN_SQLITE_META: Final[re.Pattern[str]] = re.compile(
    r"\bSQLITE_(MASTER|SCHEMA|TEMP_MASTER|TEMP_SCHEMA)\b",
    flags=re.IGNORECASE,
)
_FORBIDDEN_SENSITIVE_IDENTIFIERS: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"USERS|USER_SESSIONS|PASSWORD_HASH|TOKEN_HASH|INGEST_TOKEN|"
    r"MQTT_PASSWORD|HTTP_PULL_HEADERS_JSON|"
    r"LLM_RUNTIME_CONFIGS|CUSTOM_MCP_SERVERS|"
    r"API_KEY_ENCRYPTED|AUTH_TOKEN_ENCRYPTED|API_KEY_MASK|AUTH_TOKEN_MASK"
    r")\b",
    flags=re.IGNORECASE,
)
_FORBIDDEN_IDENT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:PRAGMA_[A-Z0-9_]+|SQLITE_(?:MASTER|SCHEMA|TEMP_MASTER|TEMP_SCHEMA)"
    r"|LOAD_EXTENSION|ZEROBLOB|RANDOMBLOB"
    r"|USERS|USER_SESSIONS|PASSWORD_HASH|TOKEN_HASH|INGEST_TOKEN"
    r"|MQTT_PASSWORD|HTTP_PULL_HEADERS_JSON"
    r"|LLM_RUNTIME_CONFIGS|CUSTOM_MCP_SERVERS"
    r"|API_KEY_ENCRYPTED|AUTH_TOKEN_ENCRYPTED|API_KEY_MASK|AUTH_TOKEN_MASK)$",
    flags=re.IGNORECASE,
)
_SELECT_OR_WITH_START: Final[re.Pattern[str]] = re.compile(
    r"^(SELECT|WITH)\b",
    flags=re.IGNORECASE,
)
_LIMIT_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\bLIMIT\b", flags=re.IGNORECASE)
_OFFSET_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\bOFFSET\b", flags=re.IGNORECASE)
_STRICT_OUTER_LIMIT_RE: Final[re.Pattern[str]] = re.compile(
    r"^LIMIT\s+(\d+)(?:\s+OFFSET\s+(\d+))?$",
    flags=re.IGNORECASE,
)


def _scan_and_mask_sql(sql: str) -> tuple[str, list[int]]:
    """Lexically scan SQL, mask string/identifier literals, reject comments, and track paren depth.

    Returns ``(masked_sql, paren_depths)`` with exact 1:1 character index alignment to ``sql``.
    Inside single-quoted literals (handling ``''`` escapes) and safe quoted identifiers
    (``"..."``, `` `...` ``, ``[...]``), interior characters are replaced by spaces so benign
    values such as ``'%limit%'`` or ``'cnc--01'`` do not trigger false positives, while quoted
    SQLite metadata/PRAGMA identifiers remain blocked.
    """
    n = len(sql)
    masked: list[str] = []
    depths: list[int] = []
    depth = 0
    i = 0

    while i < n:
        ch = sql[i]

        # Single-quoted string literal ('...' with '' escape)
        if ch == "'":
            masked.append("'")
            depths.append(depth)
            i += 1
            closed = False
            while i < n:
                cur = sql[i]
                if cur == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        masked.extend((" ", " "))
                        depths.extend((depth, depth))
                        i += 2
                        continue
                    masked.append("'")
                    depths.append(depth)
                    i += 1
                    closed = True
                    break
                masked.append(" ")
                depths.append(depth)
                i += 1
            if not closed:
                raise SqlGuardrailError("Unterminated string literal in SQL query.")
            continue

        # Quoted identifiers: "...", `...`, [...]
        if ch in ('"', "`", "["):
            close_ch = "]" if ch == "[" else ch
            masked.append(ch)
            depths.append(depth)
            i += 1
            ident_chars: list[str] = []
            closed = False
            while i < n:
                cur = sql[i]
                if cur == close_ch:
                    if close_ch != "]" and i + 1 < n and sql[i + 1] == close_ch:
                        ident_chars.append(cur)
                        masked.extend((" ", " "))
                        depths.extend((depth, depth))
                        i += 2
                        continue
                    masked.append(close_ch)
                    depths.append(depth)
                    i += 1
                    closed = True
                    break
                ident_chars.append(cur)
                masked.append(" ")
                depths.append(depth)
                i += 1
            if not closed:
                raise SqlGuardrailError("Unterminated quoted identifier in SQL query.")
            ident_value = "".join(ident_chars).strip()
            if _FORBIDDEN_IDENT_RE.fullmatch(ident_value):
                raise SqlGuardrailError(
                    f"Forbidden SQLite metadata or PRAGMA identifier detected: {ident_value}"
                )
            continue

        # SQL comments outside literals/identifiers
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            raise SqlGuardrailError("SQL comments (-- or /* */) are forbidden in readonly queries.")
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            raise SqlGuardrailError("SQL comments (-- or /* */) are forbidden in readonly queries.")
        if ch == "*" and i + 1 < n and sql[i + 1] == "/":
            raise SqlGuardrailError("SQL comments (-- or /* */) are forbidden in readonly queries.")

        if ch == "(":
            depth += 1
            masked.append(ch)
            depths.append(depth)
            i += 1
            continue

        if ch == ")":
            if depth <= 0:
                raise SqlGuardrailError("Unbalanced closing parenthesis in SQL query.")
            masked.append(ch)
            depths.append(depth)
            depth -= 1
            i += 1
            continue

        masked.append(ch)
        depths.append(depth)
        i += 1

    if depth != 0:
        raise SqlGuardrailError("Unbalanced parentheses in SQL query.")

    return "".join(masked), depths


def validate_readonly_sql(sql: str, *, max_limit: int = MAX_READONLY_SQL_LIMIT) -> str:
    """Validate and normalize a read-only SQL query for safe SQLite execution.

    Enforces:
    - Strict integer ``max_limit`` in ``1..50`` (rejects booleans such as ``True``).
    - Safe lexical masking of string literals and quoted identifiers to avoid false positives
      on benign values while still blocking quoted SQLite metadata/PRAGMA identifiers.
    - Single ``SELECT`` or ``WITH`` statement with zero SQL comments or stacked semicolons.
    - Blocks mutating/DDL/transaction/DoS keywords, ``PRAGMA_*`` table-valued functions,
      ``RECURSIVE`` CTEs, and ``sqlite_master``/``sqlite_schema`` metadata tables.
    - Validates outer (depth-0) ``LIMIT``/``OFFSET`` clauses strictly as positive integer literals
      and clamps or appends ``LIMIT <= max_limit``.
    """
    if (
        isinstance(max_limit, bool)
        or not isinstance(max_limit, int)
        or max_limit < 1
        or max_limit > MAX_READONLY_SQL_LIMIT
    ):
        raise SqlGuardrailError(
            f"max_limit must be an integer between 1 and {MAX_READONLY_SQL_LIMIT}."
        )
    if not isinstance(sql, str) or not sql.strip():
        raise SqlGuardrailError("SQL query must be a non-empty string.")
    if "\x00" in sql:
        raise SqlGuardrailError("NUL bytes are forbidden in SQL")

    original = sql.strip()
    masked, depths = _scan_and_mask_sql(original)

    # Allow at most a single trailing semicolon outside literals; reject any other semicolon.
    if masked.endswith(";"):
        original = original[:-1].rstrip()
        masked = masked[: len(original)]
        depths = depths[: len(original)]
    if ";" in masked:
        raise SqlGuardrailError("Multiple SQL statements or embedded semicolons are forbidden.")

    if not _SELECT_OR_WITH_START.match(masked):
        raise SqlGuardrailError("Only single SELECT or WITH queries are permitted.")

    forbidden_match = _FORBIDDEN_SQL_KEYWORDS.search(masked)
    if forbidden_match:
        raise SqlGuardrailError(
            f"Forbidden SQL keyword detected: {forbidden_match.group(1).upper()}"
        )

    pragma_tvf_match = _FORBIDDEN_PRAGMA_TVF.search(masked)
    if pragma_tvf_match:
        raise SqlGuardrailError(
            f"Forbidden PRAGMA table-valued function detected: {pragma_tvf_match.group(0)}"
        )

    sqlite_meta_match = _FORBIDDEN_SQLITE_META.search(masked)
    if sqlite_meta_match:
        raise SqlGuardrailError(
            f"Forbidden SQLite metadata table detected: {sqlite_meta_match.group(0)}"
        )

    sensitive_match = _FORBIDDEN_SENSITIVE_IDENTIFIERS.search(masked)
    if sensitive_match:
        raise SqlGuardrailError(
            f"Forbidden sensitive table or credential column detected: {sensitive_match.group(0)}"
        )

    depth0_limits = [m for m in _LIMIT_WORD_RE.finditer(masked) if depths[m.start()] == 0]
    if len(depth0_limits) > 1:
        raise SqlGuardrailError("Multiple outer LIMIT clauses are forbidden.")

    if not depth0_limits:
        depth0_offsets = [m for m in _OFFSET_WORD_RE.finditer(masked) if depths[m.start()] == 0]
        if depth0_offsets:
            raise SqlGuardrailError("Outer OFFSET clause requires a valid outer LIMIT clause.")
        return f"{original} LIMIT {max_limit}"

    limit_start = depth0_limits[0].start()
    tail_masked = masked[limit_start:].strip()
    strict_match = _STRICT_OUTER_LIMIT_RE.fullmatch(tail_masked)
    if not strict_match:
        raise SqlGuardrailError(
            f"Invalid outer LIMIT clause; expected integer LIMIT [OFFSET] <= {max_limit}."
        )

    limit_val = int(strict_match.group(1))
    offset_raw = strict_match.group(2)
    if limit_val <= 0:
        raise SqlGuardrailError("LIMIT value must be greater than 0.")

    clamped = min(limit_val, max_limit)
    prefix_sql = original[:limit_start].rstrip()
    if offset_raw is not None:
        return f"{prefix_sql} LIMIT {clamped} OFFSET {int(offset_raw)}"
    return f"{prefix_sql} LIMIT {clamped}"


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

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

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
    extra: dict[str, float] = Field(default_factory=dict)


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
    display_name: str | None = Field(default=None, max_length=64)
    unit: str | None = Field(default=None, max_length=24)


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
    device_id: str | None = Field(default=None, pattern=DEVICE_ID_PATTERN)
    line_id: str | None = Field(default=None, pattern=LINE_ID_PATTERN)


class SopDocChunk(BaseModel):
    """Single retrieved SOP knowledge chunk with mandatory citation metadata."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    doc_name: str = Field(min_length=1, max_length=200)
    section: str = Field(min_length=1, max_length=200)
    score: float = Field(ge=0.0, le=1.0)
    excerpt: str = Field(min_length=1, max_length=2000)
    doc_id: str | None = Field(default=None, max_length=128)
    scope_type: Literal["device", "device_type", "line", "global"] | None = Field(default=None)
    scope_label: str | None = Field(default=None, max_length=128)
    is_builtin: bool | None = Field(default=None)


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
    """Immutable mandatory return contract for ALL controlled write MCP tools.

    Strictly forbids skipping Human-in-the-Loop approval: ``status`` is locked to
    ``"pending_approval"``, ``requires_human_approval`` is locked to ``True``, and
    the model is frozen against post-instantiation tampering.

    Frozen ``target_id`` semantics by ``action_type``:
    - ``draft_workorder``: newly created draft ``workorder_id`` (persisted in ``workorders``
      with ``status="pending_approval"``; full draft payload stored in ``payload_json``).
    - ``request_status_change``: existing ``workorder_id`` whose status change is requested.
    - ``request_shutdown_advice``: target ``device_id`` recommended for shutdown.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    status: Literal["pending_approval"] = "pending_approval"
    approval_id: str = Field(min_length=3, max_length=64)
    requires_human_approval: Literal[True] = True
    action_type: ApprovalActionType
    target_id: str = Field(min_length=1, max_length=64)
    summary: str = Field(min_length=1, max_length=1000)
    created_at: datetime = Field(default_factory=utc_now)


class DraftWorkorderInput(BaseModel):
    """Input schema for ``workorder-mcp.draft_workorder`` (controlled write)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=4000)
    priority: WorkorderPriority = WorkorderPriority.MEDIUM
    alert_id: str | None = Field(default=None, min_length=3, max_length=64)
    caller_agent: str = Field(default="operations", min_length=1, max_length=64)


class RequestStatusChangeInput(BaseModel):
    """Input schema for ``workorder-mcp.request_status_change`` (controlled write)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    workorder_id: str = Field(min_length=3, max_length=64)
    target_status: WorkorderStatus
    reason: str = Field(min_length=3, max_length=1000)
    caller_agent: str = Field(default="operations", min_length=1, max_length=64)


class RequestShutdownAdviceInput(BaseModel):
    """Input schema for ``workorder-mcp.request_shutdown_advice`` (controlled write)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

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

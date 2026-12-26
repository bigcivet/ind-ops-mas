"""SQLAlchemy 2.0 declarative schema for core ind-ops-mas tables, lines, and RBAC auth."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from ind_ops_mas.contracts.common import (
    AlertSeverity,
    AlertStatus,
    ApprovalStatus,
    DeviceStatus,
    WorkorderPriority,
    WorkorderStatus,
    utc_now,
)
from ind_ops_mas.security import generate_ingest_token


class UTCDateTime(TypeDecorator[datetime]):
    """SQLAlchemy DateTime decorator guaranteeing timezone-aware UTC round-trips on SQLite."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class ProductionLine(Base):
    """Production line metadata registry grouping industrial devices."""

    __tablename__ = "production_lines"

    line_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    location: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
    )


class Device(Base):
    """Industrial equipment registry, protocol config, and per-device anomaly thresholds."""

    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'idle', 'warning', 'fault', 'maintenance', 'offline')",
            name="ck_devices_status",
        ),
        CheckConstraint(
            "protocol IN ('mqtt', 'http', 'http_pull')",
            name="ck_devices_protocol",
        ),
        CheckConstraint(
            "mqtt_broker_mode IN ('platform', 'custom')",
            name="ck_devices_mqtt_broker_mode",
        ),
        CheckConstraint(
            "mqtt_broker_port IS NULL OR (mqtt_broker_port >= 1 AND mqtt_broker_port <= 65535)",
            name="ck_devices_mqtt_broker_port",
        ),
        CheckConstraint(
            "http_pull_interval_sec >= 2 AND http_pull_interval_sec <= 3600",
            name="ck_devices_http_pull_interval",
        ),
    )

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    line_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    device_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DeviceStatus.RUNNING.value,
    )
    protocol: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="mqtt",
        server_default="mqtt",
    )
    ingest_token: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default=generate_ingest_token,
        server_default="",
    )
    mqtt_topic: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        default="",
        server_default="",
    )
    mqtt_broker_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="platform",
        server_default="platform",
    )
    mqtt_broker_host: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    mqtt_broker_port: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
    )
    mqtt_use_tls: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )
    mqtt_username: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        default=None,
    )
    mqtt_password: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    http_pull_url: Mapped[str | None] = mapped_column(
        String(2048),
        nullable=True,
        default=None,
    )
    http_pull_interval_sec: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default="5",
    )
    http_pull_headers_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default="{}",
    )
    simulator_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    temp_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=80.0)
    vibration_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=7.5)
    current_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=45.0)
    rpm_min_threshold: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    rpm_max_threshold: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    last_seen_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    telemetry_records: Mapped[list[TelemetryRecord]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
    )
    alerts: Mapped[list[Alert]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
    )
    workorders: Mapped[list[Workorder]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
    )
    metrics: Mapped[list[DeviceMetric]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
    )


class DeviceMetric(Base):
    """Per-device IIoT thing-model metric definition (built-in override, custom, or discovered)."""

    __tablename__ = "device_metrics"
    __table_args__ = (
        UniqueConstraint("device_id", "metric_key", name="uq_device_metrics_device_key"),
        Index("ix_device_metrics_device_sort", "device_id", "sort_order"),
        CheckConstraint(
            "source IN ('builtin', 'custom', 'discovered')",
            name="ck_device_metrics_source",
        ),
        CheckConstraint(
            "severity IN ('warning', 'critical')",
            name="ck_device_metrics_severity",
        ),
        CheckConstraint(
            "precision >= 0 AND precision <= 3",
            name="ck_device_metrics_precision",
        ),
        CheckConstraint(
            "min_threshold IS NULL OR max_threshold IS NULL OR min_threshold < max_threshold",
            name="ck_device_metrics_threshold_range",
        ),
        CheckConstraint(
            "length(trim(display_name)) > 0",
            name="ck_device_metrics_display_name",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    metric_key: Mapped[str] = mapped_column(String(48), nullable=False)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    unit: Mapped[str] = mapped_column(String(24), nullable=False, default="", server_default="")
    min_threshold: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    max_threshold: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    severity: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="warning",
        server_default="warning",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    precision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    visible: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="custom",
        server_default="custom",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=100,
        server_default="100",
    )
    last_value: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    device: Mapped[Device] = relationship(back_populates="metrics")


class TelemetryRecord(Base):
    """Time-series telemetry snapshot published by an industrial device."""

    __tablename__ = "telemetry_records"
    __table_args__ = (
        Index("ix_telemetry_device_ts", "device_id", "ts"),
        CheckConstraint("health_score >= 0.0 AND health_score <= 100.0", name="ck_telemetry_health"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ts: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    temperature: Mapped[float] = mapped_column(Float, nullable=False)
    vibration: Mapped[float] = mapped_column(Float, nullable=False)
    current: Mapped[float] = mapped_column(Float, nullable=False)
    rpm: Mapped[float] = mapped_column(Float, nullable=False)
    health_score: Mapped[float] = mapped_column(Float, nullable=False)
    is_anomaly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    extra_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{}",
        server_default="{}",
    )

    device: Mapped[Device] = relationship(back_populates="telemetry_records")


class Alert(Base):
    """Equipment anomaly or fault alert record."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("severity IN ('info', 'warning', 'critical')", name="ck_alerts_severity"),
        CheckConstraint("status IN ('open', 'acknowledged', 'resolved')", name="ck_alerts_status"),
    )

    alert_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=AlertSeverity.WARNING.value,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AlertStatus.OPEN.value,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    device: Mapped[Device] = relationship(back_populates="alerts")
    workorders: Mapped[list[Workorder]] = relationship(back_populates="alert")


class Workorder(Base):
    """Maintenance workorder with Human-in-the-Loop approval lifecycle."""

    __tablename__ = "workorders"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')",
            name="ck_workorders_priority",
        ),
        CheckConstraint(
            "status IN ('pending_approval', 'approved', 'in_progress', 'resolved', 'rejected')",
            name="ck_workorders_status",
        ),
    )

    workorder_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("devices.device_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    alert_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("alerts.alert_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=WorkorderPriority.MEDIUM.value,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=WorkorderStatus.PENDING_APPROVAL.value,
        index=True,
    )
    created_by_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    resolution_notes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    replaced_parts: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    started_by: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, default=None)
    completed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    completed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True, default=None
    )
    sop_doc_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("sop_documents.doc_id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    device: Mapped[Device] = relationship(back_populates="workorders")
    alert: Mapped[Alert | None] = relationship(back_populates="workorders")


class AgentRun(Base):
    """Execution trace of a multi-agent collaborative run."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('multi_agent', 'single_agent', 'offline_rule')",
            name="ck_agent_runs_mode",
        ),
        CheckConstraint("max_steps >= 1 AND max_steps <= 6", name="ck_agent_runs_max_steps"),
        CheckConstraint(
            "step_count >= 0 AND step_count <= max_steps",
            name="ck_agent_runs_step_count",
        ),
        CheckConstraint("total_latency_ms >= 0.0", name="ck_agent_runs_total_latency_ms"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="multi_agent")
    step_count: Mapped[int] = mapped_column(Integer, nullable=False)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    offline_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    route_json: Mapped[str] = mapped_column(Text, nullable=False)
    citations_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default="[]",
    )
    pending_approvals_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default="[]",
    )
    final_answer: Mapped[str] = mapped_column(Text, nullable=False)
    total_latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )

    approval_requests: Mapped[list[ApprovalRequest]] = relationship(back_populates="agent_run")


class ApprovalRequest(Base):
    """Human-in-the-Loop approval queue for all controlled write operations.

    Frozen ``target_id`` semantics:
    - ``draft_workorder``: newly created draft ``workorder_id`` in ``workorders``
      (with ``status='pending_approval'``; full draft payload in ``payload_json``).
    - ``request_status_change``: existing ``workorder_id``.
    - ``request_shutdown_advice``: target ``device_id``.
    """

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('draft_workorder', 'request_status_change', "
            "'request_shutdown_advice', 'external_mcp_write')",
            name="ck_approval_requests_action_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_approval_requests_status",
        ),
        CheckConstraint(
            "(status = 'pending' AND reviewer IS NULL AND decided_at IS NULL) "
            "OR (status IN ('approved', 'rejected') AND reviewer IS NOT NULL "
            "AND length(trim(reviewer)) > 0 AND decided_at IS NOT NULL)",
            name="ck_approval_requests_decision_consistency",
        ),
    )

    approval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("agent_runs.run_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    caller_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ApprovalStatus.PENDING.value,
        index=True,
    )
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)

    agent_run: Mapped[AgentRun | None] = relationship(back_populates="approval_requests")


class AuditLog(Base):
    """Append-only end-to-end audit log for every MCP tool invocation and approval decision."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("length(trim(server_name)) > 0", name="ck_audit_logs_server_name"),
        CheckConstraint("latency_ms >= 0.0", name="ck_audit_logs_latency_ms"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    server_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    caller_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )


class User(Base):
    """Local user account for lightweight session authentication and RBAC."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'operator', 'viewer')",
            name="ck_users_role",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="viewer")
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
    )

    sessions: Mapped[list[UserSession]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class UserSession(Base):
    """Hashed Bearer session token record (raw token is never persisted)."""

    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
    )
    expires_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        index=True,
    )
    revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )

    user: Mapped[User] = relationship(back_populates="sessions")


class SopDocument(Base):
    """Dynamic user-uploaded or pasted industrial SOP maintenance manual."""

    __tablename__ = "sop_documents"
    __table_args__ = (
        CheckConstraint(
            "file_format IN ('pdf', 'docx', 'md', 'txt')",
            name="ck_sop_documents_file_format",
        ),
        CheckConstraint(
            "scope_type IN ('device', 'device_type', 'line', 'global')",
            name="ck_sop_documents_scope_type",
        ),
        CheckConstraint(
            "(scope_type = 'global') "
            "OR (scope_type = 'device' AND device_id IS NOT NULL AND length(trim(device_id)) > 0) "
            "OR (scope_type = 'device_type' AND device_type IS NOT NULL "
            "AND length(trim(device_type)) > 0) "
            "OR (scope_type = 'line' AND line_id IS NOT NULL AND length(trim(line_id)) > 0)",
            name="ck_sop_documents_scope_target",
        ),
        CheckConstraint("chunk_count >= 0", name="ck_sop_documents_chunk_count"),
        CheckConstraint("char_count >= 0", name="ck_sop_documents_char_count"),
    )

    doc_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_format: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="global",
        server_default="global",
        index=True,
    )
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    device_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    line_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    content_text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
        index=True,
    )
    uploaded_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="system",
        server_default="system",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    chunks: Mapped[list[SopChunk]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="SopChunk.chunk_index",
    )


class SopChunk(Base):
    """Indexed text chunk belonging to a dynamic ``SopDocument``."""

    __tablename__ = "sop_chunks"
    __table_args__ = (
        Index("ix_sop_chunks_doc_idx", "doc_id", "chunk_index"),
        CheckConstraint("chunk_index >= 0", name="ck_sop_chunks_chunk_index"),
        CheckConstraint("char_count >= 0", name="ck_sop_chunks_char_count"),
    )

    chunk_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sop_documents.doc_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section_title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    keywords: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    document: Mapped[SopDocument] = relationship(back_populates="chunks")


class CustomMcpServer(Base):
    """User-registered external MCP server with encrypted auth token and discovered tool cache."""

    __tablename__ = "custom_mcp_servers"
    __table_args__ = (
        CheckConstraint(
            "transport IN ('streamable_http', 'http_jsonrpc', 'sse')",
            name="ck_custom_mcp_servers_transport",
        ),
        CheckConstraint(
            "permission_mode IN ('read_only', 'hitl_write')",
            name="ck_custom_mcp_servers_permission_mode",
        ),
        CheckConstraint(
            "last_health_status IN ('unknown', 'online', 'error')",
            name="ck_custom_mcp_servers_health_status",
        ),
    )

    server_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    transport: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="streamable_http",
        server_default="streamable_http",
    )
    endpoint_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    permission_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="read_only",
        server_default="read_only",
    )
    auth_header_name: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Authorization",
        server_default="Authorization",
    )
    auth_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    auth_token_mask: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
        index=True,
    )
    discovered_tools_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        server_default="[]",
    )
    last_health_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unknown",
        server_default="unknown",
    )
    last_health_message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="system",
        server_default="system",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class LlmRuntimeConfig(Base):
    """Runtime-configurable OpenAI-compatible LLM settings with encrypted API key."""

    __tablename__ = "llm_runtime_configs"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('deepseek', 'qwen', 'openai', 'siliconflow', 'ollama', 'custom')",
            name="ck_llm_runtime_configs_provider",
        ),
        CheckConstraint(
            "timeout_seconds >= 5.0 AND timeout_seconds <= 120.0",
            name="ck_llm_runtime_configs_timeout",
        ),
    )

    config_id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    api_key_mask: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="",
        server_default="",
    )
    timeout_seconds: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=30.0,
        server_default="30.0",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    updated_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="system",
        server_default="system",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class PlatformIngestConfig(Base):
    """Platform-level public ingestion endpoints override (falls back to .env/defaults when empty)."""

    __tablename__ = "platform_ingest_configs"
    __table_args__ = (
        CheckConstraint(
            "public_mqtt_port IS NULL OR (public_mqtt_port >= 1 AND public_mqtt_port <= 65535)",
            name="ck_platform_ingest_configs_mqtt_port",
        ),
    )

    config_id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    public_http_base_url: Mapped[str | None] = mapped_column(
        String(2048),
        nullable=True,
        default=None,
    )
    public_mqtt_host: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    public_mqtt_port: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
    )
    public_mqtt_use_tls: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )
    updated_by: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="system",
        server_default="system",
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


__all__ = [
    "AgentRun",
    "Alert",
    "ApprovalRequest",
    "AuditLog",
    "Base",
    "CustomMcpServer",
    "Device",
    "DeviceMetric",
    "LlmRuntimeConfig",
    "PlatformIngestConfig",
    "ProductionLine",
    "SopChunk",
    "SopDocument",
    "TelemetryRecord",
    "UTCDateTime",
    "User",
    "UserSession",
    "Workorder",
]

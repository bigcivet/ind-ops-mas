"""SQLAlchemy 2.0 declarative schema for the 7 core ind-ops-mas tables."""

from __future__ import annotations

from datetime import datetime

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
)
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


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class Device(Base):
    """Industrial equipment registry and per-device anomaly thresholds."""

    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'idle', 'warning', 'fault', 'maintenance', 'offline')",
            name="ck_devices_status",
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
    temp_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=80.0)
    vibration_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=7.5)
    current_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=45.0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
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
        DateTime(timezone=True),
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
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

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
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    device: Mapped[Device] = relationship(back_populates="workorders")
    alert: Mapped[Alert | None] = relationship(back_populates="workorders")


class ApprovalRequest(Base):
    """Human-in-the-Loop approval queue for all controlled write operations."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_approval_requests_status",
        ),
    )

    approval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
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
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    """End-to-end audit log for every MCP tool invocation and approval decision."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    caller_agent: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class AgentRun(Base):
    """Execution trace of a multi-agent collaborative run."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("max_steps >= 1 AND max_steps <= 6", name="ck_agent_runs_max_steps"),
        CheckConstraint(
            "step_count >= 0 AND step_count <= max_steps",
            name="ck_agent_runs_step_count",
        ),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="multi_agent")
    step_count: Mapped[int] = mapped_column(Integer, nullable=False)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    offline_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    route_json: Mapped[str] = mapped_column(Text, nullable=False)
    final_answer: Mapped[str] = mapped_column(Text, nullable=False)
    total_latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


__all__ = [
    "AgentRun",
    "Alert",
    "ApprovalRequest",
    "AuditLog",
    "Base",
    "Device",
    "TelemetryRecord",
    "Workorder",
]

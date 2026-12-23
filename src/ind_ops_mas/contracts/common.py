"""Shared domain enums, regex patterns, and UTC time helpers for ind-ops-mas contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Final

LINE_ID_PATTERN: Final[str] = r"^[a-z0-9][a-z0-9_-]{1,31}$"
DEVICE_ID_PATTERN: Final[str] = r"^[a-z0-9][a-z0-9_-]{1,63}$"


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


class DeviceStatus(str, Enum):
    """Operational lifecycle status of an industrial device."""

    RUNNING = "running"
    IDLE = "idle"
    WARNING = "warning"
    FAULT = "fault"
    MAINTENANCE = "maintenance"
    OFFLINE = "offline"


class AlertSeverity(str, Enum):
    """Severity level for device alerts and anomaly reports."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertStatus(str, Enum):
    """Lifecycle status of an alert record."""

    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class WorkorderPriority(str, Enum):
    """Priority level for maintenance workorders."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class WorkorderStatus(str, Enum):
    """Lifecycle status of a maintenance workorder."""

    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    REJECTED = "rejected"


class ApprovalStatus(str, Enum):
    """Lifecycle status of a Human-in-the-Loop approval request."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalActionType(str, Enum):
    """Controlled write actions that require mandatory human approval."""

    DRAFT_WORKORDER = "draft_workorder"
    REQUEST_STATUS_CHANGE = "request_status_change"
    REQUEST_SHUTDOWN_ADVICE = "request_shutdown_advice"
    EXTERNAL_MCP_WRITE = "external_mcp_write"


__all__ = [
    "DEVICE_ID_PATTERN",
    "LINE_ID_PATTERN",
    "AlertSeverity",
    "AlertStatus",
    "ApprovalActionType",
    "ApprovalStatus",
    "DeviceStatus",
    "WorkorderPriority",
    "WorkorderStatus",
    "utc_now",
]

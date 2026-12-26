"""Database models, session factory, schema init, and seed helpers."""

from __future__ import annotations

from ind_ops_mas.db.models import (
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Base,
    CustomMcpServer,
    Device,
    DeviceMetric,
    LlmRuntimeConfig,
    PlatformIngestConfig,
    ProductionLine,
    SopChunk,
    SopDocument,
    TelemetryRecord,
    User,
    UserSession,
    UTCDateTime,
    Workorder,
)
from ind_ops_mas.db.seed import (
    SAMPLE_DEVICES,
    SAMPLE_LINES,
    seed_default_users,
    seed_production_lines,
    seed_sample_devices,
)
from ind_ops_mas.db.session import (
    begin_sqlite_immediate_if_needed,
    create_db_engine,
    get_session_factory,
    init_db,
)

__all__ = [
    "SAMPLE_DEVICES",
    "SAMPLE_LINES",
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
    "begin_sqlite_immediate_if_needed",
    "create_db_engine",
    "get_session_factory",
    "init_db",
    "seed_default_users",
    "seed_production_lines",
    "seed_sample_devices",
]

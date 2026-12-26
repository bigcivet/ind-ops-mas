"""Database engine creation, SQLite PRAGMA setup, append-only triggers, and table init."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import get_settings
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.db.models import Base
from ind_ops_mas.security import generate_ingest_token

_SQLITE_DEVICE_MIGRATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    (
        "protocol",
        "VARCHAR(16) NOT NULL DEFAULT 'mqtt' CHECK (protocol IN ('mqtt', 'http', 'http_pull'))",
    ),
    ("ingest_token", "VARCHAR(128) NOT NULL DEFAULT ''"),
    ("mqtt_topic", "VARCHAR(256) NOT NULL DEFAULT ''"),
    ("mqtt_broker_mode", "VARCHAR(16) NOT NULL DEFAULT 'platform'"),
    ("mqtt_broker_host", "VARCHAR(255)"),
    ("mqtt_broker_port", "INTEGER"),
    ("mqtt_use_tls", "BOOLEAN NOT NULL DEFAULT 0"),
    ("mqtt_username", "VARCHAR(128)"),
    ("mqtt_password", "TEXT"),
    ("http_pull_url", "VARCHAR(2048)"),
    ("http_pull_interval_sec", "INTEGER NOT NULL DEFAULT 5"),
    ("http_pull_headers_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("simulator_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
    ("rpm_min_threshold", "FLOAT"),
    ("rpm_max_threshold", "FLOAT"),
    ("last_seen_at", "DATETIME"),
)

_SQLITE_WORKORDER_MIGRATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("resolution_notes", "TEXT NOT NULL DEFAULT ''"),
    ("replaced_parts", "VARCHAR(500) NOT NULL DEFAULT ''"),
    ("started_by", "VARCHAR(64)"),
    ("started_at", "DATETIME"),
    ("completed_by", "VARCHAR(64)"),
    ("completed_at", "DATETIME"),
    ("sop_doc_id", "VARCHAR(64) REFERENCES sop_documents(doc_id) ON DELETE SET NULL"),
)

_SQLITE_TELEMETRY_MIGRATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("extra_json", "TEXT NOT NULL DEFAULT '{}'"),
)
_SQLITE_DEVICE_METRIC_MIGRATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("severity", "VARCHAR(16) NOT NULL DEFAULT 'warning'"),
    ("enabled", "BOOLEAN NOT NULL DEFAULT 1"),
)
_SQLITE_APPROVAL_MIGRATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("archived_at", "DATETIME"),
)

_SQLITE_AUDIT_APPEND_ONLY_TRIGGERS: Final[tuple[str, ...]] = (
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
    BEFORE UPDATE ON audit_logs
    BEGIN
        SELECT RAISE(ABORT, 'audit_logs is append-only');
    END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
    BEFORE DELETE ON audit_logs
    BEGIN
        SELECT RAISE(ABORT, 'audit_logs is append-only');
    END;
    """,
)


def _rebuild_sqlite_devices_table(engine: Engine) -> None:
    """Losslessly rebuild legacy SQLite ``devices`` table to upgrade CHECK constraints.

    Disables ``PRAGMA foreign_keys`` outside a transaction (per SQLite 12-step alter table
    procedure) so child rows in ``telemetry_records``, ``alerts``, ``workorders``, and
    ``device_metrics`` are 100% preserved without CASCADE deletion, then verifies
    ``PRAGMA foreign_key_check`` before committing.
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        try:
            conn.execute(text("BEGIN IMMEDIATE"))
            try:
                conn.execute(text("DROP TABLE IF EXISTS devices_migrated"))
                conn.execute(
                    text(
                        """
                        CREATE TABLE devices_migrated (
                            device_id VARCHAR(64) NOT NULL PRIMARY KEY,
                            name VARCHAR(128) NOT NULL,
                            line_id VARCHAR(64) NOT NULL,
                            device_type VARCHAR(64) NOT NULL,
                            status VARCHAR(32) NOT NULL,
                            protocol VARCHAR(16) NOT NULL DEFAULT 'mqtt',
                            ingest_token VARCHAR(128) NOT NULL DEFAULT '',
                            mqtt_topic VARCHAR(256) NOT NULL DEFAULT '',
                            mqtt_broker_mode VARCHAR(16) NOT NULL DEFAULT 'platform',
                            mqtt_broker_host VARCHAR(255),
                            mqtt_broker_port INTEGER,
                            mqtt_use_tls BOOLEAN NOT NULL DEFAULT 0,
                            mqtt_username VARCHAR(128),
                            mqtt_password TEXT,
                            http_pull_url VARCHAR(2048),
                            http_pull_interval_sec INTEGER NOT NULL DEFAULT 5,
                            http_pull_headers_json TEXT NOT NULL DEFAULT '{}',
                            simulator_enabled BOOLEAN NOT NULL DEFAULT 1,
                            temp_threshold FLOAT NOT NULL,
                            vibration_threshold FLOAT NOT NULL,
                            current_threshold FLOAT NOT NULL,
                            rpm_min_threshold FLOAT,
                            rpm_max_threshold FLOAT,
                            last_seen_at DATETIME,
                            created_at DATETIME NOT NULL,
                            updated_at DATETIME NOT NULL,
                            CONSTRAINT ck_devices_status CHECK (
                                status IN (
                                    'running',
                                    'idle',
                                    'warning',
                                    'fault',
                                    'maintenance',
                                    'offline'
                                )
                            ),
                            CONSTRAINT ck_devices_protocol CHECK (
                                protocol IN ('mqtt', 'http', 'http_pull')
                            ),
                            CONSTRAINT ck_devices_mqtt_broker_mode CHECK (
                                mqtt_broker_mode IN ('platform', 'custom')
                            ),
                            CONSTRAINT ck_devices_mqtt_broker_port CHECK (
                                mqtt_broker_port IS NULL
                                OR (mqtt_broker_port >= 1 AND mqtt_broker_port <= 65535)
                            ),
                            CONSTRAINT ck_devices_http_pull_interval CHECK (
                                http_pull_interval_sec >= 2 AND http_pull_interval_sec <= 3600
                            )
                        )
                        """
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO devices_migrated ("
                        "device_id, name, line_id, device_type, status, protocol, "
                        "ingest_token, mqtt_topic, mqtt_broker_mode, mqtt_broker_host, "
                        "mqtt_broker_port, mqtt_use_tls, mqtt_username, mqtt_password, "
                        "http_pull_url, http_pull_interval_sec, http_pull_headers_json, "
                        "simulator_enabled, temp_threshold, vibration_threshold, "
                        "current_threshold, rpm_min_threshold, rpm_max_threshold, "
                        "last_seen_at, created_at, updated_at"
                        ") SELECT "
                        "device_id, name, line_id, device_type, status, "
                        "CASE WHEN protocol IN ('mqtt', 'http', 'http_pull') THEN protocol ELSE 'mqtt' END, "
                        "COALESCE(ingest_token, ''), "
                        "COALESCE(mqtt_topic, ''), "
                        "CASE WHEN mqtt_broker_mode IN ('platform', 'custom') THEN mqtt_broker_mode ELSE 'platform' END, "
                        "mqtt_broker_host, "
                        "mqtt_broker_port, "
                        "COALESCE(mqtt_use_tls, 0), "
                        "mqtt_username, "
                        "mqtt_password, "
                        "http_pull_url, "
                        "CASE WHEN http_pull_interval_sec BETWEEN 2 AND 3600 THEN http_pull_interval_sec ELSE 5 END, "
                        "COALESCE(http_pull_headers_json, '{}'), "
                        "COALESCE(simulator_enabled, 1), "
                        "temp_threshold, vibration_threshold, current_threshold, "
                        "rpm_min_threshold, rpm_max_threshold, last_seen_at, "
                        "created_at, updated_at "
                        "FROM devices"
                    )
                )
                conn.execute(text("DROP TABLE devices"))
                conn.execute(text("ALTER TABLE devices_migrated RENAME TO devices"))
                conn.execute(
                    text("CREATE INDEX IF NOT EXISTS ix_devices_line_id ON devices (line_id)")
                )
                fk_violations = conn.execute(text("PRAGMA foreign_key_check")).all()
                if fk_violations:
                    raise RuntimeError(
                        f"Foreign key integrity violation after devices rebuild: {fk_violations}"
                    )
                conn.execute(text("COMMIT"))
            except Exception:
                conn.execute(text("ROLLBACK"))
                raise
        finally:
            conn.execute(text("PRAGMA foreign_keys=ON"))


def _migrate_sqlite_schema(engine: Engine) -> None:
    """Idempotently upgrade legacy SQLite databases without losing existing rows."""
    needs_devices_rebuild = False
    with engine.begin() as conn:
        existing_cols = {
            str(row[1]) for row in conn.execute(text("PRAGMA table_info(devices)")).all()
        }
        for col_name, col_ddl in _SQLITE_DEVICE_MIGRATION_COLUMNS:
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE devices ADD COLUMN {col_name} {col_ddl}"))

        existing_wo_cols = {
            str(row[1]) for row in conn.execute(text("PRAGMA table_info(workorders)")).all()
        }
        for col_name, col_ddl in _SQLITE_WORKORDER_MIGRATION_COLUMNS:
            if col_name not in existing_wo_cols:
                conn.execute(text(f"ALTER TABLE workorders ADD COLUMN {col_name} {col_ddl}"))
        if existing_wo_cols:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_workorders_sop_doc_id "
                    "ON workorders (sop_doc_id)"
                )
            )

        existing_tel_cols = {
            str(row[1])
            for row in conn.execute(text("PRAGMA table_info(telemetry_records)")).all()
        }
        for col_name, col_ddl in _SQLITE_TELEMETRY_MIGRATION_COLUMNS:
            if col_name not in existing_tel_cols:
                conn.execute(
                    text(f"ALTER TABLE telemetry_records ADD COLUMN {col_name} {col_ddl}")
                )

        existing_metric_cols = {
            str(row[1])
            for row in conn.execute(text("PRAGMA table_info(device_metrics)")).all()
        }
        for col_name, col_ddl in _SQLITE_DEVICE_METRIC_MIGRATION_COLUMNS:
            if col_name not in existing_metric_cols:
                conn.execute(
                    text(f"ALTER TABLE device_metrics ADD COLUMN {col_name} {col_ddl}")
                )
        if existing_metric_cols:
            conn.execute(
                text(
                    "UPDATE device_metrics SET severity = 'warning' "
                    "WHERE severity IS NULL OR severity NOT IN ('warning', 'critical')"
                )
            )
            conn.execute(
                text("UPDATE device_metrics SET enabled = 1 WHERE enabled IS NULL")
            )

        existing_approval_cols = {
            str(row[1]) for row in conn.execute(text("PRAGMA table_info(approval_requests)")).all()
        }
        for col_name, col_ddl in _SQLITE_APPROVAL_MIGRATION_COLUMNS:
            if col_name not in existing_approval_cols:
                conn.execute(text(f"ALTER TABLE approval_requests ADD COLUMN {col_name} {col_ddl}"))
        if existing_approval_cols:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_archived_at "
                    "ON approval_requests (archived_at)"
                )
            )

        # Backfill empty ingest_token / mqtt_topic / protocol on legacy rows safely
        device_rows = conn.execute(
            text(
                "SELECT device_id, line_id, protocol, ingest_token, mqtt_topic "
                "FROM devices"
            )
        ).all()
        for dev_id, line_id, protocol, ingest_token, mqtt_topic in device_rows:
            updates: dict[str, Any] = {"device_id": dev_id}
            set_clauses: list[str] = []
            if not protocol or str(protocol) not in ("mqtt", "http", "http_pull"):
                updates["protocol"] = "mqtt"
                set_clauses.append("protocol = :protocol")
            if not ingest_token or not str(ingest_token).strip():
                updates["ingest_token"] = generate_ingest_token()
                set_clauses.append("ingest_token = :ingest_token")
            if not mqtt_topic or not str(mqtt_topic).strip():
                updates["mqtt_topic"] = f"factory/{line_id}/{dev_id}/telemetry"
                set_clauses.append("mqtt_topic = :mqtt_topic")
            if set_clauses:
                conn.execute(
                    text(f"UPDATE devices SET {', '.join(set_clauses)} WHERE device_id = :device_id"),
                    updates,
                )

        # Ensure every line_id referenced by existing devices has a production_lines row
        existing_lines = {
            str(row[0]) for row in conn.execute(text("SELECT line_id FROM production_lines")).all()
        }
        now_iso = utc_now().isoformat()
        for _, line_id, _, _, _ in device_rows:
            line_str = str(line_id)
            if line_str and line_str not in existing_lines:
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO production_lines "
                        "(line_id, name, description, location, created_at) "
                        "VALUES (:line_id, :name, :description, :location, :created_at)"
                    ),
                    {
                        "line_id": line_str,
                        "name": f"产线 {line_str}",
                        "description": "自动迁移补齐的产线记录",
                        "location": "",
                        "created_at": now_iso,
                    },
                )
                existing_lines.add(line_str)

        for trigger_ddl in _SQLITE_AUDIT_APPEND_ONLY_TRIGGERS:
            conn.execute(text(trigger_ddl))

        # Upgrade legacy approval_requests CHECK constraint to include 'external_mcp_write'
        appr_ddl_row = conn.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'approval_requests'"
            )
        ).first()
        appr_ddl = str(appr_ddl_row[0]) if appr_ddl_row and appr_ddl_row[0] else ""
        if appr_ddl and "external_mcp_write" not in appr_ddl:
            conn.execute(
                text(
                    """
                    CREATE TABLE approval_requests_migrated (
                        approval_id VARCHAR(64) NOT NULL PRIMARY KEY,
                        run_id VARCHAR(64),
                        action_type VARCHAR(64) NOT NULL,
                        target_id VARCHAR(64) NOT NULL,
                        caller_agent VARCHAR(64) NOT NULL,
                        tool_name VARCHAR(64) NOT NULL,
                        payload_json TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        status VARCHAR(32) NOT NULL,
                        reviewer VARCHAR(64),
                        review_comment TEXT,
                        created_at DATETIME NOT NULL,
                        decided_at DATETIME,
                        archived_at DATETIME,
                        CONSTRAINT ck_approval_requests_action_type CHECK (
                            action_type IN (
                                'draft_workorder',
                                'request_status_change',
                                'request_shutdown_advice',
                                'external_mcp_write'
                            )
                        ),
                        CONSTRAINT ck_approval_requests_status CHECK (
                            status IN ('pending', 'approved', 'rejected')
                        ),
                        CONSTRAINT ck_approval_requests_decision_consistency CHECK (
                            (status = 'pending' AND reviewer IS NULL AND decided_at IS NULL)
                            OR (
                                status IN ('approved', 'rejected')
                                AND reviewer IS NOT NULL
                                AND length(trim(reviewer)) > 0
                                AND decided_at IS NOT NULL
                            )
                        ),
                        FOREIGN KEY(run_id) REFERENCES agent_runs (run_id) ON DELETE SET NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO approval_requests_migrated ("
                    "approval_id, run_id, action_type, target_id, caller_agent, tool_name, "
                    "payload_json, summary, status, reviewer, review_comment, created_at, decided_at, archived_at"
                    ") SELECT "
                    "approval_id, run_id, action_type, target_id, caller_agent, tool_name, "
                    "payload_json, summary, status, reviewer, review_comment, created_at, decided_at, archived_at "
                    "FROM approval_requests"
                )
            )
            conn.execute(text("DROP TABLE approval_requests"))
            conn.execute(
                text("ALTER TABLE approval_requests_migrated RENAME TO approval_requests")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_run_id "
                    "ON approval_requests (run_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_target_id "
                    "ON approval_requests (target_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_status "
                    "ON approval_requests (status)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_created_at "
                    "ON approval_requests (created_at)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_approval_requests_archived_at "
                    "ON approval_requests (archived_at)"
                )
            )

        devices_ddl_row = conn.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'devices'"
            )
        ).first()
        devices_ddl = str(devices_ddl_row[0]) if devices_ddl_row and devices_ddl_row[0] else ""
        if devices_ddl and (
            "http_pull" not in devices_ddl
            or "ck_devices_mqtt_broker_mode" not in devices_ddl
        ):
            needs_devices_rebuild = True

    if needs_devices_rebuild:
        _rebuild_sqlite_devices_table(engine)


def _configure_sqlite_connection(
    dbapi_connection: Any,
    _connection_record: Any,
    *,
    enable_wal: bool,
) -> None:
    """Enforce foreign keys, busy timeout, and WAL mode (for file-backed SQLite)."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        if enable_wal:
            cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def create_db_engine(db_url: str | None = None, *, echo: bool = False) -> Engine:
    """Create a SQLAlchemy 2.0 Engine with SQLite-safe defaults."""
    resolved_url = db_url or get_settings().database_url
    url = make_url(resolved_url)
    connect_args: dict[str, Any] = {}
    is_sqlite = url.drivername.startswith("sqlite")
    is_file_sqlite = is_sqlite and bool(url.database) and url.database != ":memory:"

    if is_sqlite:
        connect_args["check_same_thread"] = False
        if is_file_sqlite and url.database:
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        resolved_url,
        echo=echo,
        future=True,
        connect_args=connect_args,
    )

    if is_sqlite:
        event.listen(
            engine,
            "connect",
            lambda conn, rec: _configure_sqlite_connection(conn, rec, enable_wal=is_file_sqlite),
        )

    return engine


def init_db(db_url: str | None = None, *, echo: bool = False) -> Engine:
    """Initialize all core/extended tables, migrate legacy SQLite schemas, and install audit triggers."""
    engine = create_db_engine(db_url, echo=echo)
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        _migrate_sqlite_schema(engine)
    return engine


def begin_sqlite_immediate_if_needed(session: Session) -> None:
    """Serialize SQLite write transactions early to prevent TOCTOU races and busy deadlocks."""
    bind = session.get_bind()
    if bind.dialect.name != "sqlite":
        return
    conn = session.connection()
    dbapi_conn = getattr(conn.connection, "dbapi_connection", conn.connection)
    if not getattr(dbapi_conn, "in_transaction", False):
        session.execute(text("BEGIN IMMEDIATE"))


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a configured SQLAlchemy 2.0 sessionmaker bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


__all__ = [
    "begin_sqlite_immediate_if_needed",
    "create_db_engine",
    "get_session_factory",
    "init_db",
]

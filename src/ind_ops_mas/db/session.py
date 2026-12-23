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
    ("protocol", "VARCHAR(16) NOT NULL DEFAULT 'mqtt' CHECK (protocol IN ('mqtt', 'http'))"),
    ("ingest_token", "VARCHAR(128) NOT NULL DEFAULT ''"),
    ("mqtt_topic", "VARCHAR(256) NOT NULL DEFAULT ''"),
    ("simulator_enabled", "BOOLEAN NOT NULL DEFAULT 1"),
    ("rpm_min_threshold", "FLOAT"),
    ("rpm_max_threshold", "FLOAT"),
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


def _migrate_sqlite_schema(engine: Engine) -> None:
    """Idempotently upgrade legacy SQLite databases without losing existing rows."""
    with engine.begin() as conn:
        existing_cols = {
            str(row[1]) for row in conn.execute(text("PRAGMA table_info(devices)")).all()
        }
        for col_name, col_ddl in _SQLITE_DEVICE_MIGRATION_COLUMNS:
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE devices ADD COLUMN {col_name} {col_ddl}"))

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
            if not protocol or str(protocol) not in ("mqtt", "http"):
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


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a configured SQLAlchemy 2.0 sessionmaker bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


__all__ = ["create_db_engine", "get_session_factory", "init_db"]

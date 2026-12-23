"""Database engine creation, SQLite PRAGMA setup, append-only triggers, and table init."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import get_settings
from ind_ops_mas.db.models import Base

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
    """Initialize all 7 core tables and SQLite append-only audit triggers."""
    engine = create_db_engine(db_url, echo=echo)
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            for trigger_ddl in _SQLITE_AUDIT_APPEND_ONLY_TRIGGERS:
                conn.execute(text(trigger_ddl))
    return engine


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a configured SQLAlchemy 2.0 sessionmaker bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


__all__ = ["create_db_engine", "get_session_factory", "init_db"]

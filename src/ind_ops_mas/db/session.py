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


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enforce foreign key constraints and busy timeout on every SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


def create_db_engine(db_url: str | None = None, *, echo: bool = False) -> Engine:
    """Create a SQLAlchemy 2.0 Engine with SQLite-safe defaults."""
    resolved_url = db_url or get_settings().database_url
    url = make_url(resolved_url)
    connect_args: dict[str, Any] = {}

    if url.drivername.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        if url.database and url.database != ":memory:":
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        resolved_url,
        echo=echo,
        future=True,
        connect_args=connect_args,
    )

    if url.drivername.startswith("sqlite"):
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)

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

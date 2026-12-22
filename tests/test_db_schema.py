"""Tests for SQLAlchemy 2.0 schema creation, constraints, seeding, and Settings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.common import (
    AlertSeverity,
    AlertStatus,
    ApprovalActionType,
    ApprovalStatus,
    WorkorderPriority,
    WorkorderStatus,
)
from ind_ops_mas.db import (
    SAMPLE_DEVICES,
    AgentRun,
    Alert,
    ApprovalRequest,
    AuditLog,
    Device,
    TelemetryRecord,
    Workorder,
    get_session_factory,
    init_db,
    seed_sample_devices,
)

EXPECTED_TABLES = {
    "devices",
    "telemetry_records",
    "alerts",
    "workorders",
    "approval_requests",
    "audit_logs",
    "agent_runs",
}


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def test_settings_default_offline_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IND_OPS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("IND_OPS_AGENT_MAX_STEPS", raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.mqtt_host == "127.0.0.1"
    assert cfg.api_host == "127.0.0.1"
    assert cfg.offline_fallback is True
    assert cfg.is_offline_mode is True
    assert cfg.agent_max_steps == 6
    assert cfg.mcp_server_flags == {
        "telemetry-mcp": True,
        "knowledge-mcp": True,
        "workorder-mcp": True,
    }


def test_settings_rejects_agent_max_steps_above_6() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, agent_max_steps=7)


def test_init_db_creates_all_seven_tables_and_columns(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "ind_ops_test.db"
    engine = init_db(_sqlite_url(db_file))
    try:
        assert db_file.exists()
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert EXPECTED_TABLES.issubset(tables)

        expected_columns = {
            "devices": {
                "device_id",
                "name",
                "line_id",
                "device_type",
                "status",
                "temp_threshold",
                "vibration_threshold",
                "current_threshold",
                "created_at",
                "updated_at",
            },
            "telemetry_records": {
                "id",
                "device_id",
                "ts",
                "temperature",
                "vibration",
                "current",
                "rpm",
                "health_score",
                "is_anomaly",
            },
            "alerts": {
                "alert_id",
                "device_id",
                "line_id",
                "severity",
                "category",
                "message",
                "status",
                "created_at",
                "resolved_at",
            },
            "workorders": {
                "workorder_id",
                "device_id",
                "alert_id",
                "title",
                "description",
                "priority",
                "status",
                "created_by_agent",
                "created_at",
                "updated_at",
            },
            "approval_requests": {
                "approval_id",
                "action_type",
                "target_id",
                "caller_agent",
                "tool_name",
                "payload_json",
                "summary",
                "status",
                "reviewer",
                "review_comment",
                "created_at",
                "decided_at",
            },
            "audit_logs": {
                "id",
                "trace_id",
                "caller_agent",
                "tool_name",
                "arguments_json",
                "ok",
                "error_message",
                "latency_ms",
                "created_at",
            },
            "agent_runs": {
                "run_id",
                "query",
                "mode",
                "step_count",
                "max_steps",
                "offline_fallback",
                "route_json",
                "final_answer",
                "total_latency_ms",
                "created_at",
            },
        }
        for table_name, required_cols in expected_columns.items():
            actual_cols = {col["name"] for col in inspector.get_columns(table_name)}
            assert required_cols == actual_cols, f"Column mismatch for {table_name}"
    finally:
        engine.dispose()


def test_seed_sample_devices_is_idempotent(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "seed.db"))
    SessionLocal = get_session_factory(engine)
    try:
        with SessionLocal() as session:
            first_run = seed_sample_devices(session)
            second_run = seed_sample_devices(session)
            assert len(first_run) == len(SAMPLE_DEVICES)
            assert len(second_run) == len(SAMPLE_DEVICES)
            ids = {d.device_id for d in second_run}
            assert "cnc-01" in ids
            assert "pump-01" in ids
    finally:
        engine.dispose()


def test_full_table_persistence_and_guardrail_constraints(tmp_path: Path) -> None:
    engine = init_db(_sqlite_url(tmp_path / "crud.db"))
    SessionLocal = get_session_factory(engine)
    try:
        with SessionLocal() as session:
            seed_sample_devices(session)

            telemetry = TelemetryRecord(
                device_id="cnc-01",
                temperature=82.5,
                vibration=7.2,
                current=41.0,
                rpm=3100.0,
                health_score=62.0,
                is_anomaly=True,
            )
            alert = Alert(
                alert_id="alert-001",
                device_id="cnc-01",
                line_id="line-a",
                severity=AlertSeverity.CRITICAL.value,
                category="over_temperature",
                message="CNC spindle temperature exceeded threshold 75.0 C.",
                status=AlertStatus.OPEN.value,
            )
            workorder = Workorder(
                workorder_id="wo-001",
                device_id="cnc-01",
                alert_id="alert-001",
                title="检查 CNC-01 主轴温升与润滑",
                description="主轴温度 82.5C 超过阈值，需现场检查冷却与轴承润滑。",
                priority=WorkorderPriority.HIGH.value,
                status=WorkorderStatus.PENDING_APPROVAL.value,
                created_by_agent="operations",
            )
            approval = ApprovalRequest(
                approval_id="appr-001",
                action_type=ApprovalActionType.DRAFT_WORKORDER.value,
                target_id="wo-001",
                caller_agent="operations",
                tool_name="draft_workorder",
                payload_json=json.dumps({"device_id": "cnc-01", "priority": "high"}),
                summary="Draft high-priority workorder for cnc-01.",
                status=ApprovalStatus.PENDING.value,
            )
            audit = AuditLog(
                trace_id="trace-001",
                caller_agent="operations",
                tool_name="draft_workorder",
                arguments_json=json.dumps({"device_id": "cnc-01"}),
                ok=True,
                error_message=None,
                latency_ms=12.4,
            )
            run = AgentRun(
                run_id="run-001",
                query="诊断 cnc-01 过温并起草工单",
                mode="multi_agent",
                step_count=3,
                max_steps=6,
                offline_fallback=True,
                route_json="[]",
                final_answer="已诊断并提交人工审批。",
                total_latency_ms=88.2,
            )
            session.add_all([telemetry, alert, workorder, approval, audit, run])
            session.commit()

            fetched_device = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert fetched_device is not None
            assert len(fetched_device.telemetry_records) == 1
            assert len(fetched_device.alerts) == 1
            assert len(fetched_device.workorders) == 1

        # Foreign key violation on nonexistent device_id
        with SessionLocal() as session:
            session.add(
                TelemetryRecord(
                    device_id="missing-99",
                    temperature=50.0,
                    vibration=1.0,
                    current=10.0,
                    rpm=1500.0,
                    health_score=95.0,
                    is_anomaly=False,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Workorder status CHECK violation
        with SessionLocal() as session:
            session.add(
                Workorder(
                    workorder_id="wo-bad",
                    device_id="cnc-01",
                    title="Invalid status test",
                    description="Should fail DB check constraint.",
                    priority="medium",
                    status="auto_closed",
                    created_by_agent="operations",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # AgentRun max_steps > 6 CHECK violation
        with SessionLocal() as session:
            session.add(
                AgentRun(
                    run_id="run-bad-steps",
                    query="illegal max steps",
                    mode="multi_agent",
                    step_count=3,
                    max_steps=7,
                    offline_fallback=True,
                    route_json="[]",
                    final_answer="should fail",
                    total_latency_ms=10.0,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
